"""Conversión SIEMPRE a qcow2 con qemu-img (bundled o descargable)."""
from __future__ import annotations

import os
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Callable

from .winutil import popen_hidden, run_hidden

TOOLS_DIR = Path(os.environ.get("WIN2PROX_TOOLS", os.environ.get("PROXVIRT_TOOLS", Path.home() / ".win2prox" / "tools")))

# qemu-img para Windows (builds de Cloudbase). El .zip contiene qemu-img.exe
QEMU_IMG_URLS = [
    "https://cloudbase.it/downloads/qemu-img-win-x64-2_3_0.zip",
]

QEMU_EXE = "qemu-img.exe"


def find_qemu_img(tools_dir: Path = TOOLS_DIR) -> Path | None:
    cand = Path(tools_dir) / QEMU_EXE
    if cand.exists():
        return cand
    found = shutil.which(QEMU_EXE)
    if found:
        return Path(found)
    # Buscar recursivo por si el zip trae subcarpeta
    if Path(tools_dir).exists():
        for p in Path(tools_dir).rglob(QEMU_EXE):
            return p
    return None


def ensure_qemu_img(tools_dir: Path = TOOLS_DIR, log: Callable[[str], None] | None = None) -> Path:
    found = find_qemu_img(tools_dir)
    if found:
        return found
    tools_dir.mkdir(parents=True, exist_ok=True)
    last_err = ""
    for url in QEMU_IMG_URLS:
        try:
            zippath = tools_dir / "qemu-img.zip"
            if log:
                log(f"Descargando qemu-img desde {url} ...")
            urllib.request.urlretrieve(url, zippath)
            import zipfile

            with zipfile.ZipFile(zippath, "r") as z:
                z.extractall(tools_dir)
            try:
                zippath.unlink()
            except Exception:
                pass
            found = find_qemu_img(tools_dir)
            if found:
                if log:
                    log(f"qemu-img listo: {found}")
                return found
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
            continue
    raise RuntimeError(
        "No se encontró qemu-img.exe. Instala QEMU para Windows o coloca qemu-img.exe en "
        f"{tools_dir}. Detalle: {last_err}"
    )


def convert_to_qcow2(
    qemu_img: Path,
    input_image: Path,
    output_qcow2: Path,
    log: Callable[[str], None] | None = None,
) -> Path:
    """Convierte VHDX/RAW/VMDK -> qcow2. SIEMPRE qcow2, sin excepción."""
    input_image = Path(input_image)
    output_qcow2 = Path(output_qcow2)
    if output_qcow2.suffix.lower() != ".qcow2":
        output_qcow2 = output_qcow2.with_suffix(".qcow2")
    output_qcow2.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(qemu_img), "convert", "-p", "-O", "qcow2", str(input_image), str(output_qcow2)]
    if log:
        log(f"Convirtiendo a qcow2 (obligatorio): {' '.join(cmd)}")
    proc = popen_hidden(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    for line in proc.stdout:
        if log and line.strip():
            # qemu-img -p pinta "  (12.34/100%)" ; lo pasamos tal cual
            log("qemu-img: " + line.strip())
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"qemu-img convert falló con código {rc}")
    if not output_qcow2.exists() or output_qcow2.stat().st_size == 0:
        raise RuntimeError("No se generó el qcow2.")
    # Verificación rápida
    try:
        info = run_hidden(
            [str(qemu_img), "info", str(output_qcow2)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if "qcow2" not in info.stdout.lower():
            raise RuntimeError(f"El fichero no parece qcow2:\n{info.stdout}")
        if log:
            log("Verificado: formato qcow2 OK.")
            for ln in info.stdout.splitlines()[:8]:
                log("  " + ln)
    except RuntimeError:
        raise
    except Exception:
        pass
    return output_qcow2
