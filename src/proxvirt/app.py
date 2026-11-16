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

# ======================= Diseño (solo apariencia) =======================
BG = "#07090f"
SURFACE = "#0b0f18"
CARD = "#10151f"
CARD_HI = "#151b28"
BORDER = "#1d2433"
BORDER_HI = "#2b354b"
FIELD = "#090c13"
FIELD_BORDER = "#242e42"
HOVER = "#182031"
ACCENT = "#5b8cff"
ACCENT_HOVER = "#4a79ec"
ACCENT_2 = "#38bdf8"
ACCENT_SOFT = "#141d36"
ACCENT_LINE = "#2f4a8a"
ORANGE = "#ff8a3d"
ORANGE_HOVER = "#f2762a"
OK = "#34d399"
OK_SOFT = "#0d241d"
DANGER = "#e5484d"
TXT = "#eef2fa"
TXT2 = "#a3aec2"
TXT3 = "#687489"

# Iconos nativos de Windows 11 (Segoe Fluent Icons / MDL2 en Windows 10).
ICON_CODES = {
    "search": 0xE721, "download": 0xE896, "link": 0xE71B, "diag": 0xE9D9,
    "refresh": 0xE72C, "play": 0xE768, "check": 0xE73E, "back": 0xE72B,
    "fwd": 0xE72A, "drive": 0xEDA2, "server": 0xE839, "vm": 0xF158,
    "folder": 0xE8B7, "up": 0xE70E, "down": 0xE70D, "info": 0xE946,
    "lock": 0xE72E, "key": 0xE8D7, "cpu": 0xE950, "storage": 0xE8F1,
    "globe": 0xE909, "shield": 0xEA18, "bolt": 0xE945, "save": 0xE74E,
    "pc": 0xE977, "list": 0xEA37, "power": 0xE7E8,
}

# Texto humano para cada tarea en segundo plano (estado y registro).
TASK_LABELS = {
    "do_scan": "Buscando los discos de este PC",
    "do_capture": "Exportando el disco a un fichero",
    "do_connect": "Conectando con tu Proxmox",
    "do_diag_tfa": "Comprobando el doble factor y la hora",
    "refresh_pve_lists": "Cargando nodos, almacenes y redes de Proxmox",
    "do_full_migrate": "Creando la máquina y copiando el disco",
}

# Fuentes y estilos: se resuelven en _init_theme() cuando ya existe la ventana Tk
# (así se elige Segoe UI Variable si está instalada y Segoe UI si no).
H1 = H2 = H3 = BODY = SMALL = EYEBROW = MONO = TK_BODY = None
ENTRY: dict = {}
COMBO: dict = {}
SWITCH: dict = {}
CHECK: dict = {}
RADIO: dict = {}
BTN_PRIMARY: dict = {}
BTN_CTA: dict = {}
BTN_GHOST: dict = {}
BTN_MINI: dict = {}
_ICON_FILE: str | None = None
_ICON_CACHE: dict = {}


def _init_theme(root) -> None:
    global H1, H2, H3, BODY, SMALL, EYEBROW, MONO, TK_BODY
    global ENTRY, COMBO, SWITCH, CHECK, RADIO, BTN_PRIMARY, BTN_CTA, BTN_GHOST, BTN_MINI
    global _ICON_FILE
    import tkinter.font as tkfont
    try:
        fams = set(tkfont.families(root))
    except Exception:
        fams = set()

    def pick(*names):
        for n in names:
            if n in fams:
                return n
        return names[-1]

    disp_semi = pick("Segoe UI Variable Display Semib", "Segoe UI Semibold")
    text = pick("Segoe UI Variable Text", "Segoe UI")
    text_semi = pick("Segoe UI Variable Text Semibold", "Segoe UI Semibold")
    mono = pick("Cascadia Mono", "Consolas")
    H1 = (disp_semi, 26)
    H2 = (disp_semi, 16)
    H3 = (text_semi, 13)
    BODY = (text, 12)
    SMALL = (text, 11)
    EYEBROW = (text_semi, 10)
    MONO = (mono, 10)
    TK_BODY = (text, 10)

    ENTRY = dict(font=BODY, fg_color=FIELD, border_color=FIELD_BORDER, border_width=1,
                 text_color=TXT, placeholder_text_color=TXT3, corner_radius=10, height=38)
    COMBO = dict(font=BODY, fg_color=FIELD, border_color=FIELD_BORDER, border_width=1,
                 button_color=FIELD, button_hover_color=ACCENT_SOFT, text_color=TXT,
                 dropdown_fg_color=CARD_HI, dropdown_hover_color=ACCENT_SOFT,
                 dropdown_text_color=TXT, dropdown_font=BODY, corner_radius=10, height=38)
    SWITCH = dict(font=BODY, text_color=TXT, fg_color=FIELD_BORDER, progress_color=ACCENT,
                  button_color="#ffffff", button_hover_color="#dfe6f5",
                  switch_width=40, switch_height=20)
    CHECK = dict(font=BODY, fg_color=ACCENT, hover_color=ACCENT_HOVER, border_color=BORDER_HI,
                 text_color=TXT, corner_radius=7, checkmark_color="#ffffff",
                 checkbox_width=22, checkbox_height=22)
    RADIO = dict(font=BODY, fg_color=ACCENT, hover_color=ACCENT_HOVER, border_color=BORDER_HI,
                 text_color=TXT, radiobutton_width=20, radiobutton_height=20)
    BTN_PRIMARY = dict(font=H3, fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff",
                       text_color_disabled="#8f9bb5", corner_radius=12, height=42)
    BTN_CTA = dict(font=(disp_semi, 14), fg_color=ORANGE, hover_color=ORANGE_HOVER,
                   text_color="#1b1207", text_color_disabled="#6e5a46", corner_radius=14, height=46)
    BTN_GHOST = dict(font=BODY, fg_color=CARD, hover_color=HOVER, border_width=1,
                     border_color=BORDER_HI, text_color=TXT, text_color_disabled="#5c687d",
                     corner_radius=12, height=42)
    BTN_MINI = dict(font=BODY, fg_color="transparent", hover_color=HOVER, border_width=1,
                    border_color=BORDER_HI, text_color=TXT2, corner_radius=9, height=32)
    for f in (r"C:\Windows\Fonts\SegoeIcons.ttf", r"C:\Windows\Fonts\segmdl2.ttf"):
        if Path(f).exists():
            _ICON_FILE = f
            break


def icon(name: str, size: int = 18, color: str = TXT):
    """Icono Fluent como CTkImage (None si la fuente de iconos no está)."""
    if not _ICON_FILE or name not in ICON_CODES:
        return None
    key = (name, size, color)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    try:
        from PIL import Image, ImageDraw, ImageFont
        px = size * 4
        img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
        fnt = ImageFont.truetype(_ICON_FILE, int(px * 0.92))
        ImageDraw.Draw(img).text((px / 2, px / 2), chr(ICON_CODES[name]), font=fnt,
                                 fill=color, anchor="mm")
        im = ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))
    except Exception:
        im = None
    _ICON_CACHE[key] = im
    return im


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
        self.geometry("1360x900")
        self.minsize(1220, 800)
        self.configure(fg_color=BG)
        self.log_q: queue.Queue[str] = queue.Queue()
        self.client: ProxmoxClient | None = None
        self.conn = ProxmoxConnection(host="", port=8006, username="root", realm="pam",
                                      password="", verify_ssl=False)
        self._disk_map: dict[str, int] = {}
        self._tmp_map: dict[str, tuple[str, str]] = {}
        self._storage_map: dict = {}
        _init_theme(self)
        self._build()
        try:
            if LOGO_ICO.exists():
                self.iconbitmap(str(LOGO_ICO))
        except Exception:
            pass
        self.after(150, self._drain_log)

    # ================= base =================
    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # ---- cabecera: marca + asistente por pasos + estado de conexión ----
        head = ctk.CTkFrame(self, height=80, corner_radius=0, fg_color=SURFACE)
        head.grid(row=0, column=0, sticky="ew")
        head.grid_columnconfigure(1, weight=1)
        brand = ctk.CTkFrame(head, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="w", padx=(18, 10), pady=8)
        logo_ok = False
        if LOGO_PNG.exists():
            try:
                from PIL import Image
                _img = Image.open(LOGO_PNG)
                w, h = _img.size
                dh = 108
                dw = max(108, int(dh * w / max(h, 1)))
                self._logo_ctk = ctk.CTkImage(light_image=_img, dark_image=_img, size=(dw, dh))
                ctk.CTkLabel(brand, text="", image=self._logo_ctk).pack(side="left", padx=(0, 14))
                logo_ok = True
            except Exception:
                pass
        names = ctk.CTkFrame(brand, fg_color="transparent")
        names.pack(side="left")
        if not logo_ok:  # el logo ya lleva el nombre: no repetirlo
            ctk.CTkLabel(names, text="Win2Prox", font=H2, text_color=TXT, anchor="w",
                         height=22).pack(anchor="w")
        ctk.CTkLabel(names, text=f"versión {__version__}", font=SMALL, text_color=TXT3,
                     fg_color=CARD, corner_radius=10, height=24, padx=10).pack(anchor="w")

        stepper = ctk.CTkFrame(head, fg_color="transparent")
        stepper.grid(row=0, column=1, pady=14)
        self.nav_btns = []
        self._step_titles = []
        self._step_links = []
        steps = [("PASO 1", "Disco de este PC"), ("PASO 2", "Proxmox"), ("PASO 3", "Crear máquina")]
        for i, (eyebrow, title) in enumerate(steps):
            if i:
                ln = ctk.CTkFrame(stepper, width=54, height=2, corner_radius=1, fg_color=BORDER_HI)
                ln.pack(side="left", padx=14)
                self._step_links.append(ln)
            b = ctk.CTkButton(stepper, text=str(i + 1), width=36, height=36, corner_radius=18,
                              font=H3, border_width=2, command=lambda n=i: self.show_step(n))
            b.pack(side="left")
            self.nav_btns.append(b)
            col = ctk.CTkFrame(stepper, fg_color="transparent")
            col.pack(side="left", padx=(10, 0))
            ctk.CTkLabel(col, text=eyebrow, font=EYEBROW, text_color=TXT3, anchor="w",
                         height=14).pack(anchor="w")
            t = ctk.CTkLabel(col, text=title, font=H3, text_color=TXT2, anchor="w",
                             height=18, cursor="hand2")
            t.pack(anchor="w")
            t.bind("<Button-1>", lambda e, n=i: self.show_step(n))
            self._step_titles.append(t)

        chip = ctk.CTkFrame(head, fg_color=CARD, corner_radius=20, border_width=1, border_color=BORDER)
        chip.grid(row=0, column=2, sticky="e", padx=(22, 12))
        self.lbl_side_status = ctk.CTkLabel(chip, text="● sin conectar", font=H3, text_color=TXT3)
        self.lbl_side_status.pack(side="left", padx=(16, 6), pady=8)
        self.lbl_side_node = ctk.CTkLabel(chip, text="", font=SMALL, text_color=TXT2)
        self.lbl_side_node.pack(side="left", padx=(0, 16), pady=8)

        # botón Salir: discreto en reposo, rojo al pasar el ratón
        self.btn_quit = ctk.CTkButton(head, text="Salir", image=icon("power", 16, TXT2),
                                      compound="left", width=96, height=40, corner_radius=20,
                                      font=H3, fg_color="transparent", hover_color=DANGER,
                                      border_width=1, border_color=BORDER_HI, text_color=TXT2,
                                      command=self._quit_app)
        self.btn_quit.grid(row=0, column=3, sticky="e", padx=(0, 22))
        self.btn_quit.bind("<Enter>", lambda e: self.btn_quit.configure(
            fg_color=DANGER, border_color=DANGER, text_color="#ffffff",
            image=icon("power", 16, "#ffffff")))
        self.btn_quit.bind("<Leave>", lambda e: self.btn_quit.configure(
            fg_color="transparent", border_color=BORDER_HI, text_color=TXT2,
            image=icon("power", 16, TXT2)))

        # línea de luz bajo la cabecera (degradado)
        self._glow = tk.Canvas(self, height=2, highlightthickness=0, bd=0, bg=BG)
        self._glow.grid(row=1, column=0, sticky="ew")
        self._glow.bind("<Configure>", lambda e: self._paint_glow())

        # ---- cuerpo: páginas del asistente + panel de actividad ----
        body = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        body.grid(row=2, column=0, sticky="nsew")
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)
        self.content = ctk.CTkFrame(body, corner_radius=0, fg_color="transparent")
        self.content.grid(row=0, column=0, sticky="nsew", padx=(30, 22), pady=(24, 22))
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(0, weight=1)
        self.f1 = ctk.CTkFrame(self.content, fg_color=BG, corner_radius=0)
        self.f2 = ctk.CTkFrame(self.content, fg_color=BG, corner_radius=0)
        self.f3 = ctk.CTkFrame(self.content, fg_color=BG, corner_radius=0)
        for f in (self.f1, self.f2, self.f3):
            f.grid(row=0, column=0, sticky="nsew")
        self._build_f1()
        self._build_f2()
        self._build_f3()

        act = ctk.CTkFrame(body, width=340, corner_radius=0, fg_color=SURFACE)
        act.grid(row=0, column=1, sticky="ns")
        act.pack_propagate(False)
        ctk.CTkFrame(body, width=1, corner_radius=0, fg_color=BORDER).grid(row=0, column=1, sticky="nsw")
        hdr = ctk.CTkFrame(act, fg_color="transparent")
        hdr.pack(fill="x", padx=22, pady=(24, 0))
        ctk.CTkLabel(hdr, text="●", font=SMALL, text_color=ACCENT, width=14).pack(side="left", padx=(0, 6))
        ctk.CTkLabel(hdr, text="ACTIVIDAD", font=EYEBROW, text_color=TXT3).pack(side="left")
        self.lbl_status = ctk.CTkLabel(act, text="Listo.", font=H2, text_color=TXT, anchor="w",
                                       justify="left", wraplength=290)
        self.lbl_status.pack(fill="x", padx=22, pady=(8, 12))
        self.prog = ctk.CTkProgressBar(act, height=8, corner_radius=4, fg_color=CARD_HI,
                                       progress_color=ACCENT)
        self.prog.pack(fill="x", padx=22, pady=(0, 22))
        self.prog.set(0)
        ctk.CTkLabel(act, text="REGISTRO", font=EYEBROW, text_color=TXT3,
                     anchor="w").pack(fill="x", padx=22, pady=(0, 8))
        self.txt = ctk.CTkTextbox(act, font=MONO, state="disabled", wrap="word",
                                  fg_color=FIELD, text_color=TXT2, border_width=1,
                                  border_color=BORDER, corner_radius=12,
                                  scrollbar_button_color=BORDER_HI,
                                  scrollbar_button_hover_color=TXT3)
        self.txt.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        ctk.CTkLabel(act, text="Copia en ~/.win2prox/win2prox.log", font=SMALL, text_color=TXT3,
                     anchor="w").pack(fill="x", padx=22, pady=(0, 16))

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
            if i < n:
                b.configure(text="✓", fg_color=OK_SOFT, border_color=OK, text_color=OK,
                            hover_color=OK_SOFT)
            elif i == n:
                b.configure(text=str(i + 1), fg_color=ACCENT, border_color=ACCENT,
                            text_color="#ffffff", hover_color=ACCENT_HOVER)
            else:
                b.configure(text=str(i + 1), fg_color="transparent", border_color=BORDER_HI,
                            text_color=TXT3, hover_color=HOVER)
        for i, t in enumerate(getattr(self, "_step_titles", [])):
            t.configure(text_color=TXT if i == n else (TXT2 if i < n else TXT3))
        for i, ln in enumerate(getattr(self, "_step_links", [])):
            ln.configure(fg_color=OK if i < n else BORDER_HI)
        if n == 2:
            self._refresh_src_label()

    def _quit_app(self):
        """Cierra la app; si hay una tarea en marcha, pide confirmación antes."""
        busy = False
        try:
            busy = str(self.btn_go.cget("state")) == "disabled"
        except Exception:
            pass
        if busy and not messagebox.askyesno(
                "Win2Prox",
                "Hay una tarea en curso. Si sales ahora se interrumpirá.\n\n¿Salir igualmente?",
                icon="warning"):
            return
        self.destroy()

    def _paint_glow(self):
        c = self._glow
        try:
            w = max(1, c.winfo_width())
        except Exception:
            return
        c.delete("all")
        stops = [(0.0, ACCENT), (0.5, ACCENT_2), (1.0, BG)]

        def rgb(s):
            return tuple(int(s[k:k + 2], 16) for k in (1, 3, 5))
        col = ACCENT
        for x in range(0, w, 4):
            t = x / w
            for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
                if t0 <= t <= t1:
                    k = (t - t0) / (t1 - t0)
                    a, b = rgb(c0), rgb(c1)
                    col = "#%02x%02x%02x" % tuple(int(a[j] + (b[j] - a[j]) * k) for j in range(3))
                    break
            c.create_rectangle(x, 0, x + 4, 4, outline="", fill=col)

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
        what = TASK_LABELS.get(fname, "Trabajando")
        self.log(f"▶ {what}…")
        self.set_status(f"{what}…")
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
    def _btn(self, parent, text: str, icon_name: str, style: dict, icon_color: str | None = None,
             fallback: str = "", **kw):
        ic = icon(icon_name, 16, icon_color or style.get("text_color", TXT)) if icon_name else None
        if ic is None and not text:
            text = fallback
        opts = {"compound": "left", **style, **kw}
        return ctk.CTkButton(parent, text=text, image=ic, **opts)

    def _hero(self, parent, step: int, icon_name: str, title: str, subtitle: str, howto: list):
        top = ctk.CTkFrame(parent, fg_color="transparent")
        top.pack(fill="x")
        ctk.CTkLabel(top, text="", image=icon(icon_name, 30, ACCENT), width=60, height=60,
                     corner_radius=18, fg_color=ACCENT_SOFT).pack(side="left", padx=(0, 18))
        txt = ctk.CTkFrame(top, fg_color="transparent")
        txt.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(txt, text=f"PASO {step} DE 3", font=EYEBROW, text_color=ACCENT,
                     anchor="w", height=16).pack(anchor="w")
        ctk.CTkLabel(txt, text=title, font=H1, text_color=TXT, anchor="w", height=36).pack(anchor="w")
        if subtitle:
            ctk.CTkLabel(txt, text=subtitle, font=BODY, text_color=TXT2, anchor="w",
                         height=18).pack(anchor="w")
        if howto:
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill="x", pady=(18, 0))
            last = len(howto) - 1
            for i, t in enumerate(howto):
                row.grid_columnconfigure(i, weight=1, uniform="howto")
                c = ctk.CTkFrame(row, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
                c.grid(row=0, column=i, sticky="nsew",
                       padx=(0 if i == 0 else 6, 0 if i == last else 6))
                ctk.CTkLabel(c, text=str(i + 1), font=EYEBROW, width=24, height=24, corner_radius=12,
                             fg_color=ACCENT_SOFT, text_color=ACCENT).pack(side="left", anchor="n",
                                                                           padx=(12, 10), pady=12)
                ctk.CTkLabel(c, text=t, font=SMALL, text_color=TXT2, anchor="w", justify="left",
                             wraplength=220).pack(side="left", fill="x", expand=True,
                                                  padx=(0, 12), pady=12)

    def _card(self, parent, title: str, icon_name: str = "", subtitle: str = ""):
        """Tarjeta con cabecera (icono + título). El contenido va en card.body."""
        card = ctk.CTkFrame(parent, fg_color=CARD, corner_radius=16, border_width=1, border_color=BORDER)
        hd = ctk.CTkFrame(card, fg_color="transparent")
        hd.pack(fill="x", padx=18, pady=(16, 4))
        if icon_name:
            ctk.CTkLabel(hd, text="", image=icon(icon_name, 18, ACCENT), width=32, height=32,
                         corner_radius=10, fg_color=ACCENT_SOFT).pack(side="left", padx=(0, 12))
        tt = ctk.CTkFrame(hd, fg_color="transparent")
        tt.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(tt, text=title, font=H3, text_color=TXT, anchor="w", height=20).pack(anchor="w")
        if subtitle:
            ctk.CTkLabel(tt, text=subtitle, font=SMALL, text_color=TXT3, anchor="w",
                         justify="left", height=16).pack(anchor="w")
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=12, pady=(6, 14))
        card.body = body
        return card

    def _ff(self, parent, label: str, row: int, col: int, make, colspan: int = 1):
        """Campo con la etiqueta encima (estilo formulario moderno)."""
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.grid(row=row, column=col, columnspan=colspan, sticky="ew", padx=6, pady=4)
        ctk.CTkLabel(box, text=label, font=SMALL, text_color=TXT2, anchor="w",
                     height=18).pack(fill="x", padx=2, pady=(0, 4))
        w = make(box)
        w.pack(fill="x")
        return w

    def _mkcombo(self, parent, values, **kw):
        c = ctk.CTkComboBox(parent, values=list(values), **{**COMBO, **kw})
        _readonly(c)
        return c

    def _actionbar(self, parent):
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(side="bottom", fill="x", pady=(16, 0))
        return bar

    def _empty_state(self, parent, icon_name: str, title: str, sub: str):
        box = ctk.CTkFrame(parent, fg_color=CARD, corner_radius=16, border_width=1, border_color=BORDER)
        box.pack(fill="x", padx=2, pady=4)
        ctk.CTkLabel(box, text="", image=icon(icon_name, 36, TXT3)).pack(pady=(34, 8))
        ctk.CTkLabel(box, text=title, font=H3, text_color=TXT).pack()
        ctk.CTkLabel(box, text=sub, font=SMALL, text_color=TXT3).pack(pady=(2, 34))

    def _paint_disk_badges(self):
        order = 0
        for r in getattr(self, "_disk_rows", []):
            b, fr = r.get("badge"), r.get("frame")
            if b is None or fr is None:
                continue
            try:
                if r["var"].get():
                    order += 1
                    if order == 1:
                        b.configure(text="  ARRANQUE  ", fg_color=OK_SOFT, text_color=OK)
                    else:
                        b.configure(text=f"  DISCO {order}  ", fg_color=ACCENT_SOFT, text_color=ACCENT)
                    fr.configure(border_color=ACCENT_LINE)
                else:
                    b.configure(text="", fg_color="transparent")
                    fr.configure(border_color=BORDER)
            except Exception:
                pass

    def _paint_mode_tiles(self):
        cur = self.var_mode.get()
        for val, t in getattr(self, "_mode_tiles", {}).items():
            try:
                t.configure(border_color=ACCENT if val == cur else BORDER,
                            fg_color=ACCENT_SOFT if val == cur else FIELD)
            except Exception:
                pass

    # ================= Paso 1 =================
    def _build_f1(self):
        p = self.f1
        self._hero(p, 1, "drive", "Discos de este PC",
                   "Elige qué discos físicos se llevan a Proxmox y en qué orden.",
                   ["Pulsa «Escanear discos».",
                    "Marca los discos a llevar a Proxmox (el primero marcado es el que arranca).",
                    "Usa ▲▼ para ordenar. El botón «Exportar» solo usa el primero (modo fichero)."])
        bar = self._actionbar(p)
        ctk.CTkLabel(bar, text="  Consejo: ejecuta la app como Administrador para poder leer el disco en uso.",
                     image=icon("shield", 14, TXT3), compound="left", font=SMALL,
                     text_color=TXT3).pack(side="left")
        self._btn(bar, "Siguiente: Proxmox", "fwd", BTN_PRIMARY, compound="right", width=200,
                  command=lambda: self.show_step(1)).pack(side="right")

        tools = ctk.CTkFrame(p, fg_color="transparent")
        tools.pack(fill="x", pady=(20, 10))
        self.btn_scan = self._btn(tools, "Escanear discos", "search", BTN_PRIMARY, width=190,
                                  command=lambda: self.run_bg(self.do_scan, ""))
        self.btn_scan.pack(side="left")
        fw_chip = ctk.CTkFrame(tools, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
        fw_chip.pack(side="left", padx=12)
        ctk.CTkLabel(fw_chip, text="", image=icon("pc", 16, TXT2), width=20).pack(side="left", padx=(14, 8), pady=7)
        self.lbl_fw = ctk.CTkLabel(fw_chip, text="Firmware: ?", font=H3, text_color=TXT2)
        self.lbl_fw.pack(side="left", padx=(0, 16), pady=7)

        exp = self._card(p, "Exportar a un fichero (opcional)", "save",
                         "Este fichero solo hace falta si en el paso 3 desactivas el envío directo.")
        exp.pack(side="bottom", fill="x", pady=(12, 0))
        row = ctk.CTkFrame(exp.body, fg_color="transparent")
        row.pack(fill="x", padx=6)
        row.grid_columnconfigure(0, weight=1)
        self.ent_qcow2 = ctk.CTkEntry(row, **ENTRY)
        self.ent_qcow2.insert(0, str(Path.home() / "win2prox-disk.qcow2"))
        self.ent_qcow2.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._btn(row, "", "folder", BTN_GHOST, fallback="…", width=44, height=38,
                  command=self.pick_qcow2).grid(row=0, column=1, padx=(0, 8))
        self.btn_capture = self._btn(row, "Exportar el disco elegido a un fichero", "download",
                                     BTN_GHOST, height=38,
                                     command=lambda: self.run_bg(self.do_capture, "Fichero listo."))
        self.btn_capture.grid(row=0, column=2)

        self.disk_list = ctk.CTkScrollableFrame(p, fg_color="transparent",
                                                scrollbar_button_color=BORDER_HI,
                                                scrollbar_button_hover_color=TXT3)
        self.disk_list.pack(fill="both", expand=True)
        self._disk_rows: list[dict] = []
        self._empty_state(self.disk_list, "drive", "Aún no se han escaneado los discos",
                          "Pulsa «Escanear discos» para ver los discos de este PC.")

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
                r["frame"].pack(fill="x", padx=2, pady=4)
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
        self._paint_disk_badges()

    def _fill_disks(self, disks):
        self._disk_map = {}
        for w in list(self.disk_list.winfo_children()):
            w.destroy()
        self._disk_rows = []
        up_ic, down_ic, drive_ic = icon("up", 14, TXT2), icon("down", 14, TXT2), icon("drive", 20, ACCENT)
        for i, d in enumerate(disks):
            lbl = f"Disk {d.number} · {d.friendly} · {d.size_bytes/1024**3:.0f} GB [{d.partition_style}]"
            self._disk_map[lbl] = d.number
            self.log(f"  {lbl}")
            row = ctk.CTkFrame(self.disk_list, fg_color=CARD, corner_radius=14,
                               border_width=1, border_color=BORDER)
            row.pack(fill="x", padx=2, pady=4)
            var = tk.BooleanVar(value=(i == 0))
            ctk.CTkCheckBox(row, text="", variable=var, width=24, command=self._refresh_src_label,
                            **CHECK).pack(side="left", padx=(18, 4), pady=16)
            ctk.CTkLabel(row, text="", image=drive_ic, width=42, height=42, corner_radius=12,
                         fg_color=ACCENT_SOFT).pack(side="left", padx=(4, 14))
            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(info, text=d.friendly or f"Disk {d.number}", font=H3, text_color=TXT,
                         anchor="w", height=20).pack(anchor="w")
            ctk.CTkLabel(info, text=f"Disk {d.number}  ·  {d.size_bytes/1024**3:.0f} GB  ·  {d.partition_style}",
                         font=SMALL, text_color=TXT3, anchor="w", height=16).pack(anchor="w")
            entry = {"var": var, "num": d.number, "frame": row}
            ctk.CTkButton(row, text="" if down_ic else "▼", image=down_ic, width=34,
                          command=lambda e=entry: self._move_disk(e, +1),
                          **BTN_MINI).pack(side="right", padx=(4, 16))
            ctk.CTkButton(row, text="" if up_ic else "▲", image=up_ic, width=34,
                          command=lambda e=entry: self._move_disk(e, -1),
                          **BTN_MINI).pack(side="right", padx=4)
            badge = ctk.CTkLabel(row, text="", font=EYEBROW, height=24, corner_radius=12,
                                 fg_color="transparent", text_color=TXT3)
            badge.pack(side="right", padx=12)
            entry["badge"] = badge
            self._disk_rows.append(entry)
        if not disks:
            self._empty_state(self.disk_list, "drive", "Sin discos",
                              "Get-Disk no devolvió discos. Ejecuta como Administrador.")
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
        p = self.f2
        self._hero(p, 2, "server", "Conexión con Proxmox",
                   "Credenciales del servidor Proxmox VE de destino.",
                   ["Escribe la dirección de tu Proxmox, el usuario y su contraseña.",
                    "Si tu cuenta pide código de doble factor, escríbelo (usa el de SSH si es otro distinto).",
                    "Pulsa «Conectar» y comprueba que aparecen tus nodos."])
        bar = self._actionbar(p)
        self._btn(bar, "Atrás", "back", BTN_GHOST, width=110,
                  command=lambda: self.show_step(0)).pack(side="left")
        self._btn(bar, "Siguiente: Crear máquina", "fwd", BTN_PRIMARY, compound="right", width=240,
                  command=lambda: self.show_step(2)).pack(side="right")

        tip = ctk.CTkLabel(p, text="  ¿Tu doble factor es una llave USB? Entonces no uses código: crea un Token en Datacenter → Permissions → API Tokens y pégalo arriba.",
                           image=icon("info", 14, TXT3), compound="left", font=SMALL,
                           text_color=TXT3, anchor="w", justify="left", wraplength=840)
        tip.pack(side="bottom", fill="x", pady=(10, 0))
        con = ctk.CTkFrame(p, fg_color=CARD, corner_radius=16, border_width=1, border_color=BORDER)
        con.pack(side="bottom", fill="x", pady=(12, 0))
        self.btn_connect = self._btn(con, "Conectar", "link", BTN_PRIMARY, width=160,
                                     command=lambda: self.run_bg(self.do_connect, "Conectado a Proxmox."))
        self.btn_connect.pack(side="left", padx=(14, 10), pady=14)
        self.btn_diag = self._btn(con, "Comprobar doble factor y hora", "diag", BTN_GHOST,
                                  command=lambda: self.run_bg(self.do_diag_tfa, ""))
        self.btn_diag.pack(side="left", pady=14)
        self.lbl_nodes = ctk.CTkLabel(con, text="Nodos: —", font=H3, text_color=TXT2)
        self.lbl_nodes.pack(side="right", padx=(0, 18))
        ctk.CTkLabel(con, text="", image=icon("server", 16, TXT2), width=20).pack(side="right", padx=(0, 8))

        grid = ctk.CTkFrame(p, fg_color="transparent")
        grid.pack(fill="both", expand=True, pady=(16, 0))
        grid.grid_columnconfigure((0, 1), weight=1, uniform="f2")
        grid.grid_rowconfigure(0, weight=1)

        def E(par):
            return ctk.CTkEntry(par, **ENTRY)

        def S(par):
            return ctk.CTkEntry(par, show="•", **ENTRY)

        acc = self._card(grid, "Cuenta", "lock", "Usuario de Proxmox (cuenta pam, normalmente root).")
        acc.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        b = acc.body
        b.grid_columnconfigure((0, 1), weight=1, uniform="acc")
        self.e_host = self._ff(b, "Dirección del Proxmox", 0, 0,
                               lambda par: ctk.CTkEntry(par, placeholder_text="IP o nombre, p. ej. 192.168.1.10",
                                                        **ENTRY), colspan=2)
        self.e_user = self._ff(b, "Usuario", 1, 0, E)
        self.e_user.insert(0, "root")
        self.e_port = self._ff(b, "Puerto", 1, 1, E)
        self.e_port.insert(0, "8006")
        self.e_pass = self._ff(b, "Contraseña", 2, 0, S)
        self.e_otp = self._ff(b, "Código doble factor", 2, 1, E)
        # Tipo de cuenta: siempre "pam" (campo oculto; la lógica de conexión lo sigue leyendo).
        self.e_realm = ctk.CTkEntry(b, **ENTRY)
        self.e_realm.insert(0, "pam")

        adv = self._card(grid, "Avanzado (opcional)", "key",
                         "Token: solo si tu doble factor es una llave USB. SSH: si usa otro puerto o código.")
        adv.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        b = adv.body
        b.grid_columnconfigure((0, 1), weight=1, uniform="adv")
        self.e_tokid = self._ff(b, "Token de API · ID", 0, 0,
                                lambda par: ctk.CTkEntry(par, placeholder_text="p. ej. win2prox", **ENTRY))
        self.e_toksec = self._ff(b, "Token de API · secreto", 0, 1, S)
        self.e_sshport = self._ff(b, "Puerto SSH", 1, 0, E)
        self.e_sshport.insert(0, "22")
        self.e_sshotp = self._ff(b, "Código doble factor SSH", 2, 0,
                                 lambda par: ctk.CTkEntry(par, placeholder_text="Solo si el SSH pide un código distinto al de la web",
                                                          **ENTRY), colspan=2)
        sw = ctk.CTkFrame(b, fg_color="transparent")
        sw.grid(row=3, column=0, columnspan=2, sticky="ew", padx=6, pady=(12, 0))
        self.var_show = tk.BooleanVar(value=False)
        ctk.CTkSwitch(sw, text="Mostrar secretos", variable=self.var_show,
                      command=self._toggle_show, **SWITCH).pack(anchor="w", pady=4)
        self.var_ssl = tk.BooleanVar(value=False)
        ctk.CTkSwitch(sw, text="Comprobar certificado (déjalo sin marcar)",
                      variable=self.var_ssl, **SWITCH).pack(anchor="w", pady=4)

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
            self.lbl_side_status.configure(text="● conectado", text_color=OK)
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
        p = self.f3
        self._hero(p, 3, "vm", "Crear la máquina y copiar el disco",
                   "Configura la VM de destino y lanza la migración.",
                   ["Elige dónde se creará la máquina, su nombre y su potencia (CPU y memoria). "
                    "Los discos a copiar se marcan en el paso 1 (el primero arranca).",
                    "Elige el modo: directo rápido (recomendado) o fichero si ya exportaste en el paso 1.",
                    "Pulsa «Crear y copiar» y espera a que termine."])
        bar = self._actionbar(p)
        self._btn(bar, "Atrás", "back", BTN_GHOST, width=110,
                  command=lambda: self.show_step(1)).pack(side="left")
        self.btn_refresh_pve = self._btn(bar, "Actualizar datos", "refresh", BTN_GHOST, width=180,
                                         command=lambda: self.run_bg(self.refresh_pve_lists, ""))
        self.btn_refresh_pve.pack(side="left", padx=10)
        self.btn_go = self._btn(bar, "Crear y copiar", "play", BTN_CTA, icon_color="#1b1207", width=260,
                                command=lambda: self.run_bg(self.do_full_migrate, "¡Listo! Máquina creada. 🎉"))
        self.btn_go.pack(side="right")

        scroll = ctk.CTkScrollableFrame(p, fg_color="transparent",
                                        scrollbar_button_color=BORDER_HI,
                                        scrollbar_button_hover_color=TXT3)
        scroll.pack(fill="both", expand=True, pady=(16, 0))
        grid = ctk.CTkFrame(scroll, fg_color="transparent")
        grid.pack(fill="x", padx=(0, 8))
        grid.grid_columnconfigure((0, 1), weight=1, uniform="f3")

        def E(par):
            return ctk.CTkEntry(par, **ENTRY)

        # ---- Destino ----
        dst = self._card(grid, "Destino", "globe")
        dst.grid(row=0, column=0, sticky="nsew", padx=(0, 7), pady=(0, 14))
        b = dst.body
        b.grid_columnconfigure((0, 1), weight=1, uniform="dst")
        self.e_node_val = tk.StringVar()
        self.cb_node = self._ff(b, "Nodo", 0, 0,
                                lambda par: self._mkcombo(par, [], variable=self.e_node_val))
        self.cb_node.bind("<<ComboboxSelected>>", lambda e: self.run_bg(self.refresh_pve_lists, ""))
        self.e_vmid = self._ff(b, "Nº máquina", 0, 1, E)
        self.e_name = self._ff(b, "Nombre", 1, 0, E)
        self.e_name.insert(0, "win-migrada")
        self.cb_bridge = self._ff(b, "Red local", 1, 1, lambda par: self._mkcombo(par, []))
        self.cb_bridge.set("")

        # ---- Almacenamiento ----
        sto = self._card(grid, "Dónde se guarda", "storage")
        sto.grid(row=0, column=1, sticky="nsew", padx=(7, 0), pady=(0, 14))
        b = sto.body
        b.grid_columnconfigure(0, weight=1)
        self.cb_storage = self._ff(b, "Almacén de la máquina", 0, 0, lambda par: self._mkcombo(par, []))
        self.cb_storage.set("")
        self.cb_tmp = self._ff(b, "Almacén temporal", 1, 0, lambda par: self._mkcombo(par, []))
        self.cb_tmp.set("")

        # ---- Potencia y hardware ----
        hw = self._card(grid, "Potencia y hardware", "cpu")
        hw.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(0, 14))
        b = hw.body
        b.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform="hw")
        self.e_sockets = self._f3entry(b, "Procesadores", 0, 0, "1")
        self.e_cores = self._f3entry(b, "Núcleos por procesador", 0, 1, "2")
        self.e_ram = self._f3entry(b, "Memoria (MB)", 0, 2, "4096")
        import tkinter.ttk as _ttk
        _st = _ttk.Style()
        try:
            _st.theme_use("clam")
        except Exception:
            pass
        _st.configure("Dark.TCombobox",
                      fieldbackground=FIELD, background=FIELD,
                      foreground=TXT, arrowcolor=TXT2,
                      bordercolor=FIELD_BORDER, lightcolor=FIELD,
                      darkcolor=FIELD, padding=8, arrowsize=14)
        _st.map("Dark.TCombobox",
                fieldbackground=[("readonly", FIELD)],
                foreground=[("readonly", TXT)],
                background=[("active", ACCENT_SOFT), ("pressed", ACCENT_SOFT)],
                bordercolor=[("focus", ACCENT)],
                selectbackground=[("readonly", FIELD)],
                selectforeground=[("readonly", TXT)])
        # Lista desplegable oscura (popdown de ttk)
        self.option_add("*TCombobox*Listbox.background", CARD_HI)
        self.option_add("*TCombobox*Listbox.foreground", TXT)
        self.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.option_add("*TCombobox*Listbox.font", TK_BODY)
        self.cb_cpu = self._ff(b, "Tipo de CPU", 0, 3,
                               lambda par: _ttk.Combobox(par, values=["host"], width=18,
                                                         state="readonly", height=8,
                                                         style="Dark.TCombobox", font=TK_BODY))
        self.cb_cpu.set("host")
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
        self.cb_bios = self._ff(b, "Arranque", 1, 0, lambda par: self._mkcombo(par, ["ovmf", "seabios"]))
        self.cb_bios.set("ovmf")
        self.cb_machine = self._ff(b, "Modelo", 1, 1, lambda par: self._mkcombo(par, ["q35", "i440fx"]))
        self.cb_machine.set("q35")
        self.cb_os = self._ff(b, "Sistema", 1, 2,
                              lambda par: self._mkcombo(par, list(self.OS_MAP), command=self._on_os_change))
        self.cb_os.set("11/2022/2025")
        self.cb_net = self._ff(b, "Red", 1, 3,
                               lambda par: self._mkcombo(par, ["virtio", "e1000", "vmxnet3", "rtl8139",
                                                               "ne2k_pci", "i82551", "i82557b",
                                                               "i82559er", "pcnet"]))
        self.cb_net.set("virtio")
        sw = ctk.CTkFrame(b, fg_color="transparent")
        sw.grid(row=2, column=0, columnspan=4, sticky="ew", padx=6, pady=(12, 0))
        self.var_tpm = tk.BooleanVar(value=True)
        ctk.CTkSwitch(sw, text="Seguridad TPM (lo piden 11/2022/2025)", variable=self.var_tpm,
                      **SWITCH).pack(side="left", padx=(0, 32))
        self.var_start = tk.BooleanVar(value=False)
        ctk.CTkSwitch(sw, text="Encender al terminar", variable=self.var_start,
                      **SWITCH).pack(side="left")

        # ---- Origen del disco ----
        src = self._card(grid, "Origen del disco", "drive")
        src.grid(row=2, column=0, sticky="nsew", padx=(0, 7))
        b = src.body
        b.grid_columnconfigure(0, weight=1)
        self.lbl_srcdisks = self._ff(b, "Disco a copiar", 0, 0,
                                     lambda par: ctk.CTkLabel(par, text="(marca discos en paso 1)", font=H3,
                                                              text_color=TXT, anchor="w", justify="left",
                                                              wraplength=360, fg_color=FIELD,
                                                              corner_radius=10, height=38, padx=12))
        self.cb_scsihw = self._ff(b, "Controladora disco", 1, 0,
                                  lambda par: self._mkcombo(par, ["lsi", "lsi53c810", "virtio-scsi-pci",
                                                                  "virtio-scsi-single", "megasas", "pvscsi",
                                                                  "sata", "ide"]))
        self.cb_scsihw.set("lsi")
        fq = self._ff(b, "Fichero (solo modo clásico)", 2, 0,
                      lambda par: ctk.CTkFrame(par, fg_color="transparent"))
        fq.grid_columnconfigure(0, weight=1)
        self.e_localqcow2 = ctk.CTkEntry(fq, **ENTRY)
        self.e_localqcow2.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._btn(fq, "", "folder", BTN_GHOST, fallback="…", width=44, height=38,
                  command=self.pick_local_qcow2).grid(row=0, column=1)

        # ---- Modo de copia ----
        md = self._card(grid, "Modo de copia", "bolt")
        md.grid(row=2, column=1, sticky="nsew", padx=(7, 0))
        b = md.body
        self.var_mode = tk.StringVar(value="ssh")
        self._mode_tiles = {}
        for val, ic, title, sub in (("ssh", "bolt", "Directo SSH", "Rápido, recomendado. Sin ficheros intermedios."),
                                    ("file", "save", "Fichero local", "Exportar en paso 1 y subir.")):
            t = ctk.CTkFrame(b, fg_color=FIELD, corner_radius=14, border_width=2, border_color=BORDER)
            t.pack(fill="x", padx=6, pady=5)
            ctk.CTkRadioButton(t, text="", variable=self.var_mode, value=val, width=22,
                               **RADIO).pack(side="left", padx=(16, 2), pady=16)
            ctk.CTkLabel(t, text="", image=icon(ic, 20, ACCENT), width=38, height=38,
                         corner_radius=11, fg_color=CARD_HI).pack(side="left", padx=(2, 12))
            tx = ctk.CTkFrame(t, fg_color="transparent")
            tx.pack(side="left", fill="x", expand=True)
            l1 = ctk.CTkLabel(tx, text=title, font=H3, text_color=TXT, anchor="w", height=20)
            l1.pack(anchor="w")
            l2 = ctk.CTkLabel(tx, text=sub, font=SMALL, text_color=TXT3, anchor="w", height=16)
            l2.pack(anchor="w")
            for w in (t, tx, l1, l2):
                w.bind("<Button-1>", lambda e, v=val: self.var_mode.set(v))
            self._mode_tiles[val] = t
        self.var_mode.trace_add("write", lambda *a: self._paint_mode_tiles())
        self._paint_mode_tiles()

    def _on_os_change(self, _choice):
        # Como Proxmox: la gama 11/2022/2025 espera TPM (arranque/BitLocker).
        if self.OS_MAP.get(self.cb_os.get().strip()) == "win11":
            self.var_tpm.set(True)

    def _f3entry(self, parent, label, row, col, default, width=120):
        e = self._ff(parent, label, row, col, lambda par: ctk.CTkEntry(par, **ENTRY))
        e.insert(0, default)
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
