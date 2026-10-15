"""Utilidades Windows: ejecutar PowerShell / qemu-img / fsutil sin ventana parpadeante.

En un .exe --windowed, cada subprocess a una app de consola (powershell.exe,
qemu-img.exe, fsutil.exe, disk2vhd.exe) abre un flash negro. Con
CREATE_NO_WINDOW + STARTUPINFO SW_HIDE no aparece nada.
"""
from __future__ import annotations

import subprocess
from typing import Any

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _hidden_startupinfo() -> Any:
    try:
        si = subprocess.STARTUPINFO()  # type: ignore[attr-defined]
        try:
            si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
            si.wShowWindow = 0  # SW_HIDE
        except Exception:
            pass
        return si
    except Exception:
        return None


def run_hidden(*args: Any, **kw: Any) -> subprocess.CompletedProcess:
    kw.setdefault("creationflags", CREATE_NO_WINDOW)
    si = _hidden_startupinfo()
    if si is not None:
        kw.setdefault("startupinfo", si)
    return subprocess.run(*args, **kw)


def popen_hidden(*args: Any, **kw: Any) -> subprocess.Popen:
    kw.setdefault("creationflags", CREATE_NO_WINDOW)
    si = _hidden_startupinfo()
    if si is not None:
        kw.setdefault("startupinfo", si)
    return subprocess.Popen(*args, **kw)
