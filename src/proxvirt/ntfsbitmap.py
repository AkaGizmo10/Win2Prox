"""Mapa de clusters usados de un volumen NTFS (FSCTL_GET_VOLUME_BITMAP).

Para migraciones: leer SOLO los clusters ocupados en vez del disco entero.
Un disco de 250 GB con 52 GB usados pasa de leer 250 GB a leer ~52 GB.
Los huecos libres ni se tocan (ni lectura local, ni red, ni sparse).

Solo ctypes (sin dependencias). Si el volumen no es NTFS (ReFS, FAT) o el
FSCTL falla, devuelve None y el llamador usa lectura secuencial completa.
"""
from __future__ import annotations

import ctypes
import struct
from ctypes import wintypes
from typing import Callable

FSCTL_GET_NTFS_VOLUME_DATA = 0x90064
FSCTL_GET_VOLUME_BITMAP = 0x9006F
GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
ERROR_MORE_DATA = 234
OUT_BUF = 1 << 20  # 1 MiB de bitmap por llamada = 8 M clusters/llamada
GAP_MERGE = 1024 * 1024  # huecos <= 1 MiB se absorben (menos I/Os)

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                             wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                             wintypes.HANDLE]
_k32.CreateFileW.restype = wintypes.HANDLE
_k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
                                 wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                 ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
_k32.DeviceIoControl.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.restype = wintypes.BOOL

_BAD_HANDLE = wintypes.HANDLE(-1).value

# Tabla: byte -> [(bit_ini, longitud)] de rachas a 1 (bit0 = LCN menor).
_RUNS: list[list[tuple[int, int]]] = []
for _b in range(256):
    _rs: list[tuple[int, int]] = []
    _i = 0
    while _i < 8:
        if (_b >> _i) & 1:
            _j = _i
            while _j < 8 and ((_b >> _j) & 1):
                _j += 1
            _rs.append((_i, _j - _i))
            _i = _j
        else:
            _i += 1
    _RUNS.append(_rs)


def _open_vol(path: str):
    h = _k32.CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                         None, OPEN_EXISTING, 0, None)
    if not h or h == _BAD_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    return h


def _cluster_bytes(h) -> tuple[int, int]:
    """(bytes_por_cluster, total_clusters) vía FSCTL_GET_NTFS_VOLUME_DATA."""
    out = ctypes.create_string_buffer(96)
    ret = wintypes.DWORD(0)
    ok = _k32.DeviceIoControl(h, FSCTL_GET_NTFS_VOLUME_DATA, None, 0,
                              out, 96, ctypes.byref(ret), None)
    if not ok or ret.value < 48:
        raise ctypes.WinError(ctypes.get_last_error())
    total_clusters = struct.unpack("<q", out.raw[16:24])[0]
    cluster = struct.unpack("<I", out.raw[44:48])[0]
    if not cluster or not total_clusters:
        raise RuntimeError("NTFS_VOLUME_DATA sin cluster/total")
    return cluster, total_clusters


def ensure_manage_volume_privilege(log=None) -> bool:
    """Habilita SeManageVolumePrivilege (lo exigen los FSCTL de volumen)."""
    def L(m):
        if log:
            log(m)
    try:
        class LUID(ctypes.Structure):
            _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

        class LUID_AND_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]

        class TOKEN_PRIVILEGES(ctypes.Structure):
            _fields_ = [("PrivilegeCount", wintypes.DWORD),
                        ("Privileges", LUID_AND_ATTRIBUTES * 1)]

        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.HANDLE)]
        k32.OpenProcessToken.restype = wintypes.BOOL
        adv.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                              ctypes.POINTER(LUID)]
        adv.LookupPrivilegeValueW.restype = wintypes.BOOL
        adv.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL,
                                              ctypes.POINTER(TOKEN_PRIVILEGES),
                                              wintypes.DWORD, wintypes.LPVOID,
                                              wintypes.LPVOID]
        adv.AdjustTokenPrivileges.restype = wintypes.BOOL

        TOKEN_QUERY = 0x8
        TOKEN_ADJUST = 0x20
        SE_ENABLED = 0x2
        htok = wintypes.HANDLE(0)
        if not k32.OpenProcessToken(k32.GetCurrentProcess(), TOKEN_QUERY | TOKEN_ADJUST,
                                    ctypes.byref(htok)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            luid = LUID()
            if not adv.LookupPrivilegeValueW(None, "SeManageVolumePrivilege",
                                             ctypes.byref(luid)):
                raise ctypes.WinError(ctypes.get_last_error())
            tp = TOKEN_PRIVILEGES(1, (LUID_AND_ATTRIBUTES(luid, SE_ENABLED),))
            adv.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL,
                                                  ctypes.POINTER(TOKEN_PRIVILEGES),
                                                  wintypes.DWORD, wintypes.LPVOID,
                                                  wintypes.LPVOID]
            adv.AdjustTokenPrivileges.restype = wintypes.BOOL
            if not adv.AdjustTokenPrivileges(htok, False, ctypes.byref(tp), 0, None, None):
                raise ctypes.WinError(ctypes.get_last_error())
            err = ctypes.get_last_error()
            if err == 1300:  # ERROR_NOT_ALL_ASSIGNED
                L("  privilegio SeManageVolumePrivilege NO concedido al token (1300).")
                return False
            if err != 0:
                L(f"  AdjustTokenPrivileges aviso: WinError {err}.")
            L("  privilegio SeManageVolumePrivilege habilitado.")
            return True
        finally:
            _k32.CloseHandle(htok)
    except Exception as e:
        L(f"  (no se pudo habilitar SeManageVolumePrivilege: {e})")
        return False


def get_used_ranges(paths, log: Callable[[str], None] | None = None,
                    gap_merge: int = GAP_MERGE) -> list[tuple[int, int]] | None:
    """Rachas usadas [(offset, len)] en bytes. paths: sombra primero, live después.

    Estrategias en orden: 1) leer el fichero $Bitmap (sin FSCTL raros),
    2) FSCTL_GET_VOLUME_BITMAP, 3) None = lectura secuencial completa.
    """
    def L(m):
        if log:
            log(m)
    ensure_manage_volume_privilege(L)
    for path in paths:
        try:
            return _bitmap_file_of(path, L, gap_merge)
        except Exception as e:
            L(f"  bitmap-fichero {path[-40:]} falló: {e}.")
    last_err = ""
    for path in paths:
        try:
            return _bitmap_of(path, L, gap_merge)
        except Exception as e:
            last_err = f"{path[-40:]}: {e}"[:120]
            L(f"  bitmap intento fallido ({last_err}).")
            continue
    L(f"  bitmap no disponible ({last_err}): lectura completa con salto de ceros.")
    return None


def _parse_bitmap(chunks: list[tuple[int, bytes]], cluster: int,
                  gap_merge: int = GAP_MERGE) -> list[tuple[int, int]]:
    """chunks=[(lcn_ini, bitmap)] -> rachas [(offset_bytes, len_bytes)] fusionadas."""
    lcn_runs: list[tuple[int, int]] = []  # (lcn_ini, lcn_fin_exclusivo)
    open_start: int | None = None
    open_end = 0
    for start, bits in chunks:
        base = start
        for bi, byte in enumerate(bits):
            b0 = base + bi * 8
            if byte == 0:
                if open_start is not None:
                    lcn_runs.append((open_start, open_end))
                    open_start = None
                continue
            if byte == 0xFF:
                if open_start is None or open_end != b0:
                    if open_start is not None:
                        lcn_runs.append((open_start, open_end))
                    open_start = b0
                open_end = b0 + 8
                continue
            for (s, ln) in _RUNS[byte]:
                a = b0 + s
                if open_start is not None and a == open_end:
                    open_end = a + ln
                else:
                    if open_start is not None:
                        lcn_runs.append((open_start, open_end))
                    open_start, open_end = a, a + ln
            if not (byte & 0x80):
                lcn_runs.append((open_start, open_end))
                open_start = None
    if open_start is not None:
        lcn_runs.append((open_start, open_end))
    gap_lcn = max(0, gap_merge // cluster)
    ranges: list[tuple[int, int]] = []
    cs, ce = -1, -1
    for s, e in lcn_runs:
        if ce >= 0 and s <= ce + gap_lcn:
            ce = max(ce, e)
        else:
            if ce >= 0:
                ranges.append((cs * cluster, (ce - cs) * cluster))
            cs, ce = s, e
    if ce >= 0:
        ranges.append((cs * cluster, (ce - cs) * cluster))
    return ranges


# ---------- Plan B: leer el fichero $Bitmap (sin FSCTL) ----------
def _parse_bootsector(buf: bytes) -> tuple[int, int, int, int, int | None]:
    """(bytes_sector, sectores_cluster, mft_lcn, bytes_registro_MFT, tamaño_fs_bytes|None)."""
    if len(buf) < 512 or buf[3:11] != b"NTFS    ":
        raise RuntimeError("boot sector no NTFS")
    bps = struct.unpack("<H", buf[11:13])[0]
    spc = buf[13]
    mft_lcn = struct.unpack("<Q", buf[48:56])[0]
    cps = struct.unpack("<b", buf[64:65])[0]
    total_sectors = struct.unpack("<Q", buf[40:48])[0]
    cluster = bps * spc
    record = (cps * cluster) if cps > 0 else (1 << (-cps))
    if not (bps and spc and cluster and record):
        raise RuntimeError("BPB NTFS inválido")
    fs_size = total_sectors * bps if total_sectors else None
    return bps, spc, mft_lcn, record, fs_size


def _decode_runlist(raw: bytes) -> list[tuple[int, int]]:
    """runlist NTFS -> [(lcn, nº clusters)]."""
    runs: list[tuple[int, int]] = []
    pos, prev = 0, 0
    while pos < len(raw):
        header = raw[pos]
        pos += 1
        if header == 0:
            break
        llen, olen = header & 0xF, header >> 4
        if not llen or pos + llen + olen > len(raw) + 1:
            raise RuntimeError("runlist corrupta")
        length = int.from_bytes(raw[pos:pos + llen], "little")
        pos += llen
        off = int.from_bytes(raw[pos:pos + olen], "little", signed=True) if olen else 0
        pos += olen
        lcn = prev + off
        if length <= 0:
            raise RuntimeError("runlist long 0")
        runs.append((lcn, length))
        prev = lcn
    return runs


def _find_bitmap_data(rec: bytes):
    """Registro MFT nº6 -> ('resident', bytes) | ('runs', [(lcn, clusters)], real_size)."""
    if rec[:4] != b"FILE":
        raise RuntimeError("registro MFT inválido (no FILE)")
    off = struct.unpack("<H", rec[20:22])[0]
    for _ in range(32):
        if off + 8 > len(rec):
            raise RuntimeError("$DATA no encontrado")
        atype = struct.unpack("<I", rec[off:off + 4])[0]
        if atype == 0xFFFFFFFF:
            raise RuntimeError("$DATA no encontrado (fin attrs)")
        alen = struct.unpack("<I", rec[off + 4:off + 8])[0]
        if alen < 16 or off + alen > len(rec):
            raise RuntimeError("atributo corrupto")
        if atype == 0x80:
            nonres = rec[off + 8]
            if nonres == 0:
                vlen = struct.unpack("<I", rec[off + 16:off + 20])[0]
                voff = struct.unpack("<H", rec[off + 20:off + 22])[0]
                return ("resident", bytes(rec[off + voff:off + voff + vlen]))
            low = struct.unpack("<Q", rec[off + 16:off + 24])[0]
            if low != 0:
                raise RuntimeError("$Bitmap con VCN inicial != 0")
            runoff = struct.unpack("<H", rec[off + 32:off + 34])[0]
            real = struct.unpack("<Q", rec[off + 48:off + 56])[0]
            return ("runs", _decode_runlist(rec[off + runoff:off + alen]), real)
        off += alen
    raise RuntimeError("$DATA no encontrado (tope)")


def _bitmap_file_of(path: str, L, gap_merge: int) -> list[tuple[int, int]]:
    """Lee $Bitmap abriendo el volumen como fichero (open+seek+read, probado)."""
    with open(path, "rb") as fh:
        boot = fh.read(4096)
        bps, spc, mft_lcn, record, fs_size = _parse_bootsector(boot)
        cluster = bps * spc
        fh.seek(mft_lcn * cluster + 6 * record)
        rec = fh.read(record)
        kind, payload, *rest = _find_bitmap_data(rec) + (None,)
        if kind == "resident":
            bitmap = payload
        else:
            runs, real = payload, rest[0]
            parts = []
            for lcn, n in runs:
                fh.seek(lcn * cluster)
                parts.append(fh.read(n * cluster))
            bitmap = b"".join(parts)[:real]
        if not bitmap:
            raise RuntimeError("$Bitmap vacío")
    ranges = _parse_bitmap([(0, bitmap)], cluster, gap_merge)
    if fs_size:
        # El filesystem puede ser menor que la partición (cola parcial
        # inservible): recortar o el device devuelve EOF.
        clipped = [(ro, min(rn, fs_size - ro)) for (ro, rn) in ranges
                   if rn > 0 and ro < fs_size]
        if len(clipped) != len(ranges):
            L(f"  bitmap-fichero: recortada cola fantasma "
              f"({sum(n for _, n in ranges)/1024**2:.1f} -> "
              f"{sum(n for _, n in clipped)/1024**2:.1f} MiB usados).")
        ranges = clipped
    used = sum(n for _, n in ranges)
    L(f"  bitmap-fichero {path[-24:]}: {used / 1024**3:.2f} GiB usados en {len(ranges)} tramos "
      f"(cluster {cluster} B).")
    return ranges


def _bitmap_of(path: str, L, gap_merge: int) -> list[tuple[int, int]]:
    stage = "abrir"
    try:
        h = _open_vol(path)
        try:
            stage = "NTFS_VOLUME_DATA"
            cluster, total_clusters = _cluster_bytes(h)
            L(f"  NTFS en {path[-24:]}: cluster={cluster} B, total={total_clusters} clusters.")
            stage = "VOLUME_BITMAP"
            ranges = None
            last = RuntimeError("sin intentos")
            for cfg_name, outlen in (("lcn", 16 + OUT_BUF), ("null", 16 + 65536)):
                try:
                    out = ctypes.create_string_buffer(outlen)
                    chunks: list[tuple[int, bytes]] = []
                    lcn = 0
                    guard = total_clusters // ((outlen - 16) * 8) + 16
                    for _ in range(max(guard, 4)):
                        inb = struct.pack("<q", lcn) if cfg_name == "lcn" else None
                        ret = wintypes.DWORD(0)
                        ok = _k32.DeviceIoControl(h, FSCTL_GET_VOLUME_BITMAP,
                                                  inb, 8 if inb else 0,
                                                  out, outlen, ctypes.byref(ret), None)
                        n = ret.value
                        if not ok and ctypes.get_last_error() not in (0, ERROR_MORE_DATA):
                            raise ctypes.WinError(ctypes.get_last_error())
                        if n < 16:
                            raise RuntimeError("BITMAP sin cabecera")
                        start, size = struct.unpack("<qq", out.raw[:16])
                        if size <= 0:
                            break
                        chunks.append((start, out.raw[16:16 + size]))
                        lcn = start + size * 8
                    else:
                        raise RuntimeError("BITMAP no terminó (guarda)")
                    ranges = _parse_bitmap(chunks, cluster, gap_merge)
                    fsb = total_clusters * cluster
                    clipped = [(ro, min(rn, fsb - ro)) for (ro, rn) in ranges
                               if rn > 0 and ro < fsb]
                    if len(clipped) != len(ranges):
                        L(f"  bitmap: recortada cola fantasma "
                          f"({sum(n for _, n in ranges)/1024**2:.1f} -> "
                          f"{sum(n for _, n in clipped)/1024**2:.1f} MiB usados).")
                    ranges = clipped
                    if cfg_name != "lcn":
                        L(f"  bitmap funcionó con variante {cfg_name}.")
                    break
                except Exception as e:
                    last = e
                    L(f"    variante {cfg_name} falló: {e}")
                    continue
            if ranges is None:
                raise last
            used = sum(n for _, n in ranges)
            L(f"  bitmap {path[-24:]}: {used / 1024**3:.2f} GiB usados en {len(ranges)} tramos "
              f"(cluster {cluster} B).")
            return ranges
        finally:
            try:
                _k32.CloseHandle(h)
            except Exception:
                pass
    except Exception as e:
        raise RuntimeError(f"etapa {stage}: {e}") from e
