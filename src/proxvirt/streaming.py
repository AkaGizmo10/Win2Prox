"""Modo streaming: VSS en caliente -> RAW sparse en Proxmox por SFTP -> qm importdisk.

No guarda qcow2 (ni raw completo) en el PC físico. Ideal sin espacio local.

Flujo:
  1. Layout del disco (Get-Disk/Get-Partition) + Shadows VSS por volumen.
  2. SSH+SFTP a Proxmox: crear /tmp/win2prox-<vmid>-<ts>.raw sparse
     (seek al final + 1 byte; luego se escriben datos y se hace seek sobre ceros).
  3. Subir cabecera GPT/MBR (2 MiB) + cada partición desde su Shadow en chunks 4 MiB.
     Bloques todo-ceros NO se envían (seek remoto) -> ahorra red y queda sparse.
  4. qm importdisk <vmid> <raw> <storage> --format qcow2 (convierte en Proxmox).
  5. qm set --sata0 + boot + rm del raw temporal.

Requiere: Admin local, SSH root al nodo, espacio en Proxmox para el raw temporal.
Si se corta la red hay que reempezar (no reanuda). Para redes fiables/LAN.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Callable

import paramiko

# Subida en UN SOLO flujo SFTP con valores de paramiko por defecto (32 KiB).
# Se probó subirlos (256 KiB + ventana 4 MiB): en algunos nodos la escritura
# falla en silencio y deja el raw vacío. Lento (~20 MiB/s) pero fiable.

from .direct_qcow2 import (
    CHUNK,
    HEAD_TAIL,
    create_shadow,
    delete_shadow,
    get_disk_layout,
    list_disks,
    live_copy_ok,
    needs_shadow,
    vss_impossible,
)

ZERO_RE = None


def _is_zero(buf: bytes) -> bool:
    return buf.strip(b"\x00") == b""


def _parse_imported_volid(qm_output: str) -> str | None:
    m = re.search(r"'([A-Za-z0-9_\-]+:\d+/[^']+\.qcow2)'", qm_output)
    if m:
        return m.group(1)
    m = re.search(r"'([A-Za-z0-9_\-]+:[^']+)'", qm_output)
    if m:
        return m.group(1)
    return None


def stream_disk_to_proxmox(
    disk_number: int,
    ssh_host: str,
    ssh_port: int,
    ssh_user: str,
    ssh_password: str,
    vmid: int,
    storage: str,
    scsi_controller: str = "sata0",
    log: Callable[[str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    remote_tmp_dir: str = "/tmp",
    otp: str = "",
) -> str:
    def L(m: str):
        if log:
            log(m)

    disks = {d.number: d for d in list_disks()}
    if disk_number not in disks:
        raise RuntimeError(f"Disco {disk_number} no encontrado. Discos: {list(disks)}")
    disk = disks[disk_number]
    layout = get_disk_layout(disk_number)
    if not layout:
        raise RuntimeError(f"Sin particiones legibles en disco {disk_number}.")
    total = disk.size_bytes
    L(f"Streaming disco {disk.number} ({disk.friendly}, {total/1024**3:.1f} GiB) -> {ssh_host} sin fichero local.")
    for p in layout:
        L(f"  Part{p.number}: {p.size/1024**3:.2f} GiB letra='{p.drive_letter}' fs={p.filesystem} vid='{p.volume_id}'")

    # 0) VSS + proveedor swprv en ejecución (Admin).
    from .direct_qcow2 import ensure_vss_services as _ensure_vss
    _ensure_vss(L)

    # 1) Shadows (una por volumen con datos)
    shadows: dict[int, dict[str, str]] = {}
    shadow_fail: list[str] = []
    live_path = rf"\\.\PhysicalDrive{disk_number}"
    try:
        for p in layout:
            if not p.volume_id:
                continue
            if vss_impossible(p):
                L(f"  Part{p.number} EFI/FAT32: VSS imposible por diseño, irá en directo.")
                continue
            try:
                L(f"  Shadow {p.volume_id} ...")
                shadows[p.number] = create_shadow(p.volume_id, L)
                L(f"    Shadow OK: {shadows[p.number]['device']}")
            except Exception as e:
                L(f"  AVISO shadow Part{p.number} falló ({e}).")
                shadow_fail.append(f"Part{p.number}")
        # Sin NINGUNA shadow en un disco con datos = disco vacío seguro. Fallar ya.
        # (FAT/EFI no admiten VSS y van en directo: no cuentan aquí.)
        data_parts = [p for p in layout if needs_shadow(p)]
        if data_parts and not shadows:
            raise RuntimeError(
                "VSS no creó ninguna copia de sombra (fallaron: %s). Sin sombras saldría un disco "
                "vacío. Revisa: 1) ejecutar como Administrador, 2) servicios Volume Shadow Copy y swprv activos, "
                "3) espacio en C: para el diff de VSS, 4) `vssadmin list writers` sin errores." % ", ".join(shadow_fail))
        # Partición con volumen y datos pero sin su shadow = sus datos se perderían. Fallar ya.
        for p in data_parts:
            if p.number not in shadows:
                raise RuntimeError(
                    f"Part{p.number} ({p.size/1024**3:.1f} GiB) no tiene copia de sombra y no se copiará "
                    "en caliente. Abortado para no crear un disco incompleto.")

        # 2) SSH + SFTP (con fallback keyboard-interactive)
        from .sshutil import ssh_connect
        L(f"SSH {ssh_user}@{ssh_host}:{ssh_port} ...")
        client = ssh_connect(ssh_host, int(ssh_port), ssh_user, ssh_password, otp=otp, log=L)
        try:
            sftp = client.open_sftp()
            base = (remote_tmp_dir or "/tmp").rstrip("/") or "/tmp"
            remote_raw = f"{base}/win2prox-stream-{vmid}-{int(time.time())}.raw"
            L(f"Creando raw remoto sparse: {remote_raw} ({total/1024**3:.1f} GiB)")
            # asegurar dir (por si el storage usa subcarpeta)
            try:
                _, so_m, _ = client.exec_command(f"mkdir -p {base} && df -h {base} | tail -1")
                df = so_m.read().decode(errors="replace").strip()
                so_m.channel.recv_exit_status()
                if df:
                    L(f"  espacio destino: {df}")
            except Exception:
                pass
            try:
                rf = sftp.open(remote_raw, "wb")
                L("  sftp.open OK")
            except Exception as e:
                raise RuntimeError(f"falló sftp.open en {base} ({e}). Revisa permisos/cuota del storage.")
            try:
                # sparse: posicionar al final y escribir 1 byte
                rf.seek(total - 1)
                L("  seek final OK")
                rf.write(b"\x00")
                L("  sparse-init OK (1 byte)")
                rf.seek(0)
            except Exception as e:
                try:
                    rf.close()
                except Exception:
                    pass
                raise RuntimeError(f"falló al crear sparse de {total/1024**3:.1f} GiB en {base} ({e}). "
                                   "Mira 'espacio destino' y cuota del storage.")
            try:
                sent = 0
                skipped = 0

                def _write_at(offset: int, buf: bytes):
                    nonlocal sent, skipped
                    rf.seek(offset)
                    if _is_zero(buf):
                        skipped += len(buf)
                    else:
                        rf.write(buf)
                        sent += len(buf)
                    if progress:
                        try:
                            progress(offset + len(buf), total)
                        except Exception:
                            pass

                # cabecera live
                with open(live_path, "rb") as src:
                    src.seek(0)
                    head = src.read(min(HEAD_TAIL, total))
                    _write_at(0, head)
                    L(f"  cabecera {len(head)/1024**2:.0f} MiB subida (flujo SFTP único optimizado).")
                    # particiones
                    for p in layout:
                        src_path = shadows[p.number]["device"] if p.number in shadows else None
                        if src_path:
                            L(f"  Part{p.number} desde Shadow ({p.size/1024**3:.2f} GiB) ...")
                            got = 0
                            with open(src_path, "rb") as sh:
                                off = 0
                                left = p.size
                                while left > 0:
                                    n = min(CHUNK, left)
                                    buf = sh.read(n)
                                    if not buf:
                                        break
                                    got += len(buf)
                                    _write_at(p.offset + off, buf)
                                    off += len(buf)
                                    left -= len(buf)
                            if got < p.size * 0.99:
                                raise RuntimeError(
                                    f"Shadow Part{p.number} devolvió solo {got/1024**3:.2f} de "
                                    f"{p.size/1024**3:.2f} GiB. Abortado para no crear un disco vacío. "
                                    f"Mira los AVISOs de Shadow más arriba.")
                        else:
                            if live_copy_ok(p):
                                L(f"  Part{p.number} desde live ({p.size/1024**2:.0f} MiB, pequeña/estática) ...")
                                src.seek(p.offset)
                                off = 0
                                left = p.size
                                got_live = 0
                                while left > 0:
                                    n = min(CHUNK, left)
                                    buf = src.read(n)
                                    if not buf:
                                        break
                                    got_live += len(buf)
                                    _write_at(p.offset + off, buf)
                                    off += len(buf)
                                    left -= len(buf)
                                if got_live < p.size * 0.99:
                                    raise RuntimeError(
                                        f"Live Part{p.number} devolvió solo {got_live/1024**2:.1f} de "
                                        f"{p.size/1024**2:.1f} MiB. Abortado para no crear un disco vacío.")
                            else:
                                L(f"  Part{p.number} grande sin volumen visible -> NO se puede copiar en caliente.")
                                raise RuntimeError(
                                    f"Part{p.number} ({p.size/1024**3:.1f} GiB) no expone volumen (sin letra ni GUID). "
                                    "Móntala con letra en Administración de discos y reintenta.")
                    # cola GPT
                    tail_size = min(HEAD_TAIL, total - HEAD_TAIL)
                    if tail_size > 0:
                        src.seek(total - tail_size)
                        tail = src.read(tail_size)
                        _write_at(total - tail_size, tail)
                L(f"Subida streaming OK. Enviados {sent/1024**3:.2f} GiB, ceros saltados {skipped/1024**3:.2f} GiB.")
            finally:
                rf.close()
                sftp.close()

            # 2b) Guardarraíl: jamás importar un raw (casi) vacío. Comprueba lo
            # enviado Y el tamaño real en el nodo (bloques, no aparente).
            min_real = max(1 * 1024**3, int(total * 0.005))
            if sent < min_real:
                raise RuntimeError(
                    f"Solo se enviaron {sent/1024**2:.0f} MiB de {total/1024**3:.1f} GiB. Abortado "
                    "antes de importar para no crear un disco vacío.")
            try:
                _, so_st, _ = client.exec_command(f"stat -c '%b %B' {remote_raw}")
                blk, bsz = so_st.read().decode(errors="replace").strip().split()[:2]
                real_remote = int(blk) * int(bsz)
                so_st.channel.recv_exit_status()
                L(f"  tamaño real en nodo: {real_remote/1024**3:.2f} GiB (aparente {total/1024**3:.1f} GiB)")
                if real_remote < min_real:
                    client.exec_command(f"rm -f {remote_raw}")
                    raise RuntimeError(
                        f"El temporal remoto solo ocupa {real_remote/1024**2:.0f} MiB reales. "
                        "Subida vacía: abortado y temporal borrado.")
            except RuntimeError:
                raise
            except Exception as e:
                L(f"  (no se pudo verificar tamaño remoto: {e}; se continúa)")

            # 3) importdisk en Proxmox (convierte a qcow2 allí)
            cmd_import = f"qm importdisk {vmid} {remote_raw} {storage} --format qcow2"
            L(f"En Proxmox: {cmd_import}")
            _, stdout, stderr = client.exec_command(cmd_import, timeout=3600)
            out = stdout.read().decode(errors="replace")
            err = stderr.read().decode(errors="replace")
            rc = stdout.channel.recv_exit_status()
            if out.strip():
                L(out.strip()[-2000:])
            if rc != 0:
                raise RuntimeError(f"qm importdisk falló (rc={rc}): {(err or out)[:800]}")
            volid = _parse_imported_volid(out + "\n" + err)
            if not volid:
                _, so, _ = client.exec_command(f"qm config {vmid}")
                cfg = so.read().decode(errors="replace")
                so.channel.recv_exit_status()
                m = re.search(r"(unused\d+):\s*(\S+)", cfg)
                if not m:
                    raise RuntimeError("Import OK pero no hay disco unused para adjuntar.")
                volid = m.group(2)
                L(f"Detectado {m.group(1)}: {volid}")
            L(f"Adjuntando {volid} como {scsi_controller} ...")
            _, so2, se2 = client.exec_command(
                f"qm set {vmid} --{scsi_controller} {volid},discard=on,ssd=1"
            )
            so2.read(); e2 = se2.read().decode(errors="replace")
            if so2.channel.recv_exit_status() != 0:
                raise RuntimeError(f"qm set falló: {e2[:600]}")
            try:
                client.exec_command(f"qm set {vmid} --boot order={scsi_controller}\\;net0")
            except Exception:
                pass
            try:
                client.exec_command(f"rm -f {remote_raw}")
            except Exception:
                pass
            L(f"Streaming completado: {volid} -> {scsi_controller} (raw temporal borrado).")
            return volid
        finally:
            client.close()
    finally:
        for pnum, s in shadows.items():
            try:
                delete_shadow(s["id"])
            except Exception:
                pass
