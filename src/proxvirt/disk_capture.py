"""Captura del disco local en caliente usando VSS via disk2vhd (Sysinternals).

Por qué disk2vhd:
- Es herramienta firmada por Microsoft que usa Volume Shadow Copy (VSS),
  por lo que puede copiar el sistema en uso sin apagar.
- Evita tener que escribir un VSS writer en C++.
- Genera VHDX, que luego convertimos SIEMPRE a qcow2 con qemu-img.

Flujo: Volumenes seleccionados -> disk2vhd.exe -> .vhdx -> qemu-img convert -O qcow2
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List

from .winutil import popen_hidden, run_hidden

TOOLS_DIR = Path(os.environ.get("WIN2PROX_TOOLS", os.environ.get("PROXVIRT_TOOLS", Path.home() / ".win2prox" / "tools")))
DISK2VHD_URL = "https://download.sysinternals.com/files/Disk2vhd.zip"
DISK2VHD_EXE_NAMES = ("disk2vhd64.exe", "disk2vhd.exe")


@dataclass
class VolumeInfo:
    drive_letter: str  # "C:" o "" si no tiene letra (EFI, Recovery)
    label: str
    filesystem: str
    size_gb: float
    disk_number: int  # disco físico al que pertenece (-1 si desconocido)


def _run_powershell(ps: str, timeout: int = 30) -> str:
    # -NoProfile para velocidad, utf-8 para tildes. Sin ventana (winutil).
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps]
    out = run_hidden(cmd, capture_output=True, text=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError(f"PowerShell falló: {out.stderr.strip()[:500]}")
    return out.stdout.strip()


def detect_firmware() -> str:
    """Devuelve 'UEFI' o 'Legacy'. Lo usamos para sugerir BIOS OVMF vs SeaBIOS."""
    try:
        ps = (
            "Get-Partition | Where-Object { $_.GptType -eq '{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}' }"
            " | Select-Object -First 1 | ForEach-Object { 'UEFI' }; "
            "if (-not $?) { 'Legacy' }"
        )
        out = _run_powershell(
            "if (Get-Partition | Where-Object {$_.GptType -eq '{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}'})"
            " { 'UEFI' } else { 'Legacy' }"
        )
        return "UEFI" if "UEFI" in out.upper() else "Legacy"
    except Exception:
        # Fallback: si existe C:\\Windows\\Panther y BCD con winload.efi
        try:
            ps2 = "Test-Path $env:SystemRoot\\Panther"
            return "UEFI" if os.path.exists(r"C:\EFI") else "Legacy"
        except Exception:
            return "Legacy"


def list_volumes() -> List[VolumeInfo]:
    """Lista volúmenes. Versión robusta: un solo query, JSON siempre válido."""
    ps = (
        "Get-Volume | Where-Object { $_.DriveLetter -or $_.FileSystemLabel } | "
        "Select-Object @{n='Letter';e={ if ($_.DriveLetter) { \"$($_.DriveLetter):\" } else { \"\" } }}, "
        "@{n='Label';e={[string]$_.FileSystemLabel}}, "
        "@{n='FS';e={[string]$_.FileSystem}}, "
        "@{n='SizeGB';e={ if ($_.Size) { [math]::Round($_.Size/1GB,2) } else { 0 } }} | "
        "ConvertTo-Json -Compress"
    )
    try:
        out = _run_powershell(ps, timeout=40)
        if not out or not out.strip():
            return []
        s = out.strip()
        # PowerShell puede devolver 'null' si no hay nada
        if s.lower() == "null":
            return []
        data = json.loads(s)
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            return []
        vols: List[VolumeInfo] = []
        for v in data:
            try:
                vols.append(
                    VolumeInfo(
                        drive_letter=str(v.get("Letter") or ""),
                        label=str(v.get("Label") or ""),
                        filesystem=str(v.get("FS") or ""),
                        size_gb=float(v.get("SizeGB") or 0),
                        disk_number=-1,
                    )
                )
            except Exception:
                continue
        return [x for x in vols if x.drive_letter or x.label]
    except RuntimeError as e:
        # No enmascarar errores PS reales, pero dar contexto
        msg = str(e)
        if "Expecting value" in msg or "JSON" in msg.upper():
            return []
        raise RuntimeError(f"No se pudieron listar volúmenes: {e}")


def find_disk2vhd(tools_dir: Path = TOOLS_DIR) -> Path | None:
    for name in DISK2VHD_EXE_NAMES:
        cand = Path(tools_dir) / name
        if cand.exists():
            return cand
    # Buscar en PATH
    for name in DISK2VHD_EXE_NAMES:
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def ensure_disk2vhd(tools_dir: Path = TOOLS_DIR, log: Callable[[str], None] | None = None) -> Path:
    """Descarga Disk2vhd.zip de Sysinternals si no existe. Requiere aceptar EULA con /accepteula en ejecución."""
    found = find_disk2vhd(tools_dir)
    if found:
        return found
    tools_dir.mkdir(parents=True, exist_ok=True)
    zippath = tools_dir / "Disk2vhd.zip"
    if log:
        log(f"Descargando Disk2vhd desde Sysinternals a {zippath} ...")
    try:
        urllib.request.urlretrieve(DISK2VHD_URL, zippath)
    except Exception as e:
        raise RuntimeError(
            f"No se pudo descargar Disk2vhd ({e}). Descárgalo manualmente de "
            f"https://learn.microsoft.com/sysinternals/downloads/disk2vhd y colócalo en {tools_dir}"
        )
    with zipfile.ZipFile(zippath, "r") as z:
        z.extractall(tools_dir)
    try:
        zippath.unlink()
    except Exception:
        pass
    found = find_disk2vhd(tools_dir)
    if not found:
        raise RuntimeError(f"Disk2vhd no encontrado tras extraer en {tools_dir}")
    if log:
        log(f"Disk2vhd listo: {found}")
    return found


def build_volume_arg(volumes: List[str]) -> str:
    """disk2vhd acepta 'C: D:' o '*' para todo. volumes = ['C:', 'D:']."""
    vols = [v.strip() for v in volumes if v.strip()]
    if not vols:
        raise ValueError("Selecciona al menos un volumen (p. ej. C:).")
    # Si el usuario quiere TODO el disco físico, en la GUI marcara todos los volúmenes
    # con letra + aceptamos '*' como atajo.
    return " ".join(vols)


def run_disk2vhd(
    disk2vhd_exe: Path,
    volumes: List[str],
    output_vhdx: Path,
    log: Callable[[str], None] | None = None,
) -> None:
    """Ejecuta disk2vhd en caliente. Requiere admin. Usa VSS internamente."""
    output_vhdx = Path(output_vhdx)
    output_vhdx.parent.mkdir(parents=True, exist_ok=True)
    vol_arg = build_volume_arg(volumes)
    # Sintaxis: disk2vhd64.exe [/accepteula] <vol1 vol2 ...|*> <vhdx>
    cmd = [str(disk2vhd_exe), "/accepteula", *vol_arg.split(), str(output_vhdx)]
    if log:
        log(f"Ejecutando en caliente (VSS): {' '.join(cmd)}")
        log("Esto puede tardar según el tamaño usado. No apagues el equipo.")
    # disk2vhd escribe progreso a stdout; lo redirigimos al log (sin ventana)
    proc = popen_hidden(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    for line in proc.stdout:
        if log and line.strip():
            log("disk2vhd: " + line.strip())
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"disk2vhd falló con código {rc}. Ejecuta la app como Administrador.")
    if not output_vhdx.exists() or output_vhdx.stat().st_size == 0:
        raise RuntimeError("disk2vhd no generó el VHDX. Revisa espacio libre y permisos.")
    if log:
        gb = output_vhdx.stat().st_size / (1024**3)
        log(f"VHDX creado: {output_vhdx} ({gb:.2f} GiB)")
