"""GUI moderna Win2Prox (CustomTkinter, dark). En español. Sidebar + 3 pasos + log."""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox
from pathlib import Path

import customtkinter as ctk

from . import __version__
from .disk_capture import detect_firmware, list_volumes
from .direct_qcow2 import export_disk_to_qcow2, get_disk_layout, list_disks
from .streaming import stream_disk_to_proxmox
from .qemu import ensure_qemu_img
from .proxmox_api import ProxmoxClient, ProxmoxConnection
from .ssh_uploader import upload_and_import_qcow2

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

def _asset(name: str) -> Path:
    """assets/logo.* tanto en fuente como congelado (sys._MEIPASS)."""
    import sys
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        p = Path(meipass) / "assets" / name
        if p.exists():
            return p
    return Path(__file__).resolve().parent.parent.parent / "assets" / name


LOGO_PNG = _asset("logo.png")
LOGO_ICO = _asset("logo.ico")

TITLE = ("Segoe UI", 15, "bold")
SUBTITLE = ("Segoe UI", 12, "bold")
BODY = ("Segoe UI", 12)
HINT = ("Segoe UI", 11)


def _readonly(cb):
    try:
        cb.configure(state="readonly")
    except Exception:
        pass


def _sort_cpu_types(cpu_types: list[str]) -> list[str]:
    """Agrupa CPUs por categoría para facilitar la búsqueda:
    1) host
    2) Genéricas (x86-64-v*, max, kvm64, qemu64)
    3) Intel (ordenadas)
    4) AMD (ordenadas)
    """
    groups = {"host": [], "generic": [], "intel": [], "amd": []}
    for name in cpu_types:
        n = name.lower()
        if n == "host":
            groups["host"].append(name)
        elif n.startswith("x86-64-v") or n in ("max", "kvm64", "qemu64"):
            groups["generic"].append(name)
        elif "intel" in n or n.startswith(("skylake", "broadwell", "haswell", "sandybridge",
                                            "ivybridge", "westmere", "nehalem", "penryn",
                                            "conroe", "core2duo", "coreduo", "pentium")):
            groups["intel"].append(name)
        elif "amd" in n or n.startswith(("epyc", "opteron", "athlon", "phenom")):
            groups["amd"].append(name)
        else:
            groups["generic"].append(name)
    result: list[str] = []
    for key in ("host", "generic", "intel", "amd"):
        result.extend(sorted(groups[key]))
    return result


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"Win2Prox {__version__} — P2V Windows → Proxmox (qcow2)")
        self.geometry("1120x830")
        self.minsize(1020, 740)
        self.log_q: queue.Queue[str] = queue.Queue()
        self.client: ProxmoxClient | None = None
        self.conn = ProxmoxConnection(host="", port=8006, username="root", realm="pam",
                                      password="", verify_ssl=False)
        self._disk_map: dict[str, int] = {}
        self._tmp_map: dict[str, tuple[str, str]] = {}
        self._storage_map: dict = {}
        self._build()
        try:
            if LOGO_ICO.exists():
                self.iconbitmap(str(LOGO_ICO))
        except Exception:
            pass
        self.after(150, self._drain_log)

    # ================= base =================
    def _build(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ---- sidebar ----
        side = ctk.CTkFrame(self, width=210, corner_radius=0)
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        if LOGO_PNG.exists():
            try:
                from PIL import Image
                _img = Image.open(LOGO_PNG)
                w, h = _img.size
                dw = 176
                dh = max(60, int(dw * h / max(w, 1)))
                self._logo_ctk = ctk.CTkImage(light_image=_img, dark_image=_img, size=(dw, dh))
                ctk.CTkLabel(side, text="", image=self._logo_ctk).pack(pady=(16, 4))
            except Exception:
                ctk.CTkLabel(side, text="⚡ Win2Prox", font=("Segoe UI", 22, "bold")).pack(pady=(22, 2))
        else:
            ctk.CTkLabel(side, text="⚡ ProxVirt", font=("Segoe UI", 22, "bold")).pack(pady=(22, 2))
        ctk.CTkLabel(side, text=f"v{__version__} · P2V en caliente", font=HINT,
                     text_color="gray70").pack(pady=(0, 18))
        self.nav_btns = []
        for i, txt in enumerate(["①  Disco de este PC", "②  Proxmox", "③  Crear máquina"]):
            b = ctk.CTkButton(side, text=txt, font=SUBTITLE, anchor="w", height=40,
                              fg_color="transparent", hover_color=("gray75", "gray25"),
                              command=lambda n=i: self.show_step(n))
            b.pack(fill="x", padx=12, pady=4)
            self.nav_btns.append(b)
        self.lbl_side_status = ctk.CTkLabel(side, text="● sin conectar", font=HINT, text_color="gray60")
        self.lbl_side_status.pack(side="bottom", pady=(0, 6))
        self.lbl_side_node = ctk.CTkLabel(side, text="", font=HINT, text_color="gray60")
        self.lbl_side_node.pack(side="bottom", pady=(0, 16))

        # ---- contenido ----
        self.content = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        self.content.grid(row=0, column=1, sticky="nsew", padx=14, pady=14)
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(0, weight=1)
        self.f1 = ctk.CTkFrame(self.content, corner_radius=12)
        self.f2 = ctk.CTkFrame(self.content, corner_radius=12)
        self.f3 = ctk.CTkFrame(self.content, corner_radius=12)
        for f in (self.f1, self.f2, self.f3):
            f.grid(row=0, column=0, sticky="nsew")
            f.grid_columnconfigure(0, weight=1)
        self._build_f1()
        self._build_f2()
        self._build_f3()

        # ---- barra inferior: estado + progreso + log ----
        bottom = ctk.CTkFrame(self.content, corner_radius=12, height=230)
        bottom.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        bottom.grid_columnconfigure(0, weight=1)
        topbar = ctk.CTkFrame(bottom, fg_color="transparent")
        topbar.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        topbar.grid_columnconfigure(1, weight=1)
        self.lbl_status = ctk.CTkLabel(topbar, text="Listo.", font=BODY, anchor="w")
        self.lbl_status.grid(row=0, column=0, sticky="w")
        self.prog = ctk.CTkProgressBar(topbar, height=14)
        self.prog.grid(row=0, column=1, sticky="ew", padx=(12, 0))
        self.prog.set(0)
        self.txt = ctk.CTkTextbox(bottom, height=130, font=("Consolas", 11), state="disabled")
        self.txt.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 12))
        self._prog_last_ui = 0.0
        self._logfile = Path.home() / ".win2prox" / "win2prox.log"
        try:
            self._logfile.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self.show_step(0)
        self._log_build_once()

    def show_step(self, n: int):
        for i, f in enumerate((self.f1, self.f2, self.f3)):
            if i == n:
                f.tkraise()
        for i, b in enumerate(self.nav_btns):
            b.configure(fg_color=("gray80", "gray20") if i == n else "transparent")
        if n == 2:
            self._refresh_src_label()

    # ================= log / progreso =================
    def log(self, msg: str):
        self.log_q.put(msg)
        try:
            with open(self._logfile, "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
        except Exception:
            pass

    def _log_build_once(self):
        try:
            import sys
            if getattr(sys, "frozen", False):
                exe = sys.executable
                import datetime
                mt = datetime.datetime.fromtimestamp(Path(exe).stat().st_mtime)
                self.log(f"Win2Prox build exe: {mt:%Y-%m-%d %H:%M} ({Path(exe).name})")
            else:
                self.log(f"Win2Prox fuente {__version__} (dev)")
        except Exception:
            pass

    def _drain_log(self):
        try:
            while True:
                m = self.log_q.get_nowait()
                self.txt.configure(state="normal")
                self.txt.insert("end", m + "\n")
                self.txt.see("end")
                self.txt.configure(state="disabled")
        except queue.Empty:
            pass
        self.after(150, self._drain_log)

    def set_status(self, msg: str):
        try:
            self.after(0, lambda: self.lbl_status.configure(text=msg))
        except Exception:
            pass

    def set_progress(self, done: int, total: int):
        self._indet_on = False
        try:
            try:
                self.prog.configure(mode="determinate")
            except Exception:
                pass
            pct = (done / total) if total else 0
            now = time.time()
            if now - getattr(self, "_prog_last_ui", 0) < 0.2 and pct < 1:
                return
            self._prog_last_ui = now
            self.after(0, lambda p=pct, d=done, t=total: (
                self.prog.set(max(0.0, min(1.0, p))),
                self.lbl_status.configure(text=f"{d/1024**3:.2f} / {t/1024**3:.2f} GiB ({100*p:.1f}%)"),
            ))
        except Exception:
            pass

    def _fmt_eta(self, sec: float) -> str:
        sec = max(0, int(sec))
        if sec < 90:
            return f"{sec} s"
        m = sec // 60
        if m < 90:
            return f"{m} min"
        return f"{m // 60} h {m % 60:02d} min"

    def _indet_start(self):
        """Barra indeterminada LENTA (ida y vuelta suave, sin parpadeo)."""
        try:
            self.prog.stop()
        except Exception:
            pass
        self._indet_on = True
        self._indet_pos = 0.0
        self._indet_dir = 1
        self._indet_tick()

    def _indet_tick(self):
        if not getattr(self, "_indet_on", False):
            return
        try:
            self.prog.configure(mode="determinate")
            self.prog.set(self._indet_pos)
        except Exception:
            return
        self._indet_pos += 0.025 * self._indet_dir
        if self._indet_pos >= 1.0:
            self._indet_pos, self._indet_dir = 1.0, -1
        elif self._indet_pos <= 0.0:
            self._indet_pos, self._indet_dir = 0.0, 1
        try:
            self.after(140, self._indet_tick)
        except Exception:
            pass

    def _indet_stop(self):
        self._indet_on = False
        try:
            self.prog.stop()
        except Exception:
            pass

    def make_progress(self, tag: str, with_eta: bool = True):
        state = {"last_pct": -1, "t0": time.time(), "last_t": time.time()}

        def _cb(done: int, total: int):
            self.set_progress(done, total)
            pct = int(100 * done / total) if total else 0
            now = time.time()
            if pct >= state["last_pct"] + 5 or pct >= 100 or now - state["last_t"] > 30:
                el = max(now - state["t0"], 0.1)
                if with_eta:
                    mb_s = (done / 1024**2) / el
                    eta = el / max(done, 1) * max(total - done, 0)
                    self.log(f"{tag}: {done/1024**3:.2f}/{total/1024**3:.2f} GiB ({pct}%) "
                             f"a {mb_s:.0f} MiB/s · ETA {self._fmt_eta(eta)}")
                else:
                    self.log(f"{tag}: {done/1024**3:.2f}/{total/1024**3:.2f} GiB ({pct}%)")
                state["last_pct"] = pct
                state["last_t"] = now
        return _cb

    def run_bg(self, fn, ok_msg="Hecho."):
        fname = getattr(fn, "__name__", "tarea")
        self.log(f">> Iniciando {fname} ...")
        self.set_status(f"Trabajando: {fname} ...")
        try:
            self.after(0, self._indet_start)
        except Exception:
            pass

        def wrap():
            try:
                fn()
                if ok_msg:
                    self.log(ok_msg)
                self.set_status("Listo.")
                self.after(0, lambda: (self._indet_stop(), self.prog.configure(mode="determinate"), self.prog.set(1.0)))
            except Exception as e:  # noqa: BLE001
                self.log(f"ERROR: {e}")
                self.set_status("Error — mira el registro.")
                self.after(0, lambda: (self._indet_stop(), self.prog.configure(mode="determinate"), self.prog.set(0.0)))
                try:
                    self.after(0, lambda: messagebox.showerror("Win2Prox", str(e)))
                except Exception:
                    pass
            finally:
                self.after(0, self._enable_all)
        self._disable_all()
        threading.Thread(target=wrap, daemon=True).start()

    def _all_btns(self):
        return (self.btn_scan, self.btn_capture, self.btn_connect, self.btn_diag,
                self.btn_refresh_pve, self.btn_go)

    def _disable_all(self):
        for w in self._all_btns():
            try:
                w.configure(state="disabled")
            except Exception:
                pass

    def _enable_all(self):
        for w in self._all_btns():
            try:
                w.configure(state="normal")
            except Exception:
                pass

    # ================= helpers UI =================
    def _card_title(self, parent, title: str, desc: str):
        ctk.CTkLabel(parent, text=title, font=TITLE, anchor="w").pack(anchor="w", padx=18, pady=(16, 2))
        ctk.CTkLabel(parent, text=desc, font=HINT, text_color="gray65",
                     anchor="w", wraplength=760, justify="left").pack(anchor="w", padx=18, pady=(0, 10))

    def _field(self, parent, label: str, row: int, width: int = 260, show: str = ""):
        ctk.CTkLabel(parent, text=label, font=BODY).grid(row=row, column=0, sticky="w", padx=(18, 8), pady=5)
        e = ctk.CTkEntry(parent, width=width, show=show, font=BODY)
        e.grid(row=row, column=1, sticky="w", padx=8, pady=5)
        return e

    def _combo(self, parent, label: str, row: int, values, width: int = 260, col0: int = 0, col1: int = 1):
        ctk.CTkLabel(parent, text=label, font=BODY).grid(row=row, column=col0, sticky="w", padx=(18, 8), pady=5)
        c = ctk.CTkComboBox(parent, values=list(values), width=width, font=BODY)
        _readonly(c)
        c.grid(row=row, column=col1, sticky="w", padx=8, pady=5)
        return c

    # ================= Paso 1 =================
    def _build_f1(self):
        self._card_title(self.f1, "①  Discos de este PC",
                         "Qué hacer aquí:\n"
                         "1.º Pulsa «Escanear discos».\n"
                         "2.º Marca los discos a llevar a Proxmox (el primero marcado es el que arranca).\n"
                         "3.º Usa ▲▼ para ordenar. El botón «Exportar» solo usa el primero (modo fichero).\n"
                         "(Este fichero solo hace falta si en el paso 3 desactivas el envío directo.)")
        bar = ctk.CTkFrame(self.f1, fg_color="transparent")
        bar.pack(fill="x", padx=6, pady=4)
        self.btn_scan = ctk.CTkButton(bar, text="🔍  Escanear discos", width=180, height=36,
                                      command=lambda: self.run_bg(self.do_scan, ""))
        self.btn_scan.pack(side="left", padx=12)
        self.lbl_fw = ctk.CTkLabel(bar, text="Firmware: ?", font=SUBTITLE)
        self.lbl_fw.pack(side="left", padx=16)

        grid = ctk.CTkFrame(self.f1, fg_color="transparent")
        grid.pack(fill="x", padx=6, pady=6)
        grid.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(grid, text="Discos a llevar", font=BODY).grid(row=0, column=0, sticky="nw", padx=(18, 8), pady=6)
        self.disk_list = ctk.CTkScrollableFrame(grid, height=120, fg_color="transparent")
        self.disk_list.grid(row=0, column=1, sticky="ew", padx=8, pady=6)
        self._disk_rows: list[dict] = []
        ctk.CTkLabel(self.disk_list, text="(pulsa Escanear discos)", font=BODY,
                     text_color="gray60").pack(anchor="w", padx=4, pady=4)
        ctk.CTkLabel(grid, text="Guardar como", font=BODY).grid(row=1, column=0, sticky="w", padx=(18, 8), pady=6)
        rowf = ctk.CTkFrame(grid, fg_color="transparent")
        rowf.grid(row=1, column=1, sticky="ew", padx=8, pady=6)
        rowf.grid_columnconfigure(0, weight=1)
        self.ent_qcow2 = ctk.CTkEntry(rowf, font=BODY)
        self.ent_qcow2.insert(0, str(Path.home() / "win2prox-disk.qcow2"))
        self.ent_qcow2.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkButton(rowf, text="…", width=44, command=self.pick_qcow2).grid(row=0, column=1)

        self.btn_capture = ctk.CTkButton(self.f1, text="⬇  Exportar el disco elegido a un fichero", height=44,
                                         font=SUBTITLE,
                                         command=lambda: self.run_bg(self.do_capture, "Fichero listo."))
        self.btn_capture.pack(fill="x", padx=18, pady=14)
        ctk.CTkLabel(self.f1, text="Consejo: ejecuta la app como Administrador para poder leer el disco en uso.",
                     font=HINT, text_color="gray60").pack(anchor="w", padx=18, pady=(0, 16))

    def pick_qcow2(self):
        p = filedialog.asksaveasfilename(defaultextension=".qcow2", filetypes=[("qcow2", "*.qcow2")])
        if p:
            self.ent_qcow2.delete(0, "end")
            self.ent_qcow2.insert(0, p)

    def _disk_number(self) -> int:
        sel = self.selected_disks()
        return sel[0] if sel else 0

    def selected_disks(self) -> list[int]:
        """Números de disco marcados, en el orden de la lista (1º = arranque)."""
        return [r["num"] for r in getattr(self, "_disk_rows", []) if r["var"].get()]

    def _move_disk(self, entry: dict, delta: int):
        rows = self._disk_rows
        try:
            idx = rows.index(entry)
        except ValueError:
            return
        j = idx + delta
        if 0 <= j < len(rows):
            rows[idx], rows[j] = rows[j], rows[idx]
            for r in rows:
                r["frame"].pack_forget()
            for r in rows:
                r["frame"].pack(fill="x", padx=2, pady=1)
            self._refresh_src_label()

    def do_scan(self):
        disks = list_disks()
        try:
            vols = list_volumes()
        except Exception as e:
            self.log(f"Aviso volúmenes: {e}")
            vols = []
        self.after(0, lambda d=disks: self._fill_disks(d))
        try:
            fw = detect_firmware()
            self.after(0, lambda: self.lbl_fw.configure(text=f"Firmware: {fw}"))
            self._firmware = fw
        except Exception as e:
            self.log(f"Firmware no detectado: {e}")
        if not disks:
            self.log("No se encontraron discos.")
            raise RuntimeError("Get-Disk no devolvió discos. Ejecuta como Administrador.")
        self.log(f"{len(disks)} disco(s) detectados. Volúmenes: {len(vols)}.")

    def _refresh_src_label(self):
        try:
            sel = self.selected_disks()
            inv = {v: k for k, v in (self._disk_map or {}).items()}
            txt = " + ".join(inv.get(n, f"Disk {n}") for n in sel) or "(marca discos en paso 1)"
            self.lbl_srcdisks.configure(text=txt)
        except Exception:
            pass

    def _fill_disks(self, disks):
        self._disk_map = {}
        for w in list(self.disk_list.winfo_children()):
            w.destroy()
        self._disk_rows = []
        for i, d in enumerate(disks):
            lbl = f"Disk {d.number} · {d.friendly} · {d.size_bytes/1024**3:.0f} GB [{d.partition_style}]"
            self._disk_map[lbl] = d.number
            self.log(f"  {lbl}")
            row = ctk.CTkFrame(self.disk_list, fg_color="transparent")
            row.pack(fill="x", padx=2, pady=1)
            var = tk.BooleanVar(value=(i == 0))
            ctk.CTkCheckBox(row, text=lbl, variable=var, font=BODY,
                            command=self._refresh_src_label).pack(side="left", fill="x", expand=True)
            entry = {"var": var, "num": d.number, "frame": row}
            ctk.CTkButton(row, text="▲", width=34, fg_color="gray30",
                          command=lambda e=entry: self._move_disk(e, -1)).pack(side="left", padx=2)
            ctk.CTkButton(row, text="▼", width=34, fg_color="gray30",
                          command=lambda e=entry: self._move_disk(e, +1)).pack(side="left", padx=2)
            self._disk_rows.append(entry)
        if not disks:
            ctk.CTkLabel(self.disk_list, text="(sin discos)", font=BODY,
                         text_color="gray60").pack(anchor="w", padx=4, pady=4)
        self._refresh_src_label()

    def do_capture(self):
        disk_n = self._disk_number()
        qcow2 = Path(self.ent_qcow2.get().strip())
        if qcow2.suffix.lower() != ".qcow2":
            qcow2 = qcow2.with_suffix(".qcow2")
            self.after(0, lambda: (self.ent_qcow2.delete(0, "end"), self.ent_qcow2.insert(0, str(qcow2))))
        self.log(f"Exportando disco {disk_n} DIRECTO a {qcow2} ...")
        qi = ensure_qemu_img(log=self.log)
        export_disk_to_qcow2(disk_n, qi, qcow2, log=self.log, keep_raw=False,
                             progress=self.make_progress("qcow2 local"))
        self.log(f"QCOW2 final: {qcow2} ({qcow2.stat().st_size/1024**3:.2f} GiB)")

    # ================= Paso 2 =================
    def _build_f2(self):
        self._card_title(self.f2, "②  Conexión con Proxmox",
                         "Qué hacer aquí:\n"
                         "1.º Escribe la dirección de tu Proxmox, el usuario y su contraseña.\n"
                         "2.º Si tu cuenta pide código de doble factor, escríbelo (usa el de SSH si es otro distinto).\n"
                         "3.º Pulsa «Conectar» y comprueba que aparecen tus nodos.")
        scroll = ctk.CTkScrollableFrame(self.f2, fg_color="transparent", height=340)
        scroll.pack(fill="both", expand=True, padx=6, pady=4)
        scroll.grid_columnconfigure(1, weight=1)
        g = ctk.CTkFrame(scroll, fg_color="transparent")
        g.pack(fill="x")
        g.grid_columnconfigure(1, weight=1)
        self.e_host = self._field(g, "Dirección del Proxmox", 0)
        self.e_port = self._field(g, "Puerto", 1, width=120)
        self.e_port.insert(0, "8006")
        self.e_user = self._field(g, "Usuario", 2)
        self.e_user.insert(0, "root")
        self.e_realm = self._field(g, "Tipo de cuenta", 3, width=120)
        self.e_realm.insert(0, "pam")
        self.e_pass = self._field(g, "Contraseña", 4, show="•")
        self.e_otp = self._field(g, "Código doble factor", 5, width=160)
        self.e_tokid = self._field(g, "Token (nombre, opcional)", 6)
        self.e_toksec = self._field(g, "Token (clave, opcional)", 7, show="•")
        self.e_sshport = self._field(g, "Puerto SSH", 8, width=120)
        self.e_sshport.insert(0, "22")
        self.e_sshotp = self._field(g, "Código SSH (si su SSH pide otro distinto al web)", 9, width=160)

        opts = ctk.CTkFrame(scroll, fg_color="transparent")
        opts.pack(fill="x", padx=18, pady=4)
        self.var_show = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(opts, text="Mostrar secretos", variable=self.var_show,
                        command=self._toggle_show).pack(side="left", padx=(0, 18))
        self.var_ssl = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(opts, text="Comprobar certificado (déjalo sin marcar)", variable=self.var_ssl).pack(side="left")

        btns = ctk.CTkFrame(self.f2, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=12)
        self.btn_connect = ctk.CTkButton(btns, text="🔌  Conectar", height=40, font=SUBTITLE,
                                         command=lambda: self.run_bg(self.do_connect, "Conectado a Proxmox."))
        self.btn_connect.pack(side="left", padx=(0, 10))
        self.btn_diag = ctk.CTkButton(btns, text="🩺  Comprobar doble factor y hora", height=40, fg_color="gray30",
                                      command=lambda: self.run_bg(self.do_diag_tfa, ""))
        self.btn_diag.pack(side="left")
        self.lbl_nodes = ctk.CTkLabel(btns, text="Nodos: —", font=BODY)
        self.lbl_nodes.pack(side="left", padx=16)
        ctk.CTkLabel(self.f2, text="¿Tu doble factor es una llave USB? Entonces no uses código: crea un Token en Datacenter → Permissions → API Tokens y pégalo arriba.",
                     font=HINT, text_color="gray60", wraplength=760, justify="left").pack(anchor="w", padx=18, pady=(0, 14))

    def _toggle_show(self):
        s = "" if self.var_show.get() else "•"
        self.e_pass.configure(show=s)
        self.e_toksec.configure(show=s)

    def _base_conn(self) -> ProxmoxConnection:
        host = self.e_host.get().strip().replace("https://", "").replace("http://", "").split("/")[0].strip()
        return ProxmoxConnection(
            host=host, port=int(self.e_port.get().strip() or 8006),
            username=self.e_user.get().strip(), realm=self.e_realm.get().strip() or "pam",
            password=self.e_pass.get(), otp=self.e_otp.get().strip(),
            token_id=self.e_tokid.get().strip(), token_secret=self.e_toksec.get().strip(),
            ssh_otp=self.e_sshotp.get().strip(),
            verify_ssl=bool(self.var_ssl.get()),
        )

    def do_connect(self):
        self.conn = self._base_conn()
        if not self.conn.host:
            raise RuntimeError("Rellena el host de Proxmox.")
        if self.conn.use_token:
            mode = f"token '{self.conn.full_username}!{self.conn.token_id}'"
            if not self.conn.password:
                self.log("AVISO: sin Password no habrá SSH para qm importdisk.")
        else:
            if not self.conn.password:
                raise RuntimeError("Rellena password (o Token Secret).")
            mode = f"'{self.conn.full_username}' + password" + (" + OTP" if self.conn.clean_otp else "")
            pw = self.conn.password
            if pw != pw.strip():
                self.log("AVISO: tu password empieza/termina en espacio. Revisa un pegado accidental.")
            if self.conn.clean_otp and (len(self.conn.clean_otp) != 6 or not self.conn.clean_otp.isdigit()):
                self.log(f"AVISO: OTP longitud {len(self.conn.clean_otp)} (se esperan 6 dígitos).")
        self.log(f"Conectando a https://{self.conn.sanitized_host()}:{self.conn.port} con {mode} ...")
        c = ProxmoxClient(self.conn)
        c.login()
        self.client = c
        nodes = c.list_nodes()
        names = [n.get("node") for n in nodes]
        self.log(f"Login OK. Nodos: {names}")
        self.after(0, lambda: self._after_connect(names))

    def _after_connect(self, names):
        self.lbl_nodes.configure(text="Nodos: " + ", ".join(names))
        try:
            self.lbl_side_status.configure(text="● conectado", text_color="#3fb950")
            self.lbl_side_node.configure(text=", ".join(names))
        except Exception:
            pass
        self.cb_node.configure(values=names)
        if names and not self.e_node_val.get():
            self.e_node_val.set(names[0])
        self.refresh_pve_lists()

    def do_diag_tfa(self):
        from .sshutil import ssh_connect
        host = self.e_host.get().strip().replace("https://", "").replace("http://", "").split("/")[0].strip()
        user = self.e_user.get().strip() or "root"
        realm = self.e_realm.get().strip() or "pam"
        pwd = self.e_pass.get()
        sshport = int(self.e_sshport.get().strip() or 22)
        if not host or not pwd:
            raise RuntimeError("Rellena host y password (SSH usa la password de root).")
        full = user if "@" in user else f"{user}@{realm}"
        self.log(f"Diagnóstico SSH a {user}@{host}:{sshport} ...")
        try:
            c = ssh_connect(host, sshport, user, pwd, otp=(self.e_sshotp.get().strip() or self.e_otp.get().strip()), timeout=15, log=self.log)
        except Exception as e:
            raise RuntimeError(f"{e} Sin SSH no puedo diagnosticar.")
        try:
            _, so, _ = c.exec_command(
                "date +%s; date -u; echo ---TFA---; pveum user tfa list " + full +
                " 2>&1; echo ---USER---; pveum user list 2>&1 | head -20", timeout=30)
            out = so.read().decode(errors="replace")
            so.channel.recv_exit_status()
        finally:
            c.close()
        self.log(out.strip()[-2500:] or "(sin salida)")
        try:
            srv_epoch = int(out.strip().split()[0])
            drift = int(time.time()) - srv_epoch
            self.log(f"Deriva PC-Proxmox: {drift}s (±30-60s rompe el TOTP).")
        except Exception:
            pass
        lo = out.lower()
        if "totp" in lo:
            self.log("TFA TOTP detectado: el OTP debería valer con hora en hora.")
        if "webauthn" in lo or "u2f" in lo or "yubico" in lo:
            self.log("TFA por llave detectado: password+OTP NO sirve. Usa API Token.")
        if "totp" not in lo and "webauthn" not in lo and "u2f" not in lo:
            self.log("Sin TFA en ese usuario: quizá el 2FA está en otro usuario/realm/nodo.")

    # ================= Paso 3 =================
    def _build_f3(self):
        self._card_title(self.f3, "③  Crear la máquina y copiar el disco",
                         "Qué hacer aquí:\n"
                         "1.º Elige dónde se creará la máquina, su nombre y su potencia (CPU y memoria).\n"
                         "   Los discos a copiar se marcan en el paso 1 (el primero arranca).\n"
                         "2.º Elige el modo: directo rápido (recomendado) o fichero si ya exportaste en el paso 1.\n"
                         "3.º Pulsa «Crear y copiar» y espera a que termine.")
        scroll = ctk.CTkScrollableFrame(self.f3, fg_color="transparent", height=380)
        scroll.pack(fill="both", expand=True, padx=6, pady=4)
        scroll.grid_columnconfigure(1, weight=1)
        scroll.grid_columnconfigure(3, weight=1)

        ctk.CTkLabel(scroll, text="Destino", font=SUBTITLE).grid(row=0, column=0, columnspan=4, sticky="w", padx=18, pady=(8, 2))
        self.e_node_val = tk.StringVar()
        ctk.CTkLabel(scroll, text="Nodo", font=BODY).grid(row=1, column=0, sticky="w", padx=(18, 8), pady=5)
        self.cb_node = ctk.CTkComboBox(scroll, variable=self.e_node_val, values=[], width=220, font=BODY)
        _readonly(self.cb_node)
        self.cb_node.grid(row=1, column=1, sticky="w", padx=8, pady=5)
        self.cb_node.bind("<<ComboboxSelected>>", lambda e: self.run_bg(self.refresh_pve_lists, ""))
        ctk.CTkLabel(scroll, text="Nº máquina", font=BODY).grid(row=1, column=2, sticky="w", padx=(18, 8), pady=5)
        self.e_vmid = ctk.CTkEntry(scroll, width=100, font=BODY)
        self.e_vmid.grid(row=1, column=3, sticky="w", padx=8, pady=5)
        ctk.CTkLabel(scroll, text="Nombre", font=BODY).grid(row=2, column=0, sticky="w", padx=(18, 8), pady=5)
        self.e_name = ctk.CTkEntry(scroll, width=220, font=BODY)
        self.e_name.insert(0, "win-migrada")
        self.e_name.grid(row=2, column=1, sticky="w", padx=8, pady=5)
        ctk.CTkLabel(scroll, text="Red local", font=BODY).grid(row=2, column=2, sticky="w", padx=(18, 8), pady=5)
        self.cb_bridge = ctk.CTkComboBox(scroll, values=[], width=140, font=BODY)
        _readonly(self.cb_bridge)
        self.cb_bridge.grid(row=2, column=3, sticky="w", padx=8, pady=5)

        ctk.CTkLabel(scroll, text="Dónde se guarda", font=SUBTITLE).grid(row=3, column=0, columnspan=4, sticky="w", padx=18, pady=(10, 2))
        ctk.CTkLabel(scroll, text="Almacén de la máquina", font=BODY).grid(row=4, column=0, sticky="w", padx=(18, 8), pady=5)
        self.cb_storage = ctk.CTkComboBox(scroll, values=[], width=220, font=BODY)
        _readonly(self.cb_storage)
        self.cb_storage.grid(row=4, column=1, sticky="w", padx=8, pady=5)
        ctk.CTkLabel(scroll, text="Almacén temporal", font=BODY).grid(row=4, column=2, sticky="w", padx=(18, 8), pady=5)
        self.cb_tmp = ctk.CTkComboBox(scroll, values=[], width=300, font=BODY)
        _readonly(self.cb_tmp)
        self.cb_tmp.grid(row=4, column=3, sticky="w", padx=8, pady=5)

        ctk.CTkLabel(scroll, text="Potencia", font=SUBTITLE).grid(row=5, column=0, columnspan=4, sticky="w", padx=18, pady=(10, 2))
        self.e_sockets = self._f3entry(scroll, "Procesadores", 6, 0, "1")
        self.e_cores = self._f3entry(scroll, "Núcleos por procesador", 6, 2, "2")
        self.e_ram = self._f3entry(scroll, "Memoria (MB)", 7, 0, "4096")
        ctk.CTkLabel(scroll, text="Tipo de CPU", font=BODY).grid(row=7, column=2, sticky="w", padx=(18, 8), pady=5)
        import tkinter.ttk as _ttk
        _st = _ttk.Style()
        try:
            _st.theme_use("clam")
        except Exception:
            pass
        _st.configure("Dark.TCombobox",
                      fieldbackground="#2b2b2b", background="#2b2b2b",
                      foreground="white", arrowcolor="white",
                      bordercolor="#3a3a3a", lightcolor="#2b2b2b",
                      darkcolor="#2b2b2b", padding=4)
        _st.map("Dark.TCombobox",
                fieldbackground=[("readonly", "#2b2b2b")],
                foreground=[("readonly", "white")],
                selectbackground=[("readonly", "#1f6aa5")],
                selectforeground=[("readonly", "white")])
        self.cb_cpu = _ttk.Combobox(scroll, values=["host"], width=24,
                                    state="readonly", height=8,
                                    style="Dark.TCombobox")
        self.cb_cpu.set("host")
        self.cb_cpu.grid(row=7, column=3, sticky="w", padx=8, pady=5)
        # Etiquetas idénticas a Proxmox (Crear VM -> SO -> Microsoft Windows).
        self.OS_MAP = {
            "11/2022/2025": "win11",
            "10/2016/2019": "win10",
            "8.x/2012/2012R2": "win8",
            "7/2008R2": "win7",
            "Vista/2008": "wvista",
            "XP/2003": "wxp",
            "2000": "w2k",
        }
        self.cb_os = ctk.CTkComboBox(scroll, values=list(self.OS_MAP), width=170, font=BODY,
                                     command=self._on_os_change)
        _readonly(self.cb_os)
        self.cb_os.set("11/2022/2025")
        ctk.CTkLabel(scroll, text="Arranque", font=BODY).grid(row=8, column=0, sticky="w", padx=(18, 8), pady=5)
        self.cb_bios = ctk.CTkComboBox(scroll, values=["ovmf", "seabios"], width=140, font=BODY)
        _readonly(self.cb_bios)
        self.cb_bios.set("ovmf")
        self.cb_bios.grid(row=8, column=1, sticky="w", padx=8, pady=5)
        ctk.CTkLabel(scroll, text="Modelo", font=BODY).grid(row=8, column=2, sticky="w", padx=(18, 8), pady=5)
        self.cb_machine = ctk.CTkComboBox(scroll, values=["q35", "i440fx"], width=140, font=BODY)
        _readonly(self.cb_machine)
        self.cb_machine.set("q35")
        self.cb_machine.grid(row=8, column=3, sticky="w", padx=8, pady=5)
        ctk.CTkLabel(scroll, text="Sistema", font=BODY).grid(row=9, column=0, sticky="w", padx=(18, 8), pady=5)
        self.cb_os.grid(row=9, column=1, sticky="w", padx=8, pady=5)
        ctk.CTkLabel(scroll, text="Red", font=BODY).grid(row=10, column=0, sticky="w", padx=(18, 8), pady=5)
        self.cb_net = ctk.CTkComboBox(scroll,
                                       values=["virtio", "e1000", "vmxnet3", "rtl8139",
                                               "ne2k_pci", "i82551", "i82557b", "i82559er", "pcnet"],
                                       width=140, font=BODY)
        _readonly(self.cb_net)
        self.cb_net.set("virtio")
        self.cb_net.grid(row=10, column=1, sticky="w", padx=8, pady=5)
        self.var_tpm = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(scroll, text="Seguridad TPM (lo piden 11/2022/2025)", variable=self.var_tpm).grid(row=10, column=2, sticky="w", padx=18, pady=5)
        self.var_start = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(scroll, text="Encender al terminar", variable=self.var_start).grid(row=10, column=3, sticky="w", padx=8, pady=5)

        ctk.CTkLabel(scroll, text="Origen del disco", font=SUBTITLE).grid(row=11, column=0, columnspan=4, sticky="w", padx=18, pady=(10, 2))
        ctk.CTkLabel(scroll, text="Disco a copiar", font=BODY).grid(row=12, column=0, sticky="w", padx=(18, 8), pady=5)
        self.lbl_srcdisks = ctk.CTkLabel(scroll, text="(marca discos en paso 1)", font=BODY,
                                         anchor="w", wraplength=640, justify="left")
        self.lbl_srcdisks.grid(row=12, column=1, columnspan=3, sticky="ew", padx=8, pady=5)
        ctk.CTkLabel(scroll, text="Controladora disco", font=BODY).grid(row=13, column=0, sticky="w", padx=(18, 8), pady=5)
        self.cb_scsihw = ctk.CTkComboBox(scroll,
                                          values=["lsi", "lsi53c810", "virtio-scsi-pci",
                                                  "virtio-scsi-single", "megasas", "pvscsi",
                                                  "sata", "ide"],
                                          width=170, font=BODY)
        _readonly(self.cb_scsihw)
        self.cb_scsihw.set("lsi")
        self.cb_scsihw.grid(row=13, column=1, sticky="w", padx=8, pady=5)
        ctk.CTkLabel(scroll, text="Fichero (solo modo clásico)", font=BODY).grid(row=14, column=0, sticky="w", padx=(18, 8), pady=5)
        rowq = ctk.CTkFrame(scroll, fg_color="transparent")
        rowq.grid(row=14, column=1, columnspan=3, sticky="ew", padx=8, pady=5)
        rowq.grid_columnconfigure(0, weight=1)
        self.e_localqcow2 = ctk.CTkEntry(rowq, font=BODY)
        self.e_localqcow2.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkButton(rowq, text="…", width=40, command=self.pick_local_qcow2).grid(row=0, column=1)
        self.var_mode = tk.StringVar(value="ssh")
        ctk.CTkLabel(scroll, text="Modo de copia", font=SUBTITLE).grid(row=15, column=0, columnspan=4, sticky="w", padx=18, pady=(8, 2))
        ctk.CTkRadioButton(scroll, text="⚡ Directo SSH (rápido, recomendado)",
                           variable=self.var_mode, value="ssh", font=BODY).grid(row=16, column=0, columnspan=4, sticky="w", padx=18, pady=3)
        ctk.CTkRadioButton(scroll, text="💾 Fichero local (exportar en paso 1 y subir)",
                           variable=self.var_mode, value="file", font=BODY).grid(row=17, column=0, columnspan=4, sticky="w", padx=18, pady=(3, 8))

        btns = ctk.CTkFrame(self.f3, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=12)
        self.btn_refresh_pve = ctk.CTkButton(btns, text="↻  Actualizar datos", width=170, height=40, fg_color="gray30",
                                             command=lambda: self.run_bg(self.refresh_pve_lists, ""))
        self.btn_refresh_pve.pack(side="left", padx=(0, 10))
        self.btn_go = ctk.CTkButton(btns, text="🚀  Crear y copiar", height=44, font=SUBTITLE,
                                    command=lambda: self.run_bg(self.do_full_migrate, "¡Listo! Máquina creada. 🎉"))
        self.btn_go.pack(side="left", fill="x", expand=True)

    def _on_os_change(self, _choice):
        # Como Proxmox: la gama 11/2022/2025 espera TPM (arranque/BitLocker).
        if self.OS_MAP.get(self.cb_os.get().strip()) == "win11":
            self.var_tpm.set(True)

    def _f3entry(self, parent, label, row, col, default, width=120):
        ctk.CTkLabel(parent, text=label, font=BODY).grid(row=row, column=col, sticky="w", padx=(18, 8), pady=5)
        e = ctk.CTkEntry(parent, width=width, font=BODY)
        e.insert(0, default)
        e.grid(row=row, column=col + 1, sticky="w", padx=8, pady=5)
        return e

    def pick_local_qcow2(self):
        p = filedialog.askopenfilename(filetypes=[("qcow2", "*.qcow2"), ("Todos", "*.*")])
        if p:
            self.e_localqcow2.delete(0, "end")
            self.e_localqcow2.insert(0, p)

    def refresh_pve_lists(self):
        if not self.client:
            self.log("Primero conecta en el paso 2.")
            return
        node = self.e_node_val.get().strip()
        if not node:
            names = [n.get("node") for n in self.client.list_nodes()]
            self.after(0, lambda: self.cb_node.configure(values=names))
            if names:
                node = names[0]
                self.after(0, lambda: self.e_node_val.set(node))
            else:
                raise RuntimeError("Sin nodos.")
        vmid = self.client.next_vmid()
        self.after(0, lambda: (self.e_vmid.delete(0, "end"), self.e_vmid.insert(0, str(vmid))))
        try:
            spaces = self.client.list_storages_with_space(node)
        except Exception as e:
            self.log(f"Sin detalle de espacio ({e}), lista simple.")
            spaces = []
        if spaces:
            st_names = [s["storage"] for s in spaces
                        if not s.get("content") or "images" in s["content"] or "rootdir" in s["content"]]
            if not st_names:
                st_names = [s["storage"] for s in spaces]
            file_opts = [s for s in spaces if s.get("path")] or \
                [s for s in spaces if s.get("type") in ("dir", "nfs", "cifs")]
        else:
            st_names = [s.get("storage") for s in self.client.list_storages(node)]
            file_opts = []
        bridges = self.client.list_bridges(node)
        for s in (spaces or []):
            self.log(f"  storage {s.get('storage')}: tipo={s.get('type')} "
                     f"libre={self.client.fmt_gb(s.get('avail', 0))} de {self.client.fmt_gb(s.get('total', 0))}"
                     + (f" path={s.get('path')}" if s.get("path") else ""))
        self.log(f"Storages en {node}: {st_names} | Bridges: {bridges}")

        def _fill():
            self.cb_storage.configure(values=st_names)
            if st_names and not self.cb_storage.get():
                self.cb_storage.set(st_names[0])
            self._storage_map = {s["storage"]: s for s in (spaces or [])}
            self._tmp_map = {}
            if file_opts:
                srt = sorted(file_opts, key=lambda s: s.get("avail", 0), reverse=True)
                labels = []
                for s in srt:
                    lbl = (f"{s['storage']} · libre {self.client.fmt_gb(s.get('avail', 0))} "
                           f"de {self.client.fmt_gb(s.get('total', 0))}")
                    labels.append(lbl)
                    self._tmp_map[lbl] = (s["storage"], s.get("path") or "/tmp")
                self.cb_tmp.configure(values=labels)
                if labels and not self.cb_tmp.get():
                    self.cb_tmp.set(labels[0])
            else:
                self.cb_tmp.configure(values=["/tmp del nodo (pequeño)"])
                self.cb_tmp.set("/tmp del nodo (pequeño)")
                self._tmp_map = {"/tmp del nodo (pequeño)": ("", "/tmp")}
            self.cb_bridge.configure(values=bridges)
            if bridges and not self.cb_bridge.get():
                self.cb_bridge.set("vmbr0" if "vmbr0" in bridges else bridges[0])
            try:
                cpu_types = self.client.list_cpu_types(node)
            except Exception:
                cpu_types = []
            if cpu_types:
                cur = self.cb_cpu.get()
                self.cb_cpu.configure(values=_sort_cpu_types(cpu_types))
                if cur in cpu_types:
                    self.cb_cpu.set(cur)
                else:
                    for pref in ("host", "x86-64-v4", "x86-64-v3-AES", "x86-64-v3", "x86-64-v2-AES"):
                        if pref in cpu_types:
                            self.cb_cpu.set(pref)
                            break
                    else:
                        self.cb_cpu.set(self.cb_cpu["values"][0] if self.cb_cpu["values"] else "host")
            fw = getattr(self, "_firmware", "UEFI")
            self.cb_bios.set("ovmf" if fw == "UEFI" else "seabios")
            if not self.e_localqcow2.get().strip():
                try:
                    paso1 = self.ent_qcow2.get().strip()
                    if paso1:
                        self.e_localqcow2.insert(0, paso1)
                except Exception:
                    pass
            self._refresh_src_label()
        self.after(0, _fill)

    def do_full_migrate(self):
        if not self.client:
            raise RuntimeError("Conecta primero en el paso 2.")
        node = self.e_node_val.get().strip()
        vmid = int(self.e_vmid.get().strip())
        name = self.e_name.get().strip() or f"vm-{vmid}"
        storage = self.cb_storage.get().strip()
        bridge = self.cb_bridge.get().strip() or "vmbr0"
        if not node or not storage:
            raise RuntimeError("Elige nodo y storage.")
        mem = int(self.e_ram.get().strip())
        socks = int(self.e_sockets.get().strip())
        cores = int(self.e_cores.get().strip())
        ostype = self.OS_MAP.get(self.cb_os.get().strip(), "win11")
        cputype = self.cb_cpu.get().strip() or "host"
        bios = self.cb_bios.get().strip() or "ovmf"
        machine = self.cb_machine.get().strip() or "q35"
        netmodel = self.cb_net.get().strip() or "virtio"
        scsihw = self.cb_scsihw.get().strip() or "lsi"
        use_tpm = bool(self.var_tpm.get())
        mode = getattr(self, "var_mode", None).get() if getattr(self, "var_mode", None) else "ssh"
        tmp_sel = ""
        try:
            tmp_sel = self.cb_tmp.get().strip()
        except Exception:
            pass
        tmp_entry = (getattr(self, "_tmp_map", {}) or {}).get(tmp_sel, ("", "/tmp"))
        tmp_storage, remote_tmp_dir = tmp_entry[0], tmp_entry[1] or "/tmp"
        if remote_tmp_dir != "/tmp":
            self.log(f"Temporal en Proxmox: '{tmp_storage}' -> {remote_tmp_dir}")
        else:
            self.log("Temporal: /tmp del nodo (pequeño; elige otro si el disco no cabe).")

        self.log(f"Creando VM {vmid} ({name}) en {node}: {socks}x{cores} [{cputype}], {mem} MB, {bios}/{machine}, {scsihw}, {netmodel}/{bridge} ...")
        self.client.create_vm(node, vmid, name, mem, socks, cores, cpu=cputype, ostype=ostype,
                               bios=bios, machine=machine, scsihw=scsihw,
                              net_bridge=bridge, net_model=netmodel,
                              use_efi=(bios == "ovmf"), use_tpm=use_tpm, efi_storage=storage)
        self.log("VM creada.")
        ssh_user = self.conn.username
        if ssh_user != "root":
            self.log("AVISO: qm importdisk requiere root por SSH.")
        ssh_port = int(self.e_sshport.get().strip() or 22)

        if mode not in ("ssh", "file"):
            mode = "ssh"
        disk_ns = self.selected_disks()
        if not disk_ns:
            raise RuntimeError("Marca al menos un disco en el paso 1.")
        if len(disk_ns) > 6:
            raise RuntimeError("Máximo 6 discos (sata0..sata5). Desmarca alguno.")
        if mode == "file" and len(disk_ns) > 1:
            raise RuntimeError("Modo fichero admite un solo disco marcado (o usa Directo SSH).")
        if mode == "file":
            from .sshstream import sshsend_migrate
            localqcow2 = Path(self.e_localqcow2.get().strip())
            if not localqcow2.exists():
                raise RuntimeError(f"No existe qcow2: {localqcow2}. Paso 1 o usa envío directo.")
            if localqcow2.suffix.lower() != ".qcow2":
                raise RuntimeError("El disco debe ser .qcow2.")
            self.log("Modo fichero: subiendo qcow2 por directo SSH...")
            volid = sshsend_migrate(
                local_file=localqcow2, ssh_host=self.conn.sanitized_host(), ssh_port=ssh_port,
                ssh_user=ssh_user, ssh_password=self.conn.password, ssh_otp=self.conn.clean_ssh_otp,
                node=node, vmid=vmid, storage=storage,
                storage_is_file=False, storage_path="",
                tmp_storage=tmp_storage, tmp_dir=remote_tmp_dir, scsi_controller="sata0",
                log=self.log, progress=self.make_progress("subida qcow2"),
                progress_conv=self.make_progress("convirtiendo", with_eta=False))
        else:
            from .sshstream import sshsend_migrate
            info = (getattr(self, "_storage_map", {}) or {}).get(storage, {})
            stype = str(info.get("type", ""))
            spath = str(info.get("path", ""))
            is_file = bool(spath) or stype in ("dir", "nfs", "cifs", "cephfs", "glusterfs")
            volid = ""
            # Uno por vez: se sube, se convierte, se borra el temporal y sigue
            # el siguiente (el temporal nunca guarda más de un disco).
            for i, disk_n in enumerate(disk_ns):
                ctrl = f"sata{i}"
                boot = " (arranque)" if i == 0 else ""
                self.log(f"--- Disco {i+1}/{len(disk_ns)}: físico {disk_n} -> {ctrl}{boot} ---")
                self.log(f"⚡ Directo SSH disco {disk_n} (rápido, sin SFTP)...")
                volid = sshsend_migrate(
                    disk_number=disk_n, ssh_host=self.conn.sanitized_host(), ssh_port=ssh_port,
                    ssh_user=ssh_user, ssh_password=self.conn.password, ssh_otp=self.conn.clean_ssh_otp,
                    node=node, vmid=vmid, storage=storage, storage_is_file=is_file, storage_path=spath,
                    tmp_storage=tmp_storage, tmp_dir=remote_tmp_dir, scsi_controller=ctrl,
                    set_boot=(i == 0),
                    log=self.log, progress=self.make_progress(f"directo {i+1}/{len(disk_ns)}"),
                    progress_conv=self.make_progress("convirtiendo", with_eta=False))
                self.log(f"Disco {i+1} listo: {volid} (temporal del nodo liberado).")
        self.log(f"Disco listo: {volid}")
        self.log("Post-migración: instala VirtIO drivers + QEMU Guest Agent, revisa arranque y reactiva Windows.")
        if bool(self.var_start.get()):
            self.client.start_vm(node, vmid)
            self.log("VM arrancada. 🚀")


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
