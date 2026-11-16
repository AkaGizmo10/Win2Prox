"""Exportación DIRECTA a qcow2 en caliente, sin VHDX intermedio.

Idea para ahorrar espacio y tiempo (petición usuario):
- Nada de disk2vhd -> .vhdx (doble espacio, doble tiempo).
- Usamos VSS (Win32_ShadowCopy) por volumen + copia raw a fichero SPARSE
  + `qemu-img convert -O qcow2` en una sola pasada.

Flujo por disco físico N:
  1. Get-Disk / Get-Partition -> layout (offset/size de cada partición, GPT/MBR).
  2. Crear una ShadowCopy por cada volumen (C:\\, D:\\, \\?\\Volume{GUID}\\ para EFI/Recovery).
  3. Crear RAW sparse del tamaño del disco (NTFS sparse -> no ocupa por los huecos/zeros).
  4. Copiar cabecera GPT/MBR (primeros 2 MiB + últimos 2 MiB, lectura live estable).
  5. Copiar cada partición desde su Shadow (\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopyX)
     al offset correcto del RAW. Chunks de 4 MiB, se saltan bloques todo-ceros (sparse).
  6. Borrar Shadows.
  7. qemu-img convert -p -O qcow2 -c raw -> qcow2 (SIEMPRE qcow2).
  8. Borrar RAW sparse temporal (opcional keep_raw=False).

Ventaja: en disco solo coexisten RAW-sparse (casi solo datos) + qcow2 final,
nunca VHDX completo + qcow2. Una sola conversión.

Requiere: Administrador, VSS activo, qemu-img.exe, espacio para el qcow2.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List

from .winutil import popen_hidden, run_hidden

CHUNK = 4 * 1024 * 1024
HEAD_TAIL = 2 * 1024 * 1024
EFI_GPT = "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}"
# VSS no admite volúmenes FAT (la EFI siempre es FAT32): esas se copian en
# directo, son pequeñas y estáticas (bootloaders). Límite de seguridad 550 MB.
LIVE_OK_FS = ("FAT32", "FAT", "FAT16", "FAT12", "EXFAT")
LIVE_OK_MAX = 550 * 1024 * 1024


def live_copy_ok(p) -> bool:
    if p.size <= 128 * 1024 * 1024:
        return True
    if p.size <= LIVE_OK_MAX and (
        (p.filesystem or "").upper() in LIVE_OK_FS
        or (p.gpt_type or "").lower() == EFI_GPT
    ):
        return True
    return False


def vss_impossible(p) -> bool:
    """FAT/EFI nunca admiten VSS: ni intentarlo (rc=4). Van en directo."""
    return ((p.filesystem or "").upper() in LIVE_OK_FS
            or (p.gpt_type or "").lower() == EFI_GPT)


def needs_shadow(p) -> bool:
    """Partición con datos que exige sombra: con volumen y no copiable en directo."""
    return bool(p.volume_id) and p.size > 0 and not live_copy_ok(p)


@dataclass
class DiskInfo:
    number: int
    friendly: str
    size_bytes: int
    partition_style: str  # GPT / MBR / RAW
    bus: str = ""


@dataclass
class PartInfo:
    number: int
    offset: int
    size: int
    gpt_type: str
    drive_letter: str
    volume_id: str  # "\\?\Volume{GUID}\\\" o "C:\\" — para crear shadow
    filesystem: str = ""


def _ps(cmd: str, timeout: int = 60) -> str:
    r = run_hidden(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
        capture_output=True, text=True, timeout=timeout,
    )
    if r.returncode != 0:
        raise RuntimeError(f"PowerShell falló: {r.stderr.strip()[:600]}")
    return r.stdout.strip()


def _parse_ps_json(out: str):
    """PowerShell ConvertTo-Json puede devolver '', 'null', objeto o array. Siempre devuelve lista."""
    if not out or not out.strip():
        return []
    s = out.strip()
    if s.lower() == "null":
        return []
    try:
        data = json.loads(s)
    except json.JSONDecodeError:
        # A veces hay warnings antes del JSON: quedarse con el primer [ o {
        start_b = s.find("[")
        start_o = s.find("{")
        start = -1
        if start_b != -1 and (start_o == -1 or start_b < start_o):
            start = start_b
        elif start_o != -1:
            start = start_o
        if start > 0:
            data = json.loads(s[start:])
        else:
            raise
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return data
    return []


def list_disks() -> List[DiskInfo]:
    ps = "Get-Disk | Select-Object Number,FriendlyName,Size,PartitionStyle,BusType | ConvertTo-Json -Compress"
    out = _ps(ps)
    data = _parse_ps_json(out)
    res = []
    for d in data:
        try:
            sz = d.get("Size", 0) or 0
            res.append(DiskInfo(
                number=int(d.get("Number")), friendly=str(d.get("FriendlyName", "")),
                size_bytes=int(sz), partition_style=str(d.get("PartitionStyle", "")),
                bus=str(d.get("BusType", "")),
            ))
        except Exception:
            continue
    return res


def get_disk_layout(disk_number: int) -> List[PartInfo]:
    # Vid SIEMPRE en formato usable por Win32_ShadowCopy.Create:
    #   'C:\' o '\\?\Volume{GUID}\'. NUNCA el ObjectId CIM ({1}\\HOST\root/...).
    ps = (
        f"$parts = Get-Partition -DiskNumber {int(disk_number)} -ErrorAction Stop; "
        "$arr = @(); "
        "foreach ($p in $parts) { "
        "  $vol = $null; try { $vol = Get-Volume -Partition $p -ErrorAction SilentlyContinue } catch { }; "
        "  $letter = ''; $vid = ''; $fs = ''; "
        "  if ($vol) { "
        "    if ($vol.DriveLetter) { $letter = \"$($vol.DriveLetter):\"; $vid = \"$($vol.DriveLetter):\\\" }; "
        "    elseif ($vol.Path -like '\\\\?\\Volume*') { $vid = [string]$vol.Path }; "
        "    $fs = [string]$vol.FileSystem; "
        "  }; "
        "  if ((-not $vid) -and $p.AccessPaths) { "
        "    $cand = @($p.AccessPaths | Where-Object { $_ -like '\\\\?\\Volume*' -or $_ -like '[A-Z]:\\*' }) | Select-Object -First 1; "
        "    if ($cand) { $vid = [string]$cand } "
        "  }; "
        "  $arr += [pscustomobject]@{ N=[int]$p.PartitionNumber; Off=[long]$p.Offset; Sz=[long]$p.Size; "
        "    Gpt=''+$p.GptType; Letter=$letter; Vid=$vid; FS=$fs } "
        "}; $arr | ConvertTo-Json -Compress"
    )
    out = _ps(ps)
    data = _parse_ps_json(out)
    res = []
    for x in data:
        try:
            res.append(PartInfo(
                number=int(x.get("N")), offset=int(x.get("Off") or 0), size=int(x.get("Sz") or 0),
                gpt_type=str(x.get("Gpt", "")), drive_letter=str(x.get("Letter") or ""),
                volume_id=str(x.get("Vid") or ""), filesystem=str(x.get("FS") or ""),
            ))
        except Exception:
            continue
    return [p for p in res if p.size > 0]


# ---------- VSS ----------
def ensure_vss_services(log=None) -> None:
    """Arranca VSS + swprv (proveedor). swprv parado = rc=9 al crear sombras."""
    def L(m):
        if log:
            log(m)
    for svc in ("VSS", "swprv"):
        try:
            r = run_hidden(["powershell", "-NoProfile", "-Command",
                            f"(Get-Service {svc}).Status; Start-Service {svc} -ErrorAction SilentlyContinue; (Get-Service {svc}).Status"],
                           capture_output=True, text=True, timeout=60)
            L(f"  servicio {svc}: {(r.stdout or '').strip().replace(chr(10), ' -> ')}")
        except Exception as e:
            L(f"  (no se pudo comprobar {svc}: {e})")


def _vss_for(volume_id: str) -> str:
    v = (volume_id or "").strip()
    if len(v) >= 2 and v[1] == ":":
        return v[:2]  # 'C:\' -> 'C:'
    return v


def _vss_run(args, timeout=90) -> str:
    try:
        r = run_hidden(args, capture_output=True, text=True, timeout=timeout)
        return ((r.stdout or "") + (r.stderr or ""))[-1500:].strip()
    except Exception as e:
        return f"(falló: {e})"


def vss_diagnose(volume_id: str, log=None) -> str:
    """Resume estado VSS: storage asociado, nº de sombras, writers inestables."""
    def L(m):
        if log:
            log(m)
    v = _vss_for(volume_id)
    L(f"  VSS diagnóstico para {v}:")
    st = _vss_run(["vssadmin", "list", "shadowstorage", f"/for={v}"])
    L("    shadowstorage: " + (st.splitlines()[-1] if st else "?")[:160])
    sh = _vss_run(["vssadmin", "list", "shadows", f"/for={v}"])
    n = sh.count("Shadow Copy ID:")
    L(f"    sombras existentes: {n}")
    wr = _vss_run(["vssadmin", "list", "writers"], timeout=120)
    bad = [l.strip() for l in wr.splitlines()
           if "State:" in l and "Stable" not in l]
    L("    writers: " + ("TODOS estables" if not bad else f"{len(bad)} INESTABLES (ver `vssadmin list writers`)"))
    return f"storage=[{st.splitlines()[-1][:80] if st else '?'}] sombras={n} writers_mal={len(bad)}"


def _vss_remediate(volume_id: str, log=None) -> None:
    """Auto-reparación: crea asociación shadowstorage 10% + borra la sombra más vieja."""
    def L(m):
        if log:
            log(m)
    v = _vss_for(volume_id)
    L(f"  VSS auto-reparación para {v} ...")
    out = _vss_run(["vssadmin", "resize", "shadowstorage", f"/for={v}", f"/on={v}", "/maxsize=10%"])
    L("    resize shadowstorage: " + ((out.splitlines() or ["?"])[-1][:160]))
    out = _vss_run(["vssadmin", "delete", "shadows", f"/for={v}", "/oldest", "/quiet"])
    L("    borrar sombra vieja: " + ((out.splitlines() or ["?"])[-1][:160]))
    ensure_vss_services(log)
def valid_shadow_vid(vid: str) -> bool:
    """Solo 'X:\' o '\\?\Volume{GUID}\'. Rechaza paths CIM/WMI que rompen PowerShell."""
    if not vid:
        return False
    v = vid.strip()
    if len(v) == 3 and v[1] == ":" and v[2] in ("\\", "/"):
        return v[0].isalpha()
    return v.startswith("\\\\?\\Volume{")


def create_shadow(volume_id: str, log=None, _retried: bool = False) -> Dict[str, str]:
    """Crea ShadowCopy de un volumen. volume_id: 'C:\\' o '\\\\?\\Volume{GUID}\\\\'. Devuelve {id, device}.

    Si falla la primera vez: diagnostica + auto-repara (shadowstorage, sombra vieja,
    servicios) y reintenta una vez. rc=9 suele ser swprv parado o sin storage asociado.
    """
    if not valid_shadow_vid(volume_id):
        raise RuntimeError(f"VolumeId no válido para VSS (se esperaba 'X:\\' o '\\\\?\\Volume{{GUID}}\\'): {volume_id[:120]}")
    vid = volume_id.replace("'", "''")
    ps = (
        f"$c = (Get-WmiObject -List Win32_ShadowCopy); "
        f"$r = $c.Create('{vid}', 'ClientAccessible'); "
        f"if ($r.ReturnValue -ne 0) {{ throw \"Shadow Create rc=$($r.ReturnValue) para {vid}\" }}; "
        f"$s = Get-WmiObject Win32_ShadowCopy | Where-Object {{ $_.ID -eq $r.ShadowID }}; "
        f"@{{ ID=$s.ID; Device=$s.DeviceObject }} | ConvertTo-Json -Compress"
    )
    try:
        out = _ps(ps, timeout=120)
        data = json.loads(out)
    except Exception as e:
        if not _retried:
            if log:
                log(f"    Shadow falló ({e}). Diagnosticando y auto-reparando ...")
            vss_diagnose(volume_id, log)
            _vss_remediate(volume_id, log)
            if log:
                log("    Reintentando crear sombra ...")
            return create_shadow(volume_id, log, _retried=True)
        diag = vss_diagnose(volume_id, log)
        raise RuntimeError(
            f"Shadow Create falló para {volume_id} ({e}). [{diag}] "
            "Manual: `vssadmin list writers` (todos Stable), `vssadmin list shadowstorage`, "
            "servicios VSS y swprv en ejecución.") from e
    dev = str(data.get("Device", "")).rstrip("\\")
    return {"id": str(data.get("ID", "")), "device": dev}


def delete_shadow(shadow_id: str) -> None:
    try:
        _ps(f"(Get-WmiObject Win32_ShadowCopy | Where-Object {{ $_.ID -eq '{shadow_id}' }}).Delete()", timeout=60)
    except Exception:
        pass


# ---------- Espacio de instantáneas (diff area) ----------
# Si el volumen se escribe mucho durante la copia (p. ej. Windows Update), el espacio de
# instantáneas llega a su máximo y Windows BORRA la sombra a mitad (evento Volsnap 33):
# la lectura falla con "[Errno 13] Permission denied". Se amplía el máximo mientras dura
# la copia y se restaura el valor original al terminar.
_VSS_UNBOUNDED = 2 ** 63          # MaxSpace >= esto = sin límite (UINT64 máx en WMI)
SHADOW_ROOM_SHARE = 0.6           # margen: usado + 60 % del espacio libre del volumen


def _shadow_storage_info(volume_id: str) -> Dict[str, object] | None:
    """MaxSpace/UsedSpace de la sombra del volumen + libre. Vía WMI (no depende del idioma)."""
    vid = (volume_id or "").replace("'", "''")
    ps = (
        f"$vid = '{vid}'; "
        "if ($vid -match '^[A-Za-z]:') { $v = Get-CimInstance Win32_Volume | Where-Object { "
        "$_.DriveLetter -eq $vid.Substring(0,2).ToUpper() } | Select-Object -First 1 } "
        "else { $v = Get-CimInstance Win32_Volume | Where-Object { $_.DeviceID -eq $vid } | Select-Object -First 1 }; "
        "if (-not $v) { 'null'; return }; "
        "$s = Get-CimInstance Win32_ShadowStorage | Where-Object { $_.Volume.DeviceID -eq $v.DeviceID } | Select-Object -First 1; "
        "[pscustomobject]@{ Dev=[string]$v.DeviceID; Free=[string]$v.FreeSpace; Found=[bool]$s; "
        "Max=[string]$s.MaxSpace; Used=[string]$s.UsedSpace } | ConvertTo-Json -Compress"
    )
    data = _parse_ps_json(_ps(ps, timeout=90))
    if not data:
        return None
    d = data[0]

    def num(k):
        try:
            return int(str(d.get(k) or "0").strip() or 0)
        except ValueError:
            return 0
    return {"dev": str(d.get("Dev") or ""), "found": bool(d.get("Found")),
            "free": num("Free"), "max": num("Max"), "used": num("Used")}


def _set_shadow_max(dev: str, value: int) -> None:
    dev_q = dev.replace("'", "''")
    _ps(
        f"$s = Get-CimInstance Win32_ShadowStorage | Where-Object {{ $_.Volume.DeviceID -eq '{dev_q}' }} "
        "| Select-Object -First 1; if (-not $s) { throw 'sin asociación de instantáneas' }; "
        f"Set-CimInstance -InputObject $s -Property @{{MaxSpace=[uint64]{int(value)}}} -ErrorAction Stop; 'OK'",
        timeout=90)


def ensure_shadow_room(volume_id: str, log=None) -> Dict[str, object] | None:
    """Amplía temporalmente el máximo de instantáneas del volumen. Devuelve lo necesario para
    restaurarlo (o None si no hizo falta / no se pudo). Nunca lanza."""
    def L(m):
        if log:
            log(m)
    name = _vss_for(volume_id) or volume_id
    try:
        info = _shadow_storage_info(volume_id)
    except Exception as e:
        L(f"  (no se pudo consultar el espacio de instantáneas de {name} — {e})")
        return None
    if not info or not info["found"] or not info["dev"]:
        return None
    gb = lambda n: f"{n / 1024**3:.1f} GB"  # noqa: E731
    mx, used, free = int(info["max"]), int(info["used"]), int(info["free"])
    if mx >= _VSS_UNBOUNDED:
        L(f"  espacio de instantáneas de {name} — sin límite.")
        return None
    target = used + int(free * SHADOW_ROOM_SHARE)
    if target <= mx:
        L(f"  espacio de instantáneas de {name} — máximo {gb(mx)} (suficiente).")
        return None
    try:
        _set_shadow_max(str(info["dev"]), target)
    except Exception as e:
        L(f"  AVISO: no se pudo ampliar el espacio de instantáneas de {name} ({e}). "
          f"Máximo actual {gb(mx)}: si Windows escribe mucho en {name} durante la copia, "
          "puede borrar la sombra.")
        return None
    L(f"  espacio de instantáneas de {name} — máximo ampliado de {gb(mx)} a {gb(target)} "
      "mientras dura la copia (se restaura al terminar).")
    return {"dev": info["dev"], "orig": mx, "name": name}


def restore_shadow_room(items, log=None) -> None:
    """Devuelve el máximo de instantáneas a su valor original. Nunca lanza."""
    for it in items or []:
        if not it:
            continue
        try:
            _set_shadow_max(str(it["dev"]), int(it["orig"]))
            if log:
                log(f"  espacio de instantáneas de {it['name']} — restaurado a "
                    f"{int(it['orig']) / 1024**3:.1f} GB.")
        except Exception as e:
            if log:
                log(f"  AVISO: no se pudo restaurar el espacio de instantáneas de {it['name']} ({e}). "
                    f"Valor original: {int(it['orig'])} bytes.")


def _open_raw(path: str):
    # Abrir volumen/disco raw en binario. Requiere admin.
    return open(path, "rb")


def _make_sparse(raw: Path, size_bytes: int, log=None) -> None:
    raw.parent.mkdir(parents=True, exist_ok=True)
    if raw.exists():
        raw.unlink()
    # Crear vacío + sparse flag + truncar (no aloca huecos)
    raw.touch()
    try:
        run_hidden(["fsutil", "sparse", "setflag", str(raw)], capture_output=True, timeout=30)
    except Exception as e:
        if log:
            log(f"(sparse flag no disponible: {e}, sigo igual)")
    with open(raw, "r+b") as f:
        f.truncate(size_bytes)


def export_disk_to_qcow2(
    disk_number: int,
    qemu_img_exe: Path,
    output_qcow2: Path,
    log: Callable[[str], None] | None = None,
    keep_raw: bool = False,
    tmp_dir: Path | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Exporta el disco físico N DIRECTO a qcow2. Sin VHDX."""
    def L(m: str):
        if log:
            log(m)

    disks = {d.number: d for d in list_disks()}
    if disk_number not in disks:
        raise RuntimeError(f"Disco {disk_number} no encontrado. Discos: {list(disks)}")
    disk = disks[disk_number]
    L(f"Disco {disk.number}: {disk.friendly} ({disk.size_bytes/1024**3:.1f} GiB, {disk.partition_style})")
    layout = get_disk_layout(disk_number)
    if not layout:
        raise RuntimeError(f"Sin particiones legibles en disco {disk_number}.")
    for p in layout:
        L(f"  Part{p.number}: off={p.offset} size={p.size/1024**2:.0f} MiB letra='{p.drive_letter}' fs={p.filesystem} vid='{p.volume_id}'")

    if output_qcow2.suffix.lower() != ".qcow2":
        output_qcow2 = output_qcow2.with_suffix(".qcow2")
    output_qcow2.parent.mkdir(parents=True, exist_ok=True)
    raw = (tmp_dir or output_qcow2.parent) / (output_qcow2.stem + f".disk{disk_number}.raw.tmp")
    L(f"RAW sparse temporal: {raw}")

    # 1) Shadows por cada partición con volumen
    shadows: Dict[int, Dict[str, str]] = {}
    shadow_fail: list[str] = []
    try:
        for p in layout:
            if not p.volume_id:
                L(f"  Part{p.number} sin volumen -> hueco (suele ser MSR/reservada).")
                continue
            if vss_impossible(p):
                L(f"  Part{p.number} EFI/FAT32: VSS imposible por diseño, irá en directo.")
                continue
            try:
                L(f"  Creando Shadow de {p.volume_id} ...")
                s = create_shadow(p.volume_id, L)
                shadows[p.number] = s
                L(f"    Shadow OK: {s['device']}")
            except Exception as e:
                L(f"    AVISO Shadow Part{p.number} falló ({e}).")
                shadow_fail.append(f"Part{p.number}")
        data_parts = [p for p in layout if needs_shadow(p)]
        if data_parts and not shadows:
            raise RuntimeError(
                "VSS no creó ninguna copia de sombra (fallaron: %s). Revisa Admin, servicio VSS, "
                "espacio en C: y `vssadmin list writers`." % ", ".join(shadow_fail))
        for p in data_parts:
            if p.number not in shadows:
                raise RuntimeError(
                    f"Part{p.number} ({p.size/1024**3:.1f} GiB) sin copia de sombra. Abortado.")

        # 2) RAW sparse
        _make_sparse(raw, disk.size_bytes, log=L)

        # 3) Cabecera + cola GPT/MBR desde disco live (estable, pocos bytes)
        live = rf"\\.\PhysicalDrive{disk_number}"
        with _open_raw(live) as src, open(raw, "r+b") as dst:
            src.seek(0)
            head = src.read(min(HEAD_TAIL, disk.size_bytes))
            dst.seek(0)
            dst.write(head)
            # Cola GPT backup
            try:
                tail_size = min(HEAD_TAIL, disk.size_bytes - len(head))
                if tail_size > 0:
                    src.seek(disk.size_bytes - tail_size)
                    tail = src.read(tail_size)
                    dst.seek(disk.size_bytes - tail_size)
                    dst.write(tail)
            except Exception as e:
                L(f"  (cola GPT no copiada: {e})")

        # 4) Copiar cada partición desde su Shadow (o live si no hubo shadow)
        done = 0
        with open(raw, "r+b") as dst:
            for p in layout:
                # Saltar áreas ya cubiertas por cabecera/cola si la partición es tiny de servicio? No: copiar igual.
                src_path = None
                if p.number in shadows:
                    src_path = shadows[p.number]["device"]
                if src_path:
                    L(f"  Copiando Part{p.number} desde Shadow ({p.size/1024**3:.2f} GiB) ...")
                    try:
                        got = 0
                        with _open_raw(src_path) as src:
                            for n in _stream_copy(src, dst, p.offset, p.size):
                                got += n
                                done += n
                                if progress:
                                    try:
                                        progress(done, disk.size_bytes)
                                    except Exception:
                                        pass
                        if got < p.size * 0.99:
                            raise RuntimeError(
                                f"Shadow Part{p.number} devolvió solo {got/1024**3:.2f} de "
                                f"{p.size/1024**3:.2f} GiB. Abortado.")
                    except Exception as e:
                        raise RuntimeError(f"Fallo leyendo Shadow Part{p.number} ({src_path}): {e}")
                else:
                    # Sin shadow: copiable en directo si es pequeña o FAT/EFI estática.
                    if live_copy_ok(p):
                        L(f"  Copiando Part{p.number} desde live ({p.size/1024**2:.0f} MiB, estática) ...")
                        try:
                            got_live = 0
                            with _open_raw(live) as src:
                                src.seek(p.offset)
                                for n in _stream_copy_at(src, dst, p.offset, p.size, src_is_offset=True):
                                    got_live += n
                                    done += n
                                    if progress:
                                        try:
                                            progress(done, disk.size_bytes)
                                        except Exception:
                                            pass
                            if got_live < p.size * 0.99:
                                raise RuntimeError(
                                    f"Live Part{p.number} devolvió solo {got_live/1024**2:.1f} de "
                                    f"{p.size/1024**2:.1f} MiB. Abortado.")
                        except Exception as e:
                            raise RuntimeError(f"Live Part{p.number} falló ({e}).")
                    else:
                        raise RuntimeError(
                            f"Part{p.number} ({p.size/1024**3:.1f} GiB) sin volumen visible. "
                            "Móntala con letra y reintenta.")
                L(f"    Part{p.number} OK.")
    finally:
        for pnum, s in shadows.items():
            try:
                delete_shadow(s["id"])
                L(f"  Shadow Part{pnum} eliminado.")
            except Exception:
                pass

    # 5) Convertir RAW sparse -> qcow2 (única conversión, directa)
    L(f"Convirtiendo RAW -> qcow2 (único paso): {raw} -> {output_qcow2}")
    cmd = [str(qemu_img_exe), "convert", "-p", "-O", "qcow2", "-c", str(raw), str(output_qcow2)]
    L("  " + " ".join(cmd))
    proc = popen_hidden(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    for line in proc.stdout:
        if line.strip():
            L("  qemu-img: " + line.strip())
    if proc.wait() != 0:
        raise RuntimeError("qemu-img convert falló.")
    # Verificar formato (sin ventana)
    info = run_hidden([str(qemu_img_exe), "info", str(output_qcow2)], capture_output=True, text=True, timeout=30)
    if "qcow2" not in info.stdout.lower():
        raise RuntimeError("El fichero resultante no es qcow2.")
    L(f"QCOW2 OK: {output_qcow2} ({output_qcow2.stat().st_size/1024**3:.2f} GiB)")
    if not keep_raw:
        try:
            raw.unlink()
            L("RAW temporal eliminado (ahorro espacio).")
        except Exception:
            pass
    return output_qcow2


def _stream_copy(src, dst, dst_offset: int, total: int):
    """Copia total bytes desde src(pos 0) a dst(dst_offset). Salta bloques cero (sparse). Yields bytes procesados."""
    dst.seek(dst_offset)
    left = total
    zero = 0
    while left > 0:
        n = min(CHUNK, left)
        buf = src.read(n)
        if not buf:
            break
        if buf.strip(b"\x00") == b"":
            # Hueco: avanzar sin escribir (queda sparse/cero)
            dst.seek(dst.tell() + len(buf))
            zero += len(buf)
        else:
            dst.write(buf)
        left -= len(buf)
        yield len(buf)
    # Si src era más corto (shadow expone solo datos útiles), el resto queda en cero: correcto.


def _stream_copy_at(src, dst, dst_offset: int, total: int, src_is_offset: bool = False):
    dst.seek(dst_offset)
    left = total
    while left > 0:
        n = min(CHUNK, left)
        buf = src.read(n)
        if not buf:
            break
        if buf.strip(b"\x00") == b"":
            dst.seek(dst.tell() + len(buf))
        else:
            dst.write(buf)
        left -= len(buf)
        yield len(buf)
