"""SSH con fallback a keyboard-interactive (algunos Proxmox solo permiten ese método).

paramiko connect(password=...) falla con 'Bad authentication type' si el servidor
anuncia solo keyboard-interactive. En ese caso reintentamos auth_interactive
respondiendo al prompt de password (y al de código 2FA si lo pide y tenemos OTP).
"""
from __future__ import annotations

from typing import Callable


def ssh_connect(host: str, port: int, username: str, password: str,
                otp: str = "", timeout: int = 20,
                log: Callable[[str], None] | None = None):
    """Devuelve SSHClient conectado. Soporta password y keyboard-interactive."""
    import paramiko

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(hostname=host, port=int(port), username=username, password=password,
                       timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
                       allow_agent=False, look_for_keys=False)
        return client
    except Exception as e:
        msg = str(e)
        if "keyboard-interactive" not in msg.lower():
            raise

    # Fallback: el transporte ya está abierto, solo falló el método de auth.
    if log:
        log("SSH exige keyboard-interactive, reintentando ...")
    transport = client.get_transport()
    if transport is None or not transport.is_active():
        raise RuntimeError(f"SSH falló ({msg[:200]}). El servidor no admite password ni interactivo.")

    otp_clean = (otp or "").strip()
    seen: list[str] = []

    def _handler(title, instructions, prompt_list):
        for prompt, _echo in prompt_list:
            t = (prompt or "").strip()
            if t and t not in seen:
                seen.append(t)
        answers = []
        for prompt, _echo in prompt_list:
            pl = prompt.lower()
            if any(k in pl for k in ("verif", "otp", "token", "2fa", "two-factor", "second",
                                      "factor", "authenticator", "totp", "mfa", "code", "codigo", "código")):
                answers.append(otp_clean)
            elif any(k in pl for k in ("password", "contrase", "passcode", "passphrase")):
                answers.append(password)
            else:
                # prompt desconocido: si solo hay uno, probar password; si no, vacío
                answers.append(password if len(prompt_list) == 1 else "")
        return answers

    try:
        transport.auth_interactive(username, _handler)
    except Exception as e2:
        if log and seen:
            log(f"SSH pedía: {'; '.join(repr(s)[:60] for s in seen[:4])}")
        raise RuntimeError(f"SSH keyboard-interactive falló: {e2}. Revisa password de root del nodo.")
    if log and seen:
        log(f"SSH pedía: {'; '.join(repr(s)[:60] for s in seen[:4])}")
    return client
