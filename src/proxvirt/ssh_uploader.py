"""Subida del qcow2 a Proxmox vía SSH/SFTP + qm importdisk + qm set.

Por qué SSH y no solo API:
- La API /upload solo soporta iso/vztmpl/backup, NO imágenes qcow2 arbitrarias.
- El método soportado y universal (funciona con dir, NFS, LVM-thin, ZFS, Ceph)
  es: subir a /tmp por SFTP y luego `qm importdisk <vmid> <fich> <storage> --format qcow2`.

Requiere que el usuario de Proxmox tenga acceso SSH (normalmente root@pam con la
misma password del login API). Se pide puerto SSH separado (defecto 22).
"""
from __future__ import annotations

import posixpath
import re
import time
from pathlib import Path
from typing import Callable

import paramiko


def _parse_imported_volid(qm_output: str) -> str | None:
    """Intenta extraer 'storage:vm-100-disk-0' del output de qm importdisk."""
    # Ej. real: "importing disk '/tmp/x.qcow2' to storage 'local-lvm' ...\n  Logical volume \"vm-100-disk-0\" created."
    # Para dir: "transferred 1234 ... to 'local:100/vm-100-disk-0.qcow2'"
    m = re.search(r"'([A-Za-z0-9_\-]+:\d+/[^']+\.qcow2)'", qm_output)
    if m:
        return m.group(1)
    m = re.search(r"'([A-Za-z0-9_\-]+:[^']+)'", qm_output)
    if m:
        return m.group(1)
    return None


def upload_and_import_qcow2(
    ssh_host: str,
    ssh_port: int,
    ssh_user: str,
    ssh_password: str,
    node: str,  # informativo (SSH va directo al nodo destino)
    vmid: int,
    storage: str,
    local_qcow2: Path,
    scsi_controller: str = "sata0",
    log: Callable[[str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    remote_tmp_dir: str = "/tmp",
    otp: str = "",
) -> str:
    """Sube, importa y adjunta. Devuelve el volid adjuntado. Lanza RuntimeError si falla."""
    local_qcow2 = Path(local_qcow2)
    if not local_qcow2.exists():
        raise RuntimeError(f"No existe el qcow2 local: {local_qcow2}")
    if local_qcow2.suffix.lower() != ".qcow2":
        raise RuntimeError("El fichero debe ser .qcow2 (la app siempre convierte a qcow2).")

    base = (remote_tmp_dir or "/tmp").rstrip("/") or "/tmp"
    remote_tmp = f"{base}/win2prox-{vmid}-{int(time.time())}.qcow2"

    def _log(m: str):
        if log:
            log(m)

    from .sshutil import ssh_connect

    _log(f"SSH {ssh_user}@{ssh_host}:{ssh_port} ...")
    try:
        client = ssh_connect(ssh_host, int(ssh_port), ssh_user, ssh_password,
                             otp=otp, log=_log)
    except Exception as e:
        raise RuntimeError(f"{e} Usa root o un usuario con acceso SSH al nodo.")
    # SFTP con valores por defecto (un flujo estable; ver streaming.py).

    try:
        # 1) SFTP con progreso
        _log(f"Subiendo {local_qcow2.name} ({local_qcow2.stat().st_size/1024**3:.2f} GiB) -> {remote_tmp}")
        sftp = client.open_sftp()
        total = local_qcow2.stat().st_size
        sent = {"n": 0}

        def _cb(tx: int, tt: int):
            sent["n"] = tx
            if progress:
                try:
                    progress(tx, tt or total)
                except Exception:
                    pass

        try:
            sftp.put(str(local_qcow2), remote_tmp, callback=_cb)
        finally:
            sftp.close()
        _log("Subida completada.")

        # 2) qm importdisk
        cmd_import = f"qm importdisk {vmid} {remote_tmp} {storage} --format qcow2"
        _log(f"Ejecutando en Proxmox: {cmd_import}")
        _, stdout, stderr = client.exec_command(cmd_import, timeout=3600)
        out = stdout.read().decode(errors='replace')
        err = stderr.read().decode(errors='replace')
        rc = stdout.channel.recv_exit_status()
        _log(out.strip()[-2000:] if out.strip() else "(sin stdout)")
        if err.strip():
            _log("stderr: " + err.strip()[-2000:])
        if rc != 0:
            raise RuntimeError(f"qm importdisk falló (rc={rc}). Revisa storage '{storage}' y espacio.")
        volid = _parse_imported_volid(out + "\n" + err)

        # 3) Localizar disco sin usar si no pudimos parsear
        if not volid:
            _log("Buscando disco 'unused' en qm config ...")
            _, so, _ = client.exec_command(f"qm config {vmid}")
            cfg = so.read().decode(errors='replace')
            so.channel.recv_exit_status()
            m = re.search(r"(unused\d+):\s*(\S+)", cfg)
            if not m:
                raise RuntimeError("Import OK pero no se encontró disco unused para adjuntar.")
            unused_key, unused_vol = m.group(1), m.group(2)
            _log(f"Encontrado {unused_key}: {unused_vol}")
            volid = unused_vol

        # 4) Adjuntar como sata0 (controladora LSI por defecto, arranca sin drivers)
        _log(f"Adjuntando {volid} como {scsi_controller} ...")
        cmd_set = (
            f"qm set {vmid} "
            f"--{scsi_controller} {volid},discard=on,ssd=1 && qm set {vmid} --boot order={scsi_controller}\\;net0"
        )
        # Nota: qm set --boot order=sata0;net0 (escapamos ; para shell)
        _, so2, se2 = client.exec_command(cmd_set)
        o2 = so2.read().decode(errors='replace')
        e2 = se2.read().decode(errors='replace')
        rc2 = so2.channel.recv_exit_status()
        if o2.strip():
            _log(o2.strip()[-1500:])
        if rc2 != 0:
            # Reintento sin boot order (algunas versiones difieren)
            _, so3, _ = client.exec_command(
                f"qm set {vmid} --{scsi_controller} {volid},discard=on,ssd=1"
            )
            so3.read()
            if so3.channel.recv_exit_status() != 0:
                raise RuntimeError(f"qm set falló: {e2[:800]}")

        # 5) Limpieza /tmp
        try:
            client.exec_command(f"rm -f {remote_tmp}")
        except Exception:
            pass
        _log(f"Disco importado y adjuntado: {volid} -> {scsi_controller}")
        return volid
    finally:
        client.close()
