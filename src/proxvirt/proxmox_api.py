"""Cliente mínimo de la API de Proxmox VE (usuario + password con ticket).

Auth: POST /api2/json/access/ticket {username, password}
  -> {"data": {"ticket": "PVE:...", "CSRFPreventionToken": "..."}}
Luego: Cookie PVEAuthCookie=<ticket> + header CSRFPreventionToken en POST/PUT/DELETE.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import re
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


@dataclass
class ProxmoxConnection:
    host: str  # IP o nombre, sin https:// (se limpia solo)
    port: int = 8006
    username: str = "root"  # sin @realm
    realm: str = "pam"  # pam | pve | ad | ldap...
    password: str = ""
    otp: str = ""  # código 2FA/TFA si está activado
    token_id: str = ""  # nombre del API token (sin 'user@realm!'). Si hay secret, se usa token en vez de password.
    token_secret: str = ""
    ssh_otp: str = ""  # código 2FA del SSH cuando es DISTINTO al de la web
    verify_ssl: bool = False

    @property
    def clean_otp(self) -> str:
        return re.sub(r"\s+", "", self.otp or "")

    @property
    def clean_ssh_otp(self) -> str:
        s = re.sub(r"\s+", "", self.ssh_otp or "")
        return s if s else self.clean_otp

    @property
    def use_token(self) -> bool:
        return bool((self.token_secret or "").strip())

    def sanitized_host(self) -> str:
        h = (self.host or "").strip()
        for prefix in ("https://", "http://"):
            if h.lower().startswith(prefix):
                h = h[len(prefix):]
        h = h.split("/")[0]  # quitar path
        # si pegó host:puerto, separar puerto
        if ":" in h and h.count(":") == 1:
            maybe_host, maybe_port = h.split(":", 1)
            if maybe_port.isdigit():
                h = maybe_host
                try:
                    self.port = int(maybe_port)
                except Exception:
                    pass
        return h.strip()

    @property
    def base(self) -> str:
        return f"https://{self.sanitized_host()}:{self.port}/api2/json"

    @property
    def full_username(self) -> str:
        u = self.username.strip()
        if "@" in u:
            return u
        return f"{u}@{self.realm}"

    def split_user_realm(self) -> tuple[str, str]:
        """Igual que el navegador: username pelado + realm separado."""
        u = (self.username or "").strip()
        r = (self.realm or "").strip() or "pam"
        if "@" in u:
            name, r2 = u.split("@", 1)
            return name.strip() or u, (r if r else r2.strip())
        return u, r


class ProxmoxClient:
    def __init__(self, conn: ProxmoxConnection, timeout: int = 30):
        self.conn = conn
        self.timeout = timeout
        self.s = requests.Session()
        self.s.verify = bool(conn.verify_ssl)
        self.ticket: str | None = None
        self.csrf: str | None = None

    # ---------- bajo nivel ----------
    def _url(self, path: str) -> str:
        if not path.startswith("/"):
            path = "/" + path
        return self.conn.base + path

    def login(self) -> None:
        if self.conn.use_token:
            # Sin ticket: el header Authorization va en cada request (sin CSRF).
            try:
                r = self.s.get(self._url("/version"), headers=self._token_header(), timeout=self.timeout)
            except Exception as e:
                raise RuntimeError(f"No se pudo contactar con Proxmox: {str(e)[:400]}")
            if r.status_code == 401:
                raise RuntimeError(
                    "Token rechazado (401). Revisa usuario@realm, nombre del token y secret "
                    "(el secret solo se muestra al crearlo). El token necesita privilegios "
                    "VM.Allocate + Datastore.AllocateSpace + Sys.AccessNetwork."
                )
            if r.status_code != 200:
                raise RuntimeError(f"Proxmox con token falló ({r.status_code}): {r.text[:400]}")
            self.ticket, self.csrf = None, None
            return
        url = self._url("/access/ticket")
        # Flujo idéntico al navegador PVE 9: primer paso con new-format (sin otp),
        # si responde ticket 'PVE:!tfa!' se completa con el TOTP en el paso 2.
        uname, rlm = self.conn.split_user_realm()
        payload: dict[str, str] = {"username": uname, "realm": rlm,
                                   "password": self.conn.password, "new-format": "1"}
        try:
            r = self.s.post(url, data=payload, timeout=self.timeout)
        except Exception as e:
            msg = str(e)
            if "Failed to establish" in msg or "Max retries" in msg or "ConnectTimeout" in msg or "NewConnectionError" in msg:
                raise RuntimeError(
                    f"No hay TCP hasta {self.conn.sanitized_host()}:{self.conn.port}. "
                    f"Revisa IP, puerto 8006 abierto, firewall/VPN. Detalle: {msg[:300]}"
                )
            if "SSL" in msg or "CERTIFICATE" in msg.upper() or "certificate" in msg:
                raise RuntimeError(f"Error SSL contra {url}. Desmarca 'Verificar SSL' (autofirmado habitual). Detalle: {msg[:300]}")
            raise RuntimeError(f"No se pudo contactar con Proxmox ({url}): {msg[:400]}")
        if r.status_code == 400 and "new-format" in r.text:
            # Servidor viejo (PVE ≤8) que no conoce new-format: reintento clásico.
            r = self.s.post(url, data={"username": uname, "realm": rlm,
                                       "password": self.conn.password},
                            timeout=self.timeout)
        if r.status_code == 401:
            # Servidor viejo (PVE ≤8) con TFA: el otp iba en la primera llamada.
            if self.conn.clean_otp:
                r2 = self.s.post(url, data={"username": uname, "realm": rlm,
                                             "password": self.conn.password,
                                             "otp": self.conn.clean_otp},
                                 timeout=self.timeout)
                if r2.status_code == 200:
                    r = r2
            if r.status_code == 401:
                self._raise_401()
        if r.status_code != 200:
            raise RuntimeError(f"Login Proxmox falló ({r.status_code}): {r.text[:500]}")
        data = r.json().get("data", {}) or {}
        ticket = str(data.get("ticket") or "")
        if ticket.startswith("PVE:!tfa!"):
            # PVE 9 con TFA: paso 2 con el TOTP como password 'totp:CODIGO'.
            if not self.conn.clean_otp:
                raise RuntimeError(
                    "Este usuario exige segundo factor (TFA). Rellena el campo OTP con un código "
                    "fresco y reintenta. Con llave WebAuthn: usa API Token."
                )
            step2_user = str(data.get("username") or self.conn.full_username)
            r2 = self.s.post(url, data={"username": step2_user,
                                        "tfa-challenge": ticket,
                                        "password": f"totp:{self.conn.clean_otp}"},
                             timeout=self.timeout)
            if r2.status_code == 401:
                raise RuntimeError(
                    "TFA rechazado (OTP incorrecto o caducado). Genera un código nuevo JUSTO antes "
                    "de dar a Conectar (duran ~30s) y reintenta."
                )
            if r2.status_code != 200:
                raise RuntimeError(f"Segundo factor falló ({r2.status_code}): {r2.text[:400]}")
            data = r2.json().get("data", {}) or {}
            ticket = str(data.get("ticket") or "")
        if "NeedTFA" in data:
            # Servidor viejo que pide TFA en diferido: reintento clásico con otp.
            if not self.conn.clean_otp:
                raise RuntimeError("Este usuario exige segundo factor (TFA). Rellena OTP y reintenta.")
            r3 = self.s.post(url, data={"username": uname, "realm": rlm,
                                        "password": self.conn.password,
                                        "otp": self.conn.clean_otp},
                             timeout=self.timeout)
            if r3.status_code != 200:
                raise RuntimeError(f"TFA clásico rechazado ({r3.status_code}): {r3.text[:400]}")
            data = r3.json().get("data", {}) or {}
            ticket = str(data.get("ticket") or "")
        self.ticket = ticket
        self.csrf = data.get("CSRFPreventionToken")
        if not self.ticket:
            raise RuntimeError("Login sin ticket. Revisa usuario/realm/password.")
        self.s.cookies.set("PVEAuthCookie", self.ticket)

    def _raise_401(self) -> None:
        if self.conn.clean_otp:
            hint = ("Con OTP: genera el código JUSTO antes de dar a Conectar (duran ~30s, no vale reutilizar). "
                    "Si tu TFA es llave WebAuthn/Yubikey el login password+OTP no sirve — usa API Token.")
        else:
            hint = "Si este usuario tiene 2FA activado, rellena OTP o mejor usa API Token."
        raise RuntimeError(
            f"Login 401 'authentication failure' con '{self.conn.full_username}' en {self.conn.sanitized_host()}:{self.conn.port}. "
            "La red va bien (el servidor responde), fallan las credenciales. Revisa: "
            "1) password — pruébala en el navegador https://IP:8006 (ojo BloqMayús y caracteres), "
            "2) realm — root suele ser 'pam', usuarios PVE son 'pve', "
            "3) cuenta bloqueada por intentos — espera 1 min o mira syslog en el Proxmox. " + hint
        )

    def _token_header(self) -> dict:
        tid = (self.conn.token_id or "").strip()
        # admite tanto "mytoken" como "root@pam!mytoken"
        if "!" in tid:
            tid = tid.split("!", 1)[1]
        sec = (self.conn.token_secret or "").strip()
        return {"Authorization": f"PVEAPIToken={self.conn.full_username}!{tid}={sec}"}

    def _headers(self, method: str) -> dict:
        h: dict = {}
        if self.conn.use_token:
            h.update(self._token_header())
        elif method in ("POST", "PUT", "DELETE") and self.csrf:
            h["CSRFPreventionToken"] = self.csrf
        return h

    def _req(self, method: str, path: str, **kw) -> Any:
        kw.setdefault("timeout", self.timeout)
        headers = kw.pop("headers", {})
        headers.update(self._headers(method))
        r = self.s.request(method, self._url(path), headers=headers, **kw)
        if r.status_code in (401, 403):
            raise RuntimeError(f"Proxmox {r.status_code}: sin permiso o ticket caducado. {r.text[:400]}")
        if r.status_code >= 400:
            raise RuntimeError(f"Proxmox API {method} {path} -> {r.status_code}: {r.text[:800]}")
        try:
            j = r.json()
        except Exception:
            return None
        return j.get("data")

    def get(self, path: str, **kw) -> Any:
        return self._req("GET", path, **kw)

    def post(self, path: str, **kw) -> Any:
        return self._req("POST", path, **kw)

    def put(self, path: str, **kw) -> Any:
        return self._req("PUT", path, **kw)

    # ---------- alto nivel ----------
    def list_nodes(self) -> list[dict]:
        return self.get("/nodes") or []

    def next_vmid(self) -> int:
        v = self.get("/cluster/nextid")
        return int(v)

    def list_storages(self, node: str, content: str = "images") -> list[dict]:
        st = self.get(f"/nodes/{node}/storage") or []
        # Filtrar por content si el storage lo declara
        out = []
        for s in st:
            c = str(s.get("content", ""))
            if not content or content in c or "images" in c:
                out.append(s)
        return out if out else st

    def storage_status(self, node: str, storage: str) -> dict:
        """Devuelve {total, used, avail} en bytes (0 si no disponible)."""
        try:
            d = self.get(f"/nodes/{node}/storage/{storage}/status") or {}
            return {"total": int(d.get("total") or 0), "used": int(d.get("used") or 0),
                    "avail": int(d.get("avail") or 0)}
        except Exception:
            return {"total": 0, "used": 0, "avail": 0}

    def storage_path(self, storage: str) -> str:
        """Path filesystem de un storage file-based (dir/nfs/cifs). '' si no es fichero."""
        try:
            d = self.get(f"/storage/{storage}") or {}
            p = str(d.get("path") or "").strip()
            return p
        except Exception:
            return ""

    def list_storages_with_space(self, node: str) -> list[dict]:
        """Todos los storages con tipo, avail/total y path si es file-based."""
        st = self.get(f"/nodes/{node}/storage") or []
        out = []
        for s in st:
            name = str(s.get("storage", ""))
            typ = str(s.get("type", ""))
            content = str(s.get("content", ""))
            Space = self.storage_status(node, name)
            path = ""
            if typ in ("dir", "nfs", "cifs", "cephfs", "glusterfs"):
                path = self.storage_path(name)
            out.append({"storage": name, "type": typ, "content": content,
                        "avail": Space["avail"], "total": Space["total"], "path": path})
        return out

    @staticmethod
    def fmt_gb(nbytes: int) -> str:
        return f"{nbytes / 1024**3:.1f} GB" if nbytes else "¿?"

    def list_bridges(self, node: str) -> list[str]:
        try:
            nets = self.get(f"/nodes/{node}/network") or []
        except Exception:
            return ["vmbr0"]
        bridges = [n.get("iface") for n in nets if str(n.get("type", "")).lower() == "bridge"]
        return bridges or ["vmbr0"]

    def list_cpu_types(self, node: str) -> list[str]:
        try:
            data = self.get(f"/nodes/{node}/capabilities/qemu/cpu") or []
            return [c["name"] for c in data if c.get("name")]
        except Exception:
            return []

    def create_vm(
        self,
        node: str,
        vmid: int,
        name: str,
        memory_mb: int,
        sockets: int,
        cores: int,
        cpu: str = "host",
        ostype: str = "win11",
        bios: str = "ovmf",  # seabios | ovmf
        machine: str = "q35",  # q35 | i440fx
        scsihw: str = "lsi",  # Default Proxmox = LSI 53C895A
        net_bridge: str = "vmbr0",
        net_model: str = "virtio",
        use_efi: bool = True,
        use_tpm: bool = False,
        efi_storage: str = "",
        start_after: bool = False,
    ) -> None:
        params: dict[str, Any] = {
            "vmid": vmid,
            "name": name,
            "memory": int(memory_mb),
            "sockets": int(sockets),
            "cores": int(cores),
            "cpu": cpu,
            "ostype": ostype,
            "bios": bios,
            "machine": machine,
            "scsihw": scsihw,
            "net0": f"{net_model},bridge={net_bridge}",
        }
        # EFI disk obligatorio si bios=ovmf
        if bios == "ovmf" and use_efi:
            st = efi_storage or "local"
            params["efidisk0"] = f"{st}:0,efitype=4m,pre-enrolled-keys=1"
        if use_tpm:
            st = efi_storage or "local"
            params["tpmstate0"] = f"{st}:0,version=v2.0"
        # Purga ide2 (cdrom por defecto) para plantillas limpias
        self.post(f"/nodes/{node}/qemu", data=params)

    def attach_existing_qcow2(
        self, node: str, vmid: int, storage: str, qcow2_volid: str,
        controller: str = "sata0", discard: bool = True, ssd: bool = True,
    ) -> None:
        """Adjunta un volumen ya importado. qcow2_volid ej: 'local:100/vm-100-disk-0.qcow2'."""
        opts = f"{qcow2_volid}"
        extra = []
        if discard:
            extra.append("discard=on")
        if ssd:
            extra.append("ssd=1")
        if extra:
            opts += "," + ",".join(extra)
        self.put(f"/nodes/{node}/qemu/{vmid}/config", data={controller: opts})

    def set_boot(self, node: str, vmid: int, order: str = "order=sata0;net0") -> None:
        try:
            self.put(f"/nodes/{node}/qemu/{vmid}/config", data={"boot": order})
        except Exception:
            pass

    def start_vm(self, node: str, vmid: int) -> None:
        self.post(f"/nodes/{node}/qemu/{vmid}/status/start")
