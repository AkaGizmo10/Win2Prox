"""Envío directo por SSH (modo recomendado): registros enmarcados sin SFTP.

Por qué existe: SFTP de paramiko va a ~20 MiB/s (ACK serie cada 32 KiB). Aquí ambos extremos son
nuestro código: el PC trocea en registros (offset, datos) y un `python3` en el
nodo los escribe con seeks (sparse, ceros saltados). Una sola conexión SSH
(funciona con MFA), velocidad de línea, sin temporales locales.

Protocolo stdin (binario): [offset:u64][size:u32][datos...] repetido;
fin = offset:u64(total enviado), size:u32(0xFFFFFFFF). El receptor responde
"RECV-OK <bytes>" por stdout.
"""
from __future__ import annotations

import re
import struct
import threading
import time
from pathlib import Path
from typing import Callable, Iterable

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
from .sshutil import ssh_connect
from .winutil import run_hidden

REC = 1024 * 1024
TAIL_PAD = 8 * 1024 * 1024  # EOF tolerado solo en los últimos 8 MB (= ceros)
ENDMAGIC = 0xFFFFFFFF
HDR = struct.Struct(">QI")

# Receptor que corre en el nodo. Va en base64 dentro del `python3 -c "..."`
# para no pelear con comillas del shell. Lee registros [off:u64][size:u32]
# + datos por stdin; fin = size 0xFFFFFFFF. Responde "RECV-OK <bytes>".
RECV_INNER = """
import sys, struct, os
p = sys.argv[1]
t = int(sys.argv[2])
f = os.open(p, os.O_WRONLY|os.O_CREAT|os.O_TRUNC, 0o600)
os.ftruncate(f, t)
r = sys.stdin.buffer
got = 0
while True:
    hdr = r.read(12)
    if len(hdr) < 12:
        raise SystemExit(1)
    off, sz = struct.unpack('>QI', hdr)
    if sz == 4294967295:
        break
    left = sz
    while left:
        b = r.read(min(left, 1048576))
        if not b:
            raise SystemExit(2)
        os.pwrite(f, b, off)
        off += len(b)
        left -= len(b)
        got += len(b)
os.fsync(f)
os.close(f)
print('RECV-OK %d' % got, flush=True)
"""


def _recv_cmd(tmp_path: str, total: int) -> str:
    import base64
    blob = base64.b64encode(RECV_INNER.encode()).decode()
    return ("python3 -c \"import sys,struct,os,base64;"
            f"exec(base64.b64decode('{blob}').decode())\" {tmp_path} {int(total)}")


def _fmt_eta(sec: float) -> str:
    sec = max(0, int(sec))
    if sec < 90:
        return f"{sec} s"
    m = sec // 60
    if m < 90:
        return f"{m} min"
    return f"{m // 60} h {m % 60:02d} min"


def _sendall(chan, buf: bytes) -> None:
    mv = memoryview(buf)
    while mv:
        n = chan.send(bytes(mv[:65536]))
        if n <= 0:
            raise RuntimeError("SSH cortado enviando")
        mv = mv[n:]


def _prepare_disk(disk_number: int, log) -> dict:
    """Fase local (sin red): layout + VSS + shadows. Debe ir ANTES de abrir SSH."""
    disks = {d.number: d for d in list_disks()}
    if disk_number not in disks:
        raise RuntimeError(f"Disco {disk_number} no encontrado.")
    disk = disks[disk_number]
    layout = get_disk_layout(disk_number)
    if not layout:
        raise RuntimeError(f"Sin particiones en disco {disk_number}.")
    total = disk.size_bytes
    log(f"Disco {disk.number} ({disk.friendly}, {total/1024**3:.1f} GiB).")
    for p in layout:
        log(f"  Part{p.number}: {p.size/1024**3:.2f} GiB letra='{p.drive_letter}' fs={p.filesystem}")
    from .direct_qcow2 import ensure_vss_services as _ensure_vss
    _ensure_vss(log)
    shadows: dict[int, dict[str, str]] = {}
    fails: list[str] = []
    live_path = rf"\\.\PhysicalDrive{disk_number}"
    for p in layout:
        if not p.volume_id:
            continue
        if vss_impossible(p):
            log(f"  Part{p.number} EFI/FAT32: VSS imposible, irá en directo.")
            continue
        try:
            shadows[p.number] = create_shadow(p.volume_id, log)
            log("    Shadow OK.")
        except Exception as e:
            log(f"  AVISO shadow Part{p.number} falló ({e}).")
            fails.append(f"Part{p.number}")
    data_parts = [p for p in layout if needs_shadow(p)]
    if data_parts and not shadows:
        raise RuntimeError("VSS sin sombras (fallaron: %s). Mira el diagnóstico de arriba "
                           "(swprv, shadowstorage, writers)." % ", ".join(fails))
    for p in data_parts:
        if p.number not in shadows:
            raise RuntimeError(f"Part{p.number} sin sombra. Abortado.")
    # Bitmap NTFS por partición con sombra: solo se leerá lo usado.
    # Se hace aquí (fase local) para conocer el total físico antes del envío.
    bitmap: dict[int, list[tuple[int, int]] | None] = {}
    try:
        from .ntfsbitmap import get_used_ranges
    except Exception:
        get_used_ranges = None  # type: ignore
    hole_total = 0
    for p in layout:
        if p.number not in shadows:
            continue
        ranges = None
        if get_used_ranges is not None and (p.filesystem or "").upper() == "NTFS":
            cands = [shadows[p.number]["device"]]
            if p.drive_letter:
                cands.append(f"\\\\.\\{p.drive_letter}")
            elif p.volume_id:
                cands.append(p.volume_id)
            try:
                ranges = get_used_ranges(cands, log)
            except Exception as e:
                log(f"  (bitmap falló: {e}, lectura completa)")
        else:
            log(f"  Part{p.number} fs={p.filesystem or '?'}: sin bitmap, lectura completa.")
        bitmap[p.number] = ranges
        if ranges is not None:
            # El último byte del bitmap puede traer bits de relleno más allá
            # del volumen: recortar o el device devuelve lectura corta.
            clipped = []
            for (ro, rn) in ranges:
                if rn <= 0 or ro >= p.size:
                    continue
                clipped.append((ro, min(rn, p.size - ro)))
            ranges = clipped
            bitmap[p.number] = ranges
            hole_total += p.size - sum(n for _, n in ranges)
    head_n = min(HEAD_TAIL, total)
    tail_n = min(HEAD_TAIL, total - HEAD_TAIL) if total > HEAD_TAIL else 0
    physical_total = head_n + tail_n + sum(
        sum(n for _, n in bitmap[p.number]) if bitmap.get(p.number) is not None
        else p.size
        for p in layout if p.number in shadows or live_copy_ok(p))
    # OJO: live_copy_ok pequeños también leen live; los grandes sin sombra ya
    # habrían abortado arriba (data_parts). Ajuste exacto abajo en _iter.
    log(f"  Total físico a leer: {physical_total/1024**3:.2f} GiB "
        f"(huecos saltados: {hole_total/1024**3:.2f} GiB).")
    return {"disk": disk, "layout": layout, "total": total,
            "shadows": shadows, "live_path": live_path,
            "bitmap": bitmap, "physical_total": physical_total}


def _iter_prepared(prep: dict, log) -> Iterable[tuple[int, int, bytes | None, int]]:
    """Genera (offset, size, datos|None, bytes_físicos_leídos) con sombras ya creadas."""
    layout = prep["layout"]
    shadows = prep["shadows"]
    live_path = prep["live_path"]
    total = prep["disk"].size_bytes
    bmap = prep.get("bitmap") or {}
    live = open(live_path, "rb")
    sh = {pn: open(s["device"], "rb") for pn, s in shadows.items()}
    try:
        def _chunks(fh, base: int, size: int, tag: str, dev_off: int = 0,
                      pad_end: int | None = None):
            # pad_end: offset de device a partir del cual un EOF persistente se
            # emite como hueco (ceros) en vez de abortar. Solo para la cola de
            # la partición: la sombra a veces sirve unos KB menos que el fs.
            # Un EOF antes = aborta (posible sombra caída a mitad).
            off, left, got, vacios, padded = 0, size, 0, 0, False
            while left > 0:
                buf = fh.read(min(REC, left))
                if not buf:
                    vacios += 1
                    if vacios > 3:
                        if pad_end is not None and dev_off + off >= pad_end:
                            log(f"    {tag}: cola no servida por la sombra "
                                f"({left} bytes finales como ceros).")
                            yield (base + off, left, None, 0)
                            padded = True
                            left = 0
                            break
                        break
                    try:
                        fh.seek(dev_off + off)
                    except Exception:
                        pass
                    time.sleep(1)
                    continue
                vacios = 0
                got += len(buf)
                yield (base + off, len(buf), None if _is_zero(buf) else buf, len(buf))
                off += len(buf)
                left -= len(buf)
            if not padded and got < size * 0.99:
                raise RuntimeError(f"{tag}: devolvió {got} de {size} bytes "
                                   f"(corte en offset {base + off}). ¿Sombra VSS "
                                   f"eliminada a mitad? Ver `vssadmin list shadows`. Abortado.")
        live.seek(0)
        head = live.read(min(HEAD_TAIL, total))
        if head:
            yield (0, len(head), None if _is_zero(head) else head, len(head))
        for p in layout:
            if p.number in sh:
                fh = sh[p.number]
                ranges = bmap.get(p.number)
                pad = max(0, p.size - TAIL_PAD)
                if ranges is not None:
                    log(f"  Part{p.number} desde Shadow por bitmap "
                        f"({p.size/1024**3:.2f} GiB nominal) ...")
                    pos = 0
                    for (ro, rn) in ranges:
                        if rn <= 0 or ro >= p.size:
                            continue
                        rn = min(rn, p.size - ro)
                        if ro > pos:
                            yield (p.offset + pos, ro - pos, None, 0)
                        fh.seek(ro)
                        yield from _chunks(fh, p.offset + ro, rn, f"Shadow Part{p.number}", ro, pad)
                        pos = ro + rn
                    if pos < p.size:
                        yield (p.offset + pos, p.size - pos, None, 0)
                    continue
                log(f"  Part{p.number} desde Shadow ({p.size/1024**3:.2f} GiB) ...")
                fh.seek(0)
                yield from _chunks(fh, p.offset, p.size, f"Shadow Part{p.number}", 0, pad)
            elif live_copy_ok(p):
                log(f"  Part{p.number} desde live ({p.size/1024**2:.0f} MiB) ...")
                live.seek(p.offset)
                yield from _chunks(live, p.offset, p.size, f"Live Part{p.number}", p.offset)
            else:
                raise RuntimeError(
                    f"Part{p.number} ({p.size/1024**3:.1f} GiB) sin acceso en caliente. "
                    "Móntala con letra y reintenta.")
        tail_n = min(HEAD_TAIL, total - HEAD_TAIL)
        if tail_n > 0:
            live.seek(total - tail_n)
            tail = live.read(tail_n)
            if tail:
                yield (total - tail_n, len(tail), None if _is_zero(tail) else tail, len(tail))
    finally:
        try:
            live.close()
        except Exception:
            pass
        for h in sh.values():
            try:
                h.close()
            except Exception:
                pass


def _iter_disk(disk_number: int, log) -> Iterable[tuple[int, int, bytes | None, int]]:
    """Compat: prepara y genera (legado, ya no usado en migrate)."""
    prep = _prepare_disk(disk_number, log)
    try:
        yield from _iter_prepared(prep, log)
    finally:
        for s in prep["shadows"].values():
            try:
                delete_shadow(s["id"])
            except Exception:
                pass


def _is_zero(buf: bytes) -> bool:
    return buf.strip(b"\x00") == b""


def _iter_file(path: Path, log) -> Iterable[tuple[int, int, bytes | None, int]]:
    size = path.stat().st_size
    log(f"Fichero local {path.name} ({size/1024**3:.2f} GiB).")
    with open(path, "rb") as f:
        off = 0
        while True:
            buf = f.read(REC)
            if not buf:
                break
            yield (off, len(buf), None if _is_zero(buf) else buf, len(buf))
            off += len(buf)


def sshsend_migrate(
    disk_number: int | None = None,
    local_file: Path | None = None,
    ssh_host: str = "",
    ssh_port: int = 22,
    ssh_user: str = "root",
    ssh_password: str = "",
    ssh_otp: str = "",
    node: str = "",
    vmid: int = 0,
    storage: str = "",
    storage_is_file: bool = False,
    storage_path: str = "",
    tmp_storage: str = "",
    tmp_dir: str = "/tmp",
    scsi_controller: str = "sata0",
    log: Callable[[str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    progress_conv: Callable[[int, int], None] | None = None,
    set_boot: bool = True,
) -> str:
    def L(m: str):
        if log:
            log(m)

    if local_file is not None:
        local_file = Path(local_file)
        total = local_file.stat().st_size
        ptotal = total  # en fichero se lee todo
        remote_tmp = f"{tmp_dir.rstrip('/')}/win2prox-up-{vmid}-{int(time.time())}.qcow2"
        gen = lambda: _iter_file(local_file, L)  # noqa: E731
        label = "fichero"
        prep = None
    else:
        assert disk_number is not None
        # Sombras ANTES de abrir SSH: VSS tarda y la sesión no debe quedar ociosa.
        prep = _prepare_disk(disk_number, L)
        total = prep["disk"].size_bytes
        ptotal = prep.get("physical_total") or total  # solo lo usado (bitmap)
        remote_tmp = f"{tmp_dir.rstrip('/')}/win2prox-stream-{vmid}-{int(time.time())}.raw"
        gen = lambda: _iter_prepared(prep, L)  # noqa: E731
        label = "streaming"
    L(f"Directo SSH ({label}): sin SFTP, una sola conexión.")
    client = ssh_connect(ssh_host, int(ssh_port), ssh_user, ssh_password, otp=ssh_otp, log=L)
    try:
        try:
            _t = client.get_transport()
            if _t is not None:
                try:
                    _t.set_keepalive(15)
                except Exception:
                    pass
        except Exception:
            pass
        # sitio + comando receptor
        _, so_df, _ = client.exec_command(f"mkdir -p {tmp_dir.rstrip('/')} && df -h {tmp_dir.rstrip('/')} | tail -1")
        df = so_df.read().decode(errors="replace").strip()
        so_df.channel.recv_exit_status()
        if df:
            L(f"  espacio destino: {df}")
        cmd = _recv_cmd(remote_tmp, total)
        L(f"  receptor en nodo listo: {remote_tmp} ({total/1024**3:.1f} GiB nominal)")
        t = client.get_transport()
        assert t is not None
        try:
            t.default_window_size = 4 * 1024 * 1024
        except Exception:
            pass
        chan = t.open_session()
        try:
            chan.settimeout(12 * 3600)
            chan.exec_command(cmd)
            # ¿sigue vivo el receptor? si murió al arrancar (sintaxis), fallar ya con su stderr.
            time.sleep(2.0)
            if chan.exit_status_ready():
                rc0 = chan.recv_exit_status()
                e0 = b""
                while chan.recv_stderr_ready():
                    e0 += chan.recv_stderr(32768)
                raise RuntimeError(f"Receptor del nodo murió al arrancar (rc={rc0}): {e0.decode(errors='replace')[:500]}")
            sent = pdone = 0
            t0 = time.time()
            last_log = t0
            for off, size, data, phys in gen():
                if data:
                    _sendall(chan, HDR.pack(off, len(data)))
                    _sendall(chan, data)
                    sent += len(data)
                pdone += phys
                if progress:
                    try:
                        progress(min(pdone, ptotal), ptotal)
                    except Exception:
                        pass
                now = time.time()
                if now - last_log > 30:
                    last_log = now
                    el = max(now - t0, 1)
                    rate = pdone / el
                    eta = (ptotal - pdone) / rate if rate > 0 else 0
                    L(f"  ... leído {pdone/1024**3:.1f}/{ptotal/1024**3:.1f} GiB "
                       f"({sent/1024**3:.1f} enviados) a {sent/1024**2/el:.0f} MiB/s · "
                       f"ETA {_fmt_eta(eta)}")
            # FIN (+ bytes enviados para verificación)
            _sendall(chan, HDR.pack(sent, ENDMAGIC))
            try:
                chan.shutdown_write()
            except Exception:
                pass
            out_b, err_b = b"", b""
            while True:
                if chan.recv_ready():
                    out_b += chan.recv(32768)
                if chan.recv_stderr_ready():
                    err_b += chan.recv_stderr(32768)
                if chan.exit_status_ready():
                    time.sleep(0.5)
                    while chan.recv_ready():
                        out_b += chan.recv(32768)
                    while chan.recv_stderr_ready():
                        err_b += chan.recv_stderr(32768)
                    break
                time.sleep(0.2)
            rc = chan.recv_exit_status()
            out = out_b.decode(errors="replace").strip()
            err = err_b.decode(errors="replace").strip()
            L(f"  receptor: rc={rc} {out} {err[:200]}")
            if rc != 0 or "RECV-OK" not in out:
                raise RuntimeError(f"Receptor del nodo falló (rc={rc}): {(out + err)[:400]}")
            el = max(time.time() - t0, 1)
            L(f"  enviados {sent/1024**3:.2f} GiB en {el/60:.1f} min ({sent/1024**2/el:.0f} MiB/s).")
            if sent < max(1 * 1024**3, int(total * 0.005)):
                client.exec_command(f"rm -f {remote_tmp}")
                raise RuntimeError(f"Solo se enviaron {sent/1024**2:.0f} MiB. Abortado y temporal borrado.")
            # tamaño real remoto (sparse?)
            _, so_st, _ = client.exec_command(f"stat -c '%b %B' {remote_tmp}")
            try:
                blk, bsz = so_st.read().decode(errors="replace").strip().split()[:2]
                real_remote = int(blk) * int(bsz)
                so_st.channel.recv_exit_status()
                L(f"  tamaño real en nodo: {real_remote/1024**3:.2f} GiB")
            except Exception as e:
                real_remote = sent
                L(f"  (sin stat remoto: {e})")
            # importar/convertir según destino
            if local_file is None and storage_is_file and storage_path:
                base = f"{storage_path.rstrip('/')}/images/{vmid}"
                final = None
                for idx in range(10):
                    cand = f"{base}/vm-{vmid}-disk-{idx}.qcow2"
                    _, so_ls, _ = client.exec_command(f"test -e {cand} && echo EXISTE || echo LIBRE")
                    if "LIBRE" in so_ls.read().decode(errors="replace"):
                        final = cand
                        break
                if final is None:
                    raise RuntimeError("Sin hueco para el disco final.")
                volid = f"{storage}:{vmid}/vm-{vmid}-disk-{idx}.qcow2"
                _, so_md, _ = client.exec_command(f"mkdir -p {base}")
                so_md.read()
                if so_md.channel.recv_exit_status() != 0:
                    raise RuntimeError(f"No se pudo crear {base}.")
                cmd2 = f"qemu-img convert -p -O qcow2 {remote_tmp} {final} && rm -f {remote_tmp}"
            else:
                cmd2 = f"qm importdisk {vmid} {remote_tmp} {storage} --format qcow2"
            L(f"En Proxmox: {cmd2[:160]}")
            # Conversión con seguimiento: qemu-img -p da % por stderr (se parsea
            # en vivo para barra + ETA); qm importdisk no informa (solo tiempo).
            _, so2, se2 = client.exec_command(cmd2, timeout=12 * 3600)
            out_acc, err_acc = [], []
            t2, last2, pct_cur = time.time(), 0.0, 0.0
            while not so2.channel.exit_status_ready():
                time.sleep(5)
                try:
                    while so2.channel.recv_ready():
                        out_acc.append(so2.channel.recv(32768))
                    while se2.channel.recv_stderr_ready():
                        ch = se2.channel.recv_stderr(65536)
                        err_acc.append(ch)
                        for m in re.finditer(r"\(\s*(\d+(?:\.\d+)?)\s*/\s*100\s*%",
                                             ch.decode(errors="replace")):
                            pct_cur = max(pct_cur, float(m.group(1)))
                except Exception:
                    pass
                el2 = time.time() - t2
                if pct_cur > 0:
                    done2 = pct_cur / 100 * total
                    pc = progress_conv or progress
                    if pc:
                        try:
                            pc(done2, total)
                        except Exception:
                            pass
                    if el2 - last2 > 60:
                        last2 = el2
                        L(f"  convirtiendo a qcow2: {pct_cur:.0f}% "
                          f"({done2/1024**3:.1f}/{total/1024**3:.1f} GiB)")
            out2 = b"".join(out_acc) + so2.read()
            out2 = out2.decode(errors="replace")
            err2 = b"".join(err_acc) + se2.read()
            err2 = err2.decode(errors="replace")
            if so2.channel.recv_exit_status() != 0:
                raise RuntimeError(f"Import/convert falló: {(err2 or out2)[-600:]}")
            if local_file is None and storage_is_file and storage_path:
                pass  # volid ya calculado
            else:
                from .ssh_uploader import _parse_imported_volid
                volid = _parse_imported_volid(out2 + "\n" + err2)
                if not volid:
                    _, so3, _ = client.exec_command(f"qm config {vmid}")
                    cfg = so3.read().decode(errors="replace")
                    so3.channel.recv_exit_status()
                    m = re.search(r"(unused\d+):\s*(\S+)", cfg)
                    if not m:
                        raise RuntimeError("Import OK pero sin disco unused.")
                    volid = m.group(2)
                try:
                    client.exec_command(f"rm -f {remote_tmp}")
                except Exception:
                    pass
            L(f"Adjuntando {volid} como {scsi_controller} ...")
            _, so4, se4 = client.exec_command(
                f"qm set {vmid} --{scsi_controller} {volid},discard=on,ssd=1")
            so4.read()
            if so4.channel.recv_exit_status() != 0:
                raise RuntimeError(f"qm set falló: {se4.read().decode(errors='replace')[:500]}")
            if set_boot:
                try:
                    client.exec_command(f"qm set {vmid} --boot order={scsi_controller}\\;net0")
                except Exception:
                    pass
            L(f"Directo SSH completado: {volid} -> {scsi_controller}.")
            return volid
        finally:
            try:
                chan.close()
            except Exception:
                pass
    finally:
        if prep:
            for s in prep["shadows"].values():
                try:
                    delete_shadow(s["id"])
                except Exception:
                    pass
        client.close()
