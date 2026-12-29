#!/usr/bin/env python3
"""KillFeed – alpha. Autopilot for WARDOGS shorts and daily recaps.

First start: a short wizard (one folder: where your recordings are). After that KillFeed lives in the
system tray, looks for new recordings every minute, clips when the game is not running, puts multikills /
vehicle kills in <output>\\Publish, the rest in \\Other, and builds a recap in \\Recaps when enough is collected.
Shows a Windows notification only when something new is ready.

Command line: --tray (start straight into the tray, used by autostart), --run (one pass, no GUI, then exit).
"""
import os, sys, threading, time, datetime, glob, zipfile, subprocess, ctypes, webbrowser, shutil
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

HERE = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
if getattr(sys, "frozen", False): sys.path.insert(0, getattr(sys, "_MEIPASS", HERE))
import kf_core as C          # noqa: E402
import killclip              # noqa: E402

APP, VERSION = C.APP, C.VERSION

# ------------------------------------------------------------------ DPI (sharp text on 125–200 % scaling)
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

# ------------------------------------------------------------------ single instance
def single_instance():
    if os.name != "nt": return True
    try:
        ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\KillFeedAlphaMutex")
        return ctypes.windll.kernel32.GetLastError() != 183
    except Exception:
        return True

# ------------------------------------------------------------------ autostart (Startup shortcut)
def startup_lnk():
    return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs", "Startup", "KillFeed.lnk")

def set_autostart(on):
    if os.name != "nt": return
    lnk = startup_lnk()
    if not on:
        try: os.remove(lnk)
        except OSError: pass
        return
    if getattr(sys, "frozen", False):
        target, args = sys.executable, "--tray"
    else:
        target, args = sys.executable, f'"{os.path.abspath(__file__)}" --tray'
    ps = (f'$s=(New-Object -ComObject WScript.Shell).CreateShortcut("{lnk}");'
          f'$s.TargetPath="{target}";$s.Arguments=\'{args}\';$s.WorkingDirectory="{os.path.dirname(target)}";$s.Save()')
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=C.CF, timeout=20, capture_output=True)
    except Exception as e:
        C.log(f"autostart shortcut failed: {e}")

def desktop_dir():
    """The real Desktop folder – also when Windows has moved it into OneDrive."""
    if os.name == "nt":
        try:
            import ctypes.wintypes, uuid
            class GUID(ctypes.Structure): _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]
            u = uuid.UUID("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"); g = GUID(); g.a, g.b, g.c = u.time_low, u.time_mid, u.time_hi_version
            for i, x in enumerate(u.bytes[8:]): g.d[i] = x
            out = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(out)) == 0 and out.value and os.path.isdir(out.value):
                return out.value
        except Exception: pass
    home = os.path.expanduser("~")
    for c in (os.path.join(home, "Desktop"), os.path.join(home, "OneDrive", "Desktop"), os.path.join(home, "OneDrive", "Skrivebord"), os.path.join(home, "Skrivebord")):
        if os.path.isdir(c): return c
    return home

# ------------------------------------------------------------------ notifications
def toast(title, msg, folder=None):
    try:
        from winotify import Notification, audio
        n = Notification(app_id=APP, title=title, msg=msg, duration="long")
        n.set_audio(audio.Default, loop=False)
        if folder and os.path.isdir(folder): n.add_actions("Open folder", "file:///" + folder.replace("\\", "/"))
        n.show(); return
    except Exception:
        pass
    try:
        if App.instance and App.instance.icon: App.instance.icon.notify(msg, title)
    except Exception:
        pass

# ------------------------------------------------------------------ icons (tray states)
def icon_path(ext):
    base = getattr(sys, "_MEIPASS", HERE) if getattr(sys, "frozen", False) else HERE
    return os.path.join(base, f"killfeed.{ext}")

def _base_icon():
    from PIL import Image, ImageDraw
    p = icon_path("png")
    if os.path.exists(p):
        try: return Image.open(p).convert("RGBA")
        except Exception: pass
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    d.ellipse((2, 2, 62, 62), fill=(18, 18, 18, 255), outline=(212, 175, 55, 255), width=4)
    d.rectangle((29, 14, 35, 50), fill=(212, 175, 55, 255)); d.rectangle((14, 29, 50, 35), fill=(212, 175, 55, 255))
    d.ellipse((26, 26, 38, 38), fill=(18, 18, 18, 255))
    return im

def tray_icons():
    """idle = gold, working = two frames that alternate, paused = grey."""
    from PIL import Image, ImageEnhance, ImageOps
    base = _base_icon()
    dim = ImageEnhance.Brightness(base).enhance(0.55)
    grey = ImageOps.grayscale(base).convert("RGBA"); grey.putalpha(base.getchannel("A"))
    return {"idle": base, "work0": base, "work1": dim, "paused": grey}

# ------------------------------------------------------------------ theme (dark + gold, same as killfeed.no)
BG, PANEL, FIELD, FG, MUTED, GOLD, GOLD_HI, RED, GREEN = "#0f0f10", "#18181b", "#232326", "#f2f2f2", "#9a9a9a", "#d4af37", "#e6c65a", "#c0392b", "#4caf50"
F, FB, FH, FBIG, FNUM, FMONO = ("Segoe UI", 10), ("Segoe UI", 10, "bold"), ("Segoe UI", 15, "bold"), ("Segoe UI", 12), ("Segoe UI", 24, "bold"), ("Consolas", 9)

def apply_theme(root):
    st = ttk.Style(root)
    try: st.theme_use("clam")
    except Exception: pass
    root.configure(bg=BG)
    st.configure(".", background=BG, foreground=FG, font=F, bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL)
    st.configure("TFrame", background=BG); st.configure("Panel.TFrame", background=PANEL)
    st.configure("TLabel", background=BG, foreground=FG); st.configure("Panel.TLabel", background=PANEL, foreground=FG)
    st.configure("Muted.TLabel", foreground=MUTED); st.configure("PanelMuted.TLabel", background=PANEL, foreground=MUTED)
    st.configure("H.TLabel", font=FH, foreground=FG); st.configure("Brand.TLabel", foreground=GOLD, font=("Segoe UI", 16, "bold"))
    st.configure("Big.TLabel", font=FBIG, background=PANEL, foreground=FG)
    st.configure("Num.TLabel", font=FNUM, background=PANEL, foreground=GOLD)
    st.configure("Group.TLabel", font=FB, foreground=GOLD)
    st.configure("TButton", background=FIELD, foreground=FG, padding=(14, 8), font=FB, borderwidth=0, focusthickness=0)
    st.map("TButton", background=[("active", "#2e2e33"), ("disabled", PANEL)], foreground=[("disabled", MUTED)])
    st.configure("Primary.TButton", background=GOLD, foreground="#111", padding=(22, 11), font=("Segoe UI", 11, "bold"))
    st.map("Primary.TButton", background=[("active", GOLD_HI), ("disabled", "#5a4d22")], foreground=[("disabled", "#333")])
    st.configure("Danger.TButton", background=BG, foreground="#d98c84", padding=(10, 5), font=F)
    st.map("Danger.TButton", background=[("active", RED)], foreground=[("active", "#fff")])
    st.configure("Link.TButton", background=BG, foreground=MUTED, padding=(8, 5), font=F)
    st.map("Link.TButton", background=[("active", PANEL)], foreground=[("active", FG)])
    st.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
    st.configure("TNotebook.Tab", background=BG, foreground=MUTED, padding=(18, 9), font=FB, borderwidth=0)
    st.map("TNotebook.Tab", background=[("selected", PANEL)], foreground=[("selected", GOLD)])
    st.configure("TCheckbutton", background=BG, foreground=FG); st.map("TCheckbutton", background=[("active", BG)])
    st.configure("TRadiobutton", background=BG, foreground=FG); st.map("TRadiobutton", background=[("active", BG)])
    st.configure("TEntry", fieldbackground=FIELD, foreground=FG, insertcolor=FG, borderwidth=0, padding=6)
    st.configure("TSpinbox", fieldbackground=FIELD, foreground=FG, arrowcolor=FG, borderwidth=0, padding=4)
    st.configure("TCombobox", fieldbackground=FIELD, foreground=FG, arrowcolor=FG, borderwidth=0, padding=4)
    st.map("TCombobox", fieldbackground=[("readonly", FIELD)])
    st.configure("TLabelframe", background=BG, foreground=MUTED, borderwidth=1, relief="solid")
    st.configure("TLabelframe.Label", background=BG, foreground=GOLD, font=FB)
    st.configure("Horizontal.TProgressbar", background=GOLD, troughcolor=FIELD, borderwidth=0, thickness=6)
    st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG, borderwidth=0, rowheight=24, font=F)
    st.configure("Treeview.Heading", background=FIELD, foreground=MUTED, font=FB, borderwidth=0, relief="flat")
    st.map("Treeview", background=[("selected", "#3a3120")], foreground=[("selected", FG)])
    st.map("Treeview.Heading", background=[("active", FIELD)])
    st.configure("Vertical.TScrollbar", background=FIELD, troughcolor=BG, arrowcolor=MUTED, borderwidth=0)
    root.option_add("*TCombobox*Listbox.background", FIELD); root.option_add("*TCombobox*Listbox.foreground", FG)

class Tip:
    """Hover tooltip."""
    def __init__(self, w, text):
        self.w, self.text, self.tw = w, text, None
        w.bind("<Enter>", self._show, add="+"); w.bind("<Leave>", self._hide, add="+")
    def _show(self, _=None):
        if self.tw or not self.text: return
        x = self.w.winfo_rootx() + 12; y = self.w.winfo_rooty() + self.w.winfo_height() + 6
        self.tw = tk.Toplevel(self.w); self.tw.wm_overrideredirect(True); self.tw.wm_geometry(f"+{x}+{y}")
        tk.Label(self.tw, text=self.text, bg="#2a2a2e", fg=FG, font=F, padx=10, pady=6, wraplength=380, justify="left").pack()
    def _hide(self, _=None):
        if self.tw: self.tw.destroy(); self.tw = None

def choose(parent, title, text, buttons, default=-1):
    """Modal dialog with custom buttons: [(label, value), ...]. Returns the chosen value (None if closed).

    `default` is the button that gets the gold Primary style and the Enter key, and it is the LAST
    one by default - which in every dialog here is Cancel. It used to be the first, so the dialog
    that empties Publish, Other, Recaps and RecapBank had "Start fresh" sitting under Enter."""
    w = tk.Toplevel(parent); w.title(title); w.configure(bg=BG); w.resizable(False, False); w.grab_set(); w.transient(parent)
    out = {"v": None}
    ttk.Label(w, text=title, style="H.TLabel").pack(anchor="w", padx=20, pady=(16, 4))
    ttk.Label(w, text=text, wraplength=460, justify="left").pack(anchor="w", padx=20)
    r = ttk.Frame(w, padding=(20, 16, 20, 16)); r.pack(fill="x")
    di = default % len(buttons)
    for i, (lbl, val) in enumerate(buttons):
        def go(v=val): out["v"] = v; w.destroy()
        b = ttk.Button(r, text=lbl, command=go, style="Primary.TButton" if i == di else "TButton")
        b.pack(side="left", padx=(0, 8))
        if i == di: b.focus_set(); w.bind("<Return>", lambda e, g=go: g())
    w.bind("<Escape>", lambda e: w.destroy())
    w.protocol("WM_DELETE_WINDOW", w.destroy)
    w.update_idletasks(); x = parent.winfo_rootx() + (parent.winfo_width() - w.winfo_width()) // 2; y = parent.winfo_rooty() + 120
    w.geometry(f"+{max(0, x)}+{max(0, y)}")
    parent.wait_window(w); return out["v"]

def hint(parent, text, **kw):
    return ttk.Label(parent, text=text, style="Muted.TLabel", wraplength=kw.pop("wraplength", 640), justify="left", **kw)

# ------------------------------------------------------------------ recording guide
def show_guide(parent):
    w = tk.Toplevel(parent); w.title(f"{APP} – recording guide"); w.geometry("760x600"); w.configure(bg=BG)
    t = tk.Text(w, wrap="word", font=F, padx=16, pady=12, bg=PANEL, fg=FG, insertbackground=FG, relief="flat"); t.pack(fill="both", expand=True, padx=12, pady=12)
    t.insert("1.0", C.RECORDING_GUIDE.strip()); t.configure(state="disabled")
    ttk.Button(w, text="Close", command=w.destroy).pack(pady=(0, 12))

# ------------------------------------------------------------------ wizard
def sync_folders():
    """Sync folders present on this PC (OneDrive, Google Drive, iCloud, Dropbox)."""
    home = os.path.expanduser("~"); out = []
    for c in ["OneDrive", "OneDrive - Personal", "Google Drive", "iCloudDrive", "Dropbox"]:
        p = os.path.join(home, c)
        if os.path.isdir(p): out.append(p)
    return out

def short_path(p, n=48):
    return p if len(p) <= n else p[:18] + "…" + p[-(n - 19):]

class Wizard(tk.Toplevel):
    """Four short pages: recordings -> what to make -> what is good enough -> where. Everything can be changed later in Settings."""
    def __init__(self, master, s):
        super().__init__(master); self.s = s; self.ok = False; self.page = 0
        self.title(f"{APP} – setup"); self.resizable(False, False); self.grab_set(); self.configure(bg=BG); self.minsize(680, 0)
        sh, m = s["shorts"], s["montage"]
        self.v_in = tk.StringVar(value=s.get("input_dir") or C.guess_input_dir())
        self.v_hasvert = tk.BooleanVar(value=bool(s.get("vertical_dir"))); self.v_vert = tk.StringVar(value=s.get("vertical_dir") or "")
        self.v_shorts = tk.BooleanVar(value=True); self.v_recap = tk.BooleanVar(value=m.get("enabled", True))
        self.v_rmin = tk.IntVar(value=m["min_minutes"]); self.v_rmax = tk.IntVar(value=m["max_minutes"])
        self.v_rauto = tk.StringVar(value="auto")
        rule = "multi_or_veh"
        if sh["min_kills"] <= 1: rule = "all"
        elif sh["min_vehicles"] > 10: rule = "multi_only"
        self.v_rule = tk.StringVar(value=rule); self.v_fallback = tk.BooleanVar(value=sh.get("fallback_single_when_empty", True))
        self.v_where = tk.StringVar(value="local"); self.v_sync = tk.StringVar(value=(sync_folders() or [""])[0])
        self.v_auto = tk.BooleanVar(value=s.get("autostart", True))
        head = ttk.Frame(self, padding=(20, 14, 20, 0)); head.pack(fill="x")
        ttk.Label(head, text="KILLFEED", style="Brand.TLabel").pack(side="left")
        ttk.Label(head, text="  first-time setup", style="Muted.TLabel").pack(side="left", pady=(6, 0))
        self.body = ttk.Frame(self, padding=20); self.body.pack(fill="both", expand=True)
        nav = ttk.Frame(self, padding=(20, 0, 20, 18)); nav.pack(fill="x")
        self.v_step = tk.StringVar(); ttk.Label(nav, textvariable=self.v_step, style="Muted.TLabel").pack(side="left")
        self.b_next = ttk.Button(nav, text="Next", command=self._next, style="Primary.TButton"); self.b_next.pack(side="right")
        self.b_back = ttk.Button(nav, text="Back", command=self._back); self.b_back.pack(side="right", padx=8)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self._render()

    def _render(self):
        for w in self.body.winfo_children(): w.destroy()
        f = self.body; pages = [self._p_input, self._p_what, self._p_rule, self._p_where]
        pages[self.page](f)
        self.v_step.set(f"Step {self.page + 1} of {len(pages)}")
        self.b_back.configure(state="normal" if self.page else "disabled")
        self.b_next.configure(text="Start KillFeed" if self.page == len(pages) - 1 else "Next")

    def _title(self, f, t, sub=None):
        ttk.Label(f, text=t, style="H.TLabel").pack(anchor="w")
        if sub: hint(f, sub).pack(anchor="w", pady=(2, 14))

    def _p_input(self, f):
        self._title(f, "Where are your recordings?", "Your main recording is the normal 16:9 one (OBS, NVIDIA Instant Replay, Medal …). Subfolders are included, so pointing at Videos\\ is fine.")
        ttk.Label(f, text="Main recordings (16:9)").pack(anchor="w")
        r = ttk.Frame(f); r.pack(fill="x", pady=(2, 0))
        ttk.Entry(r, textvariable=self.v_in, width=62).pack(side="left", fill="x", expand=True)
        ttk.Button(r, text="Browse…", command=lambda: self._pick(self.v_in)).pack(side="left", padx=(6, 0))
        ttk.Checkbutton(f, text="I also record ready-made vertical 9:16 (Aitum Vertical or similar) – those become shorts without cropping",
                        variable=self.v_hasvert, command=self._render).pack(anchor="w", pady=(14, 0))
        if self.v_hasvert.get():
            ttk.Label(f, text="Folder with 9:16 recordings").pack(anchor="w", padx=(24, 0), pady=(6, 0))
            r2 = ttk.Frame(f); r2.pack(fill="x", padx=(24, 0), pady=(2, 0))
            ttk.Entry(r2, textvariable=self.v_vert, width=58).pack(side="left", fill="x", expand=True)
            ttk.Button(r2, text="Browse…", command=lambda: self._pick(self.v_vert)).pack(side="left", padx=(6, 0))
            hint(f, "Same kill in both: the 9:16 becomes the short, the 16:9 is used for the recap and for distance/victim in the title.", wraplength=600).pack(anchor="w", padx=(24, 0), pady=(4, 0))
        ttk.Button(f, text="No recordings yet? How to set up OBS / ShadowPlay / Medal", style="Link.TButton", command=lambda: show_guide(self)).pack(anchor="w", pady=(16, 0))

    def _p_what(self, f):
        self._title(f, "What should KillFeed make?", "Everything happens by itself after each session, once the game is closed.")
        ttk.Checkbutton(f, text="Shorts – vertical 9:16, 18–40 s, with a title. Ready for YouTube Shorts / TikTok / Reels", variable=self.v_shorts).pack(anchor="w", pady=3)
        ttk.Checkbutton(f, text="Recap – 16:9 chronological summary of the day's kills from your normal recordings", variable=self.v_recap, command=self._render).pack(anchor="w", pady=3)
        st = "normal" if self.v_recap.get() else "disabled"
        r = ttk.Frame(f); r.pack(anchor="w", padx=(24, 0), pady=(4, 6))
        ttk.Label(r, text="Recap length: from").pack(side="left")
        ttk.Spinbox(r, from_=1, to=60, textvariable=self.v_rmin, width=4, state=st).pack(side="left", padx=4)
        ttk.Label(r, text="to").pack(side="left")
        ttk.Spinbox(r, from_=1, to=120, textvariable=self.v_rmax, width=4, state=st).pack(side="left", padx=4)
        ttk.Label(r, text="minutes").pack(side="left")
        ttk.Radiobutton(f, text="Build the recap automatically when enough is collected (recommended)", variable=self.v_rauto, value="auto", state=st).pack(anchor="w", padx=(24, 0))
        ttk.Radiobutton(f, text="Only when I press “Make recap now”", variable=self.v_rauto, value="manual", state=st).pack(anchor="w", padx=(24, 0))

    def _p_rule(self, f):
        self._title(f, "What is good enough to publish?", "Clips that pass go to Publish\\, the rest go to Other\\ – nothing is thrown away.")
        ttk.Radiobutton(f, text="Multikill or vehicle destroyed (recommended – a single kill is rarely worth a short)", variable=self.v_rule, value="multi_or_veh").pack(anchor="w", pady=3)
        ttk.Radiobutton(f, text="Every kill – I'll pick myself afterwards", variable=self.v_rule, value="all").pack(anchor="w", pady=3)
        ttk.Radiobutton(f, text="Multikills only (2+ kills in the same clip)", variable=self.v_rule, value="multi_only").pack(anchor="w", pady=3)
        ttk.Checkbutton(f, text="If a session gives nothing: promote its best single kill to Publish anyway", variable=self.v_fallback).pack(anchor="w", pady=(14, 0))

    def _p_where(self, f):
        self._title(f, "Where should the finished clips go?", "KillFeed creates the folders Publish, Other and Recaps by itself when there is something to put in them.")
        loc = os.path.join(self.v_in.get().strip().rstrip("\\/"), APP)
        ttk.Radiobutton(f, text="Next to the recordings", variable=self.v_where, value="local").pack(anchor="w", pady=(2, 0))
        hint(f, loc).pack(anchor="w", padx=(24, 0))
        sf = sync_folders()
        ttk.Radiobutton(f, text="In a folder that syncs to your phone (so you can publish from the YouTube app)", variable=self.v_where, value="sync").pack(anchor="w", pady=(10, 0))
        r = ttk.Frame(f); r.pack(fill="x", padx=(24, 0), pady=(2, 0))
        cb = ttk.Combobox(r, textvariable=self.v_sync, values=[os.path.join(x, APP) for x in sf], width=58); cb.pack(side="left", fill="x", expand=True)
        if sf and not self.v_sync.get().endswith(APP): self.v_sync.set(os.path.join(sf[0], APP))
        ttk.Button(r, text="Browse…", command=lambda: self._pick(self.v_sync)).pack(side="left", padx=(6, 0))
        if not sf: hint(f, "No OneDrive / Google Drive / Dropbox folder found on this PC – pick one manually or use the first option.", wraplength=600).pack(anchor="w", padx=(24, 0), pady=(4, 0))
        ttk.Checkbutton(f, text="Start KillFeed with Windows (recommended)", variable=self.v_auto).pack(anchor="w", pady=(16, 0))
        ttk.Button(f, text="Test: how many recordings will it find?", style="Link.TButton", command=self._test).pack(anchor="w", pady=(12, 0))

    def _test(self):
        dirs = [self.v_in.get().strip()] + ([self.v_vert.get().strip()] if self.v_hasvert.get() else [])
        files = C.source_files(dirs)
        if not files:
            messagebox.showinfo(APP, "No recordings (.mkv / .mp4 / .mov) found in that folder or its subfolders.\nCheck the folder, or see the recording guide.", parent=self); return
        newest = max(files, key=os.path.getmtime)
        messagebox.showinfo(APP, f"Found {len(files)} recording(s).\nNewest: {os.path.basename(newest)}\n\nKillFeed will go through them one by one after you press Start (it takes 30–90 s per file).", parent=self)

    def _pick(self, var):
        d = filedialog.askdirectory(parent=self, initialdir=var.get() if os.path.isdir(var.get()) else os.path.expanduser("~"))
        if d: var.set(d.replace("/", "\\"))

    def _back(self):
        self.page -= 1; self._render()

    def _next(self):
        if self.page == 0 and not os.path.isdir(self.v_in.get().strip()):
            messagebox.showerror(APP, "That recordings folder does not exist.", parent=self); return
        if self.page == 0 and self.v_hasvert.get() and not os.path.isdir(self.v_vert.get().strip()):
            messagebox.showerror(APP, "The 9:16 folder does not exist (or untick the box).", parent=self); return
        if self.page == 3: self._done(); return
        self.page += 1; self._render()

    def _cancel(self):
        self.ok = False; self.destroy()

    def _done(self):
        s = self.s; sh, m = s["shorts"], s["montage"]
        s["input_dir"] = self.v_in.get().strip()
        s["vertical_dir"] = self.v_vert.get().strip() if self.v_hasvert.get() else ""
        s["prefer_vertical"] = True
        s["output_dir"] = self.v_sync.get().strip() if self.v_where.get() == "sync" and self.v_sync.get().strip() else os.path.join(s["input_dir"].rstrip("\\/"), APP)
        s["make_shorts"] = self.v_shorts.get()
        m["enabled"] = self.v_recap.get(); m["auto"] = self.v_rauto.get() == "auto"
        m["min_minutes"] = max(1, self.v_rmin.get()); m["max_minutes"] = max(m["min_minutes"], self.v_rmax.get())
        # De tre valgene skriver tersklene i shorts.publish. min_kills/min_vehicles beholdes bare
        # fordi wizarden og eldre settings-filer har dem - det er publish som avgjoer.
        C.apply_rule_choice(sh, self.v_rule.get())
        sh["fallback_single_when_empty"] = self.v_fallback.get()
        s["autostart"] = self.v_auto.get(); s["setup_done"] = True
        try: os.makedirs(s["output_dir"], exist_ok=True)
        except OSError as e:
            messagebox.showerror(APP, f"Could not create {s['output_dir']}:\n{e}", parent=self); return
        C.save_settings(s); self.ok = True; self.destroy()

# ------------------------------------------------------------------ main window
class _SkipRound(Exception):
    """Spillvakten fikk ikke svar fra tasklist - hopp over denne runden."""

class App(tk.Tk):
    instance = None

    def __init__(self, start_hidden=False):
        super().__init__(); App.instance = self
        self.withdraw(); apply_theme(self)
        try: self.tk.call("tk", "scaling", self.winfo_fpixels("1i") / 72.0)
        except Exception: pass
        self.title(f"{APP} {VERSION}"); self.geometry("940x720"); self.minsize(800, 560)
        self.s = C.load_settings(); self.L = C.load_ledger()
        self.icon = None; self.icons = None; self.busy = False; self.paused = False; self.stop_flag = False; self.stop_req = False
        self._dormant = False   # spillet kjoerer: vinduet er gjemt og oppdateringsloekka sover
        self._hid_for_game = False   # DU hadde vinduet oppe, og DVALEN gjemte det - da skal det tilbake
        self.lines = []; self._tray_state = None; self._spin_i = 0; self._stats_dirty = True; self._stop_clicks = 0; self._pending_action = None
        C.add_log_hook(self._log_hook)
        C.clean_work(); C.rotate_logs()
        try: C.quarantine_scrambled(self.s, self.L, killclip)     # klipp fra feil sted (bygg foer 0.5.1)
        except Exception as e: C.log(f"ERROR moving wrong-place clips: {e}")
        if not self.s.get("setup_done"):
            w = Wizard(self, self.s); self.wait_window(w)
            if not w.ok: self.destroy(); return
            set_autostart(self.s.get("autostart", True))
            start_hidden = False
        self._build(); self._clip_signature = self._sig()
        try: self.iconphoto(True, tk.PhotoImage(file=icon_path("png")))
        except Exception: pass
        probs = C.preflight(self.s, killclip)
        for pr in probs: self.log("PROBLEM: " + pr)
        if probs: self.after(500, lambda: messagebox.showwarning(APP, "KillFeed cannot start clipping until this is fixed:\n\n• " + "\n• ".join(probs)))
        self.protocol("WM_DELETE_WINDOW", self.hide)
        self._start_tray()
        self._start_clip_server()   # before any run, so the page written at the end of one can save marks
        if not start_hidden: self.show()
        threading.Thread(target=self._watch_loop, daemon=True).start()
        threading.Thread(target=self._game_guard_loop, daemon=True).start()
        self.after(300, self._pump)

    # ================================================================ GUI
    def _build(self):
        nb = ttk.Notebook(self); nb.pack(fill="both", expand=True, padx=10, pady=(8, 10)); self.nb = nb; self._wheel = []
        self._build_dashboard(nb); self._build_settings(nb); self._build_advanced(nb); self._build_log(nb)
        self.bind_all("<MouseWheel>", self._on_wheel)

    # ---- dashboard
    def _build_dashboard(self, nb):
        d = ttk.Frame(nb, padding=(18, 14, 18, 12)); nb.add(d, text="Dashboard")
        top = ttk.Frame(d); top.pack(fill="x")
        ttk.Label(top, text="KILLFEED", style="Brand.TLabel").pack(side="left")
        ttk.Label(top, text=f"  {VERSION}", style="Muted.TLabel").pack(side="left", pady=(7, 0))
        self.v_badge = tk.StringVar(value="● watching"); self.l_badge = ttk.Label(top, textvariable=self.v_badge, foreground=GREEN, font=FB); self.l_badge.pack(side="right", pady=(6, 0))

        card = tk.Frame(d, bg=PANEL, padx=18, pady=14); card.pack(fill="x", pady=(12, 0))
        r = tk.Frame(card, bg=PANEL); r.pack(fill="x")
        self.v_spin = tk.StringVar(value=" ")
        tk.Label(r, textvariable=self.v_spin, font=("Segoe UI", 18, "bold"), fg=GOLD, bg=PANEL, width=2).pack(side="left")
        self.v_status = tk.StringVar(value="Ready.")
        ttk.Label(r, textvariable=self.v_status, style="Big.TLabel", wraplength=740).pack(side="left", fill="x", expand=True)
        self.v_sub = tk.StringVar(value="")
        ttk.Label(card, textvariable=self.v_sub, style="PanelMuted.TLabel", wraplength=780).pack(anchor="w", padx=(34, 0))
        self.prog = ttk.Progressbar(card, mode="determinate"); self.prog.pack(fill="x", pady=(10, 0), padx=(34, 0))

        nums = ttk.Frame(d); nums.pack(fill="x", pady=(12, 0))
        self.v_nums = {}
        for i, (key, lbl) in enumerate((("today", "Shorts today"), ("week", "Last 7 days"), ("recaps", "Recaps"), ("sources", "Recordings scanned"))):
            f = tk.Frame(nums, bg=PANEL, padx=16, pady=8); f.grid(row=0, column=i, sticky="we", padx=(0 if i == 0 else 8, 0))
            v = tk.StringVar(value="0"); self.v_nums[key] = v
            ttk.Label(f, textvariable=v, style="Num.TLabel").pack(anchor="w")
            ttk.Label(f, text=lbl, style="PanelMuted.TLabel").pack(anchor="w")
            nums.columnconfigure(i, weight=1)

        row = ttk.Frame(d); row.pack(fill="x", pady=(14, 0))
        self.v_primary = tk.StringVar(value="▶   Run now")
        self.b_run = ttk.Button(row, textvariable=self.v_primary, command=self.primary_action, style="Primary.TButton"); self.b_run.pack(side="left")
        Tip(self.b_run, "KillFeed already checks for new recordings every minute. This just does it right now.")
        self.v_pausebtn = tk.StringVar(value="⏸   Pause")
        self.b_pause = ttk.Button(row, textvariable=self.v_pausebtn, command=self.toggle_pause); self.b_pause.pack(side="left", padx=8)
        Tip(self.b_pause, "Stop watching the folder until you press Resume. The current file finishes first.")
        self.b_recap = ttk.Button(row, text="Make recap now", command=self.montage_now); self.b_recap.pack(side="left")
        Tip(self.b_recap, "Build a recap from what is collected so far, even if it is shorter than the minimum.")
        b = ttk.Button(row, text="Open output folder", command=self.open_out); b.pack(side="right")
        bb = ttk.Button(row, text="Browse clips", command=self.open_clip_browser); bb.pack(side="right", padx=8)
        Tip(bb, "Every clip with a still picture, sortable by kills, distance or length. Opens in your browser.")

        lf = ttk.Frame(d); lf.pack(fill="both", expand=True, pady=(14, 0))
        hdr = ttk.Frame(lf); hdr.pack(fill="x")
        ttk.Label(hdr, text="Recent clips", style="Group.TLabel").pack(side="left")
        hint(hdr, "double-click to play · right-click for more").pack(side="right")
        self.v_filter = tk.StringVar(value="All"); self.v_search = tk.StringVar()
        fb = ttk.Combobox(hdr, textvariable=self.v_filter, values=("All", "Publish", "Other"), width=8, state="readonly"); fb.pack(side="right", padx=(0, 14))
        fb.bind("<<ComboboxSelected>>", lambda e: self.refresh_stats())
        se = ttk.Entry(hdr, textvariable=self.v_search, width=24); se.pack(side="right", padx=(0, 8))
        Tip(se, "Search in clip name, title, victim names and date. Example: 'Marcus', '12.09', 'vehicle'.")
        self.v_search.trace_add("write", lambda *a: self.refresh_stats())
        ttk.Label(hdr, text="Search", style="Muted.TLabel").pack(side="right", padx=(0, 6))
        cols = ("when", "clip", "kills", "veh", "dist", "where")
        self.tree = ttk.Treeview(lf, columns=cols, show="headings", selectmode="browse")
        for c, t, w, a in (("when", "When", 110, "w"), ("clip", "Clip", 380, "w"), ("kills", "Kills", 50, "center"), ("veh", "Vehicles", 70, "center"), ("dist", "Longest", 70, "center"), ("where", "Folder", 70, "center")):
            self.tree.heading(c, text=t); self.tree.column(c, width=w, anchor=a, stretch=(c == "clip"))
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.tree.yview); self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True, pady=(4, 0)); sb.pack(side="left", fill="y", pady=(4, 0))
        self.tree.tag_configure("pub", foreground=FG); self.tree.tag_configure("other", foreground=MUTED)
        self.tree.bind("<Double-1>", lambda e: self.clip_open())
        self.tree.bind("<Button-3>", self._tree_menu)
        self.menu = tk.Menu(self, tearoff=0, bg=FIELD, fg=FG, activebackground=GOLD, activeforeground="#111", font=F)
        self.menu.add_command(label="Play", command=self.clip_open)
        self.menu.add_command(label="Show in folder", command=self.clip_reveal)
        self.menu.add_command(label="Copy title", command=self.clip_copy_title)
        self.menu.add_separator()
        self.menu.add_command(label="Why is it in this folder?", command=self.clip_why)
        self.menu.add_command(label="Re-clip the recording it came from", command=self.clip_forget_source)
        self.rows = {}

        bar = ttk.Frame(d); bar.pack(fill="x", pady=(10, 0))
        for txt, cmd in (("Recording guide", lambda: show_guide(self)), ("Discord", self.open_discord), ("Send feedback", self.feedback)):
            ttk.Button(bar, text=txt, command=cmd, style="Link.TButton").pack(side="left")
        ttk.Button(bar, text="Quit KillFeed", command=self.quit_app, style="Danger.TButton").pack(side="right")
        ttk.Button(bar, text="Hide to tray", command=self.hide, style="Link.TButton").pack(side="right", padx=6)

    def _scroll_tab(self, nb, title):
        """A tab whose content scrolls vertically when the window is too small (mouse wheel works while the tab is selected)."""
        outer = ttk.Frame(nb); nb.add(outer, text=title)
        cv = tk.Canvas(outer, bg=BG, highlightthickness=0); sb = ttk.Scrollbar(outer, orient="vertical", command=cv.yview)
        inner = ttk.Frame(cv, padding=(18, 12, 18, 12)); inner.bind("<Configure>", lambda e: cv.configure(scrollregion=cv.bbox("all")))
        win = cv.create_window((0, 0), window=inner, anchor="nw"); cv.bind("<Configure>", lambda e: cv.itemconfigure(win, width=e.width))
        cv.configure(yscrollcommand=sb.set); cv.pack(side="left", fill="both", expand=True); sb.pack(side="right", fill="y")
        self._wheel.append((outer, cv))
        return inner

    def _on_wheel(self, e):
        cur = self.nb.select()
        for outer, cv in self._wheel:
            if cur == str(outer): cv.yview_scroll(-int(e.delta / 120), "units")

    # ---- settings
    def _build_settings(self, nb):
        se = self._scroll_tab(nb, "Settings")
        s = self.s
        self.v_in = tk.StringVar(value=s["input_dir"]); self.v_out = tk.StringVar(value=s["output_dir"])
        self.v_extra = tk.StringVar(value="; ".join(s.get("extra_input_dirs") or []))
        self.v_vertdir = tk.StringVar(value=s.get("vertical_dir") or ""); self.v_prefv = tk.BooleanVar(value=s.get("prefer_vertical", True))
        self.v_auto = tk.BooleanVar(value=s.get("autostart", True)); self.v_pause = tk.BooleanVar(value=s.get("pause_while_game_running", True))
        self.v_obsrec = tk.BooleanVar(value=s.get("obs_autorecord", False))
        self.v_notify = tk.BooleanVar(value=s.get("notify", True)); self.v_shorts = tk.BooleanVar(value=s.get("make_shorts", True))
        rule = C.rule_choice(s["shorts"])          # det som faktisk gjelder, ikke et felt ingen leser
        self.v_rule = tk.StringVar(value=rule); self.v_fallback = tk.BooleanVar(value=s["shorts"].get("fallback_single_when_empty", True))
        self.v_style = tk.StringVar(value=s.get("style", "center"))
        self.v_menabled = tk.BooleanVar(value=s["montage"].get("enabled", True)); self.v_mauto = tk.BooleanVar(value=s["montage"].get("auto", True))
        self.v_mmin = tk.IntVar(value=s["montage"]["min_minutes"]); self.v_mmax = tk.IntVar(value=s["montage"]["max_minutes"])
        self.v_mlabel = tk.StringVar(value=s["montage"].get("label", "recap"))

        def group(title, sub=None):
            g = ttk.LabelFrame(se, text=title, padding=(12, 8, 12, 10)); g.pack(fill="x", pady=(0, 12))
            if sub: hint(g, sub).pack(anchor="w", pady=(0, 6))
            return g
        def path_row(g, label, var, tip=None):
            ttk.Label(g, text=label).pack(anchor="w", pady=(4, 0))
            r = ttk.Frame(g); r.pack(fill="x")
            e = ttk.Entry(r, textvariable=var); e.pack(side="left", fill="x", expand=True)
            ttk.Button(r, text="Browse…", command=lambda: self._pick(var)).pack(side="left", padx=(6, 0))
            if tip: hint(g, tip).pack(anchor="w")

        g = group("Recordings", "Where KillFeed looks for new video files. Subfolders are included; its own output is skipped.")
        path_row(g, "Main recordings (16:9)", self.v_in)
        path_row(g, "Ready-made 9:16 recordings (optional, e.g. Aitum Vertical)", self.v_vertdir, "Leave empty if you only record normal 16:9.")
        ttk.Checkbutton(g, text="When the same kill exists in both, use the 9:16 as the short (it is already formatted)", variable=self.v_prefv).pack(anchor="w", pady=(4, 0))
        path_row(g, "Extra folders (optional, separate with ; )", self.v_extra, "For example a second drive or a Medal folder.")

        g = group("Output", "Finished clips. Publish\\, Other\\ and Recaps\\ are created inside this folder when needed.")
        path_row(g, "Output folder", self.v_out, "Tip: a OneDrive / Google Drive / Dropbox folder syncs the clips to your phone, so you can publish from the YouTube app.")

        g = group("Shorts", "Vertical 9:16 clips, 18–40 s, one .txt with the title next to each.")
        ttk.Checkbutton(g, text="Make shorts", variable=self.v_shorts).pack(anchor="w")
        ttk.Label(g, text="Good enough for Publish\\:").pack(anchor="w", pady=(8, 0))
        for t, v in (("Multikill or vehicle destroyed (recommended)", "multi_or_veh"), ("Every kill – I'll pick myself", "all"), ("Multikills only", "multi_only")):
            ttk.Radiobutton(g, text=t, variable=self.v_rule, value=v).pack(anchor="w", padx=(18, 0))
        ttk.Checkbutton(g, text="If a session gives nothing for Publish, promote its best single kill anyway", variable=self.v_fallback).pack(anchor="w", pady=(6, 0))
        ttk.Label(g, text="How 16:9 recordings become 9:16:").pack(anchor="w", pady=(8, 0))
        r = ttk.Frame(g); r.pack(anchor="w", padx=(18, 0))
        ttk.Radiobutton(r, text="Centre crop (sharp, shows the crosshair area)", variable=self.v_style, value="center").pack(anchor="w")
        ttk.Radiobutton(r, text="Blurred background (whole picture, smaller)", variable=self.v_style, value="blur").pack(anchor="w")
        ttk.Radiobutton(r, text="Split (whole picture on top, action zoomed below)", variable=self.v_style, value="stack").pack(anchor="w")

        g = group("Recap", "A 16:9 chronological summary of the day's kills, cut from your normal recordings. Saved as “WARDOGS <name> <date>.mp4” in Recaps\\.")
        ttk.Checkbutton(g, text="Make recaps", variable=self.v_menabled).pack(anchor="w")
        ttk.Checkbutton(g, text="Build automatically when enough is collected (otherwise only via “Make recap now”)", variable=self.v_mauto).pack(anchor="w")
        r = ttk.Frame(g); r.pack(anchor="w", pady=(8, 0))
        ttk.Label(r, text="Length: from").pack(side="left")
        ttk.Spinbox(r, from_=1, to=60, textvariable=self.v_mmin, width=4).pack(side="left", padx=4)
        ttk.Label(r, text="to").pack(side="left")
        ttk.Spinbox(r, from_=1, to=120, textvariable=self.v_mmax, width=4).pack(side="left", padx=4)
        ttk.Label(r, text="minutes").pack(side="left")
        ttk.Label(r, text="      Name in the file:").pack(side="left")
        ttk.Entry(r, textvariable=self.v_mlabel, width=12).pack(side="left", padx=4)

        g = group("Behaviour")
        ttk.Checkbutton(g, text="Start with Windows (hidden in the tray)", variable=self.v_auto).pack(anchor="w")
        ttk.Checkbutton(g, text="Wait while the game is running (saves CPU – clipping starts when you close WARDOGS)", variable=self.v_pause).pack(anchor="w")
        ttk.Checkbutton(g, text="Start the OBS recording when the game starts, and stop it when you close the game (needs OBS's WebSocket server on)",
                        variable=self.v_obsrec).pack(anchor="w")
        ttk.Checkbutton(g, text="Windows notification when new clips are ready", variable=self.v_notify).pack(anchor="w")

        r = ttk.Frame(se); r.pack(fill="x", pady=(4, 0))
        ttk.Button(r, text="Save", command=self.save_settings, style="Primary.TButton").pack(side="left")
        self.v_saved = tk.StringVar(value=""); ttk.Label(r, textvariable=self.v_saved, style="Muted.TLabel").pack(side="left", padx=12, pady=(4, 0))

    # ---- advanced
    def _build_advanced(self, nb):
        av = self._scroll_tab(nb, "Advanced")
        hint(av, "Timing and detection. The defaults are tuned for WARDOGS at 1080p/1440p – change them only if the clips consistently start too early or too late.", wraplength=820).pack(anchor="w", pady=(0, 8))
        self.adv = {}
        spec = [
            ("Shorts", [
                ("Seconds before the kill", ("shorts", "pre"), "How much lead-up the short keeps before the first kill."),
                ("Seconds after the last kill", ("shorts", "post"), "How long the short keeps rolling after the last kill."),
                ("Join kills closer than N s into one short", ("shorts", "gap"), "Two kills 8 s apart become one multikill short when this is 12."),
                ("Minimum short length, seconds", ("shorts", "min"), None),
                ("Maximum short length, seconds", ("shorts", "max"), "YouTube Shorts allow up to 60 s; 20–35 s performs best."),
                ("Skip a lone kill with nothing within N s (0 = keep them)", ("shorts", "lonely_gap_s"),
                 "Measured over six sessions, 76 % of every clip cut was a single kill with nothing near it. "
                 "None of them can reach Publish anyway, so they only cost clipping time and disk. A kill and "
                 "the vehicle it destroyed count as one moment together, so those are kept."),
            ]),
            ("Recap", [
                ("Seconds before each kill", ("montage", "pre"), None),
                ("Seconds after each kill", ("montage", "post"), None),
                ("Maximum seconds per clip", ("montage", "clip_max"), None),
                ("Minimum kills for a clip to be included", ("montage", "min_kills"), None),
                ("Use recordings from the last N days", ("montage", "lookback_days"), None),
            ]),
            ("Detection", [
                ("Treat kills within N s as the same kill", ("dedup_seconds",), "Removes duplicates when the same moment exists in a replay and a full recording."),
                ("Delete clips in Other\\ after N days (0 = never)", ("cleanup", "andre_days"), "Your own recordings are never touched."),
            ]),
        ]
        cols = ttk.Frame(av); cols.pack(fill="x")
        left = ttk.Frame(cols); left.grid(row=0, column=0, sticky="nw", padx=(0, 40)); right = ttk.Frame(cols); right.grid(row=0, column=1, sticky="nw")
        for parent, groups in ((left, spec[:1] + spec[2:]), (right, spec[1:2])):
            r = 0
            for title, items in groups:
                ttk.Label(parent, text=title, style="Group.TLabel").grid(row=r, column=0, sticky="w", pady=(6, 2), columnspan=2); r += 1
                for lbl, key, tip in items:
                    v = tk.IntVar(value=self._get(key)); self.adv[key] = v
                    l = ttk.Label(parent, text=lbl); l.grid(row=r, column=0, sticky="w", pady=1, padx=(12, 16))
                    sp = ttk.Spinbox(parent, from_=0, to=999, textvariable=v, width=6); sp.grid(row=r, column=1, sticky="w")
                    if tip: Tip(l, tip); Tip(sp, tip)
                    r += 1
        ttk.Label(av, text="Disk space", style="Group.TLabel").pack(anchor="w", pady=(14, 2))
        ds = ttk.Frame(av); ds.pack(fill="x", padx=(12, 0))
        self.v_delsrc = tk.BooleanVar(value=self.s.get("cleanup", {}).get("delete_source_after_clip", False))
        self.v_keeprecap = tk.BooleanVar(value=self.s.get("cleanup", {}).get("keep_source_for_recap", True))
        c1 = ttk.Checkbutton(ds, text="Delete old recordings when space is needed", variable=self.v_delsrc)
        c1.pack(anchor="w")
        Tip(c1, "Recordings are kept so they can be clipped again if something was wrong, and the oldest are "
                "deleted only when the limits below are reached. This cannot be undone – the file is gone, "
                "not moved to the Recycle Bin. Recordings that failed to clip, or where no kill text was "
                "read, are never deleted automatically.")
        # Hvert tall har en glidebryter OG et felt. Glidebryteren for aa kjenne paa kompromisset, feltet for
        # et eget tall - ogsaa utenfor glidebryterens omraade. Ved siden av staar hva tallet betyr i tid.
        lim = ttk.Frame(ds); lim.pack(anchor="w", padx=(24, 0), pady=(2, 4))
        try: disk_gb = shutil.disk_usage(self.s.get("input_dir") or os.path.expanduser("~")).total / C.GB
        except Exception: disk_gb = 2000.0
        pace = C.recording_pace_gb_per_day(self.L)
        def cap_hint(n):
            if n <= 0: return "no limit – recordings are only deleted when the disk runs low"
            if not pace: return ""
            return f"≈ {n / pace:.0f} days of recording at your recent pace ({pace * 7:.0f} GB a week)"
        def free_hint(n):
            return f"of {disk_gb:.0f} GB on the disk" if disk_gb else ""
        def days_hint(n):
            if n <= 0: return "no minimum – the GB limit alone decides"
            since = datetime.datetime.now() - datetime.timedelta(days=n)
            return f"everything recorded since {since:%d %b} stays, unless the disk runs low"
        rows = (("Keep at most (GB of recordings)", ("cleanup", "keep_max_gb"), 0, max(500, int(disk_gb)), 50, cap_hint,
                 "When your recordings add up to more than this, the oldest are deleted. 0 = no limit, delete only when the disk runs low."),
                ("Always leave free on the disk (GB)", ("cleanup", "min_free_gb"), 0, max(100, int(disk_gb / 2)), 10, free_hint,
                 "If the disk gets below this, older recordings are deleted even if they are younger than the days below. The disk always wins."),
                ("Keep every recording for at least (days)", ("cleanup", "keep_min_days"), 0, 60, 1, days_hint,
                 "Time to look through the clips, and for KillFeed to clip a recording again if something was wrong, before it can be deleted for the GB limit."))
        for row, (lbl, key, lo, hi, step, hint_fn, tip) in enumerate(rows):
            self._slider_row(lim, row, lbl, key, lo, hi, step, hint_fn, tip)
        try: _st = C.recordings_status_text(self.s, self.L)
        except Exception as e: _st = f"(could not read the recordings folder: {e})"
        ttk.Label(ds, text=_st, style="Muted.TLabel", wraplength=640, justify="left").pack(anchor="w", padx=(24, 0), pady=(0, 6))
        c2 = ttk.Checkbutton(ds, text="    …but keep it until its kills have been used in a recap", variable=self.v_keeprecap)
        c2.pack(anchor="w")
        self.v_bank = tk.BooleanVar(value=self.s.get("cleanup", {}).get("recap_bank", True))
        c3 = ttk.Checkbutton(ds, text="Keep the recap pieces as separate small files (RecapBank\\)", variable=self.v_bank)
        c3.pack(anchor="w")
        Tip(c3, "Cuts the recap-sized pieces out while clipping and keeps them next to your clips – under a "
                "gigabyte per session instead of tens. Once a recording is in the bank the recap no longer "
                "needs it, so it can be deleted straight away.")
        Tip(c2, "The recap is cut from the recording itself, not from the shorts. Turn this off and a kill that has "
                "not made it into a recap yet will never appear in one.")

        b = ttk.Frame(av); b.pack(fill="x", pady=(14, 0))
        ttk.Button(b, text="Save", command=self.save_settings, style="Primary.TButton").pack(side="left")
        ttk.Button(b, text="Reset to defaults", command=self.reset_defaults).pack(side="left", padx=8)

        ttk.Label(av, text="Maintenance", style="Group.TLabel").pack(anchor="w", pady=(22, 4))
        m = ttk.Frame(av); m.pack(fill="x")
        b1 = ttk.Button(m, text="Rescan everything", command=self.rescan_all); b1.pack(side="left")
        Tip(b1, "Clip every recording again – you choose whether the old clips are deleted first, kept, or only failed recordings are retried.")
        b0 = ttk.Button(m, text="Reset and start over", command=self.reset_all, style="Primary.TButton"); b0.pack(side="left", padx=8)
        Tip(b0, "Throw away every clip KillFeed has made and clip all your recordings again from scratch with the "
                "current settings. Your own recordings are never touched, and nothing already on YouTube is removed.")
        b2 = ttk.Button(m, text="Open settings folder", command=lambda: os.startfile(C.appdata_dir())); b2.pack(side="left", padx=8)
        Tip(b2, "settings.json, ledger.json, killfeed.log and the text reports live here.")
        b3 = ttk.Button(m, text="Check for updates", command=self.check_updates); b3.pack(side="left")
        Tip(b3, f"Opens the download page. You are running {VERSION}.")
        b4 = ttk.Button(m, text="Browse clips", command=self.open_clip_browser); b4.pack(side="left", padx=8)
        Tip(b4, "Builds clips.html in your output folder and opens it: every clip with a still, sortable by "
                "kills, distance or length. It syncs to your phone with the clips.")
        hint(av, f"{C.appdata_dir()}", wraplength=820).pack(anchor="w", pady=(6, 0))

    # ---- log
    def _build_log(self, nb):
        lg = ttk.Frame(nb, padding=(18, 12, 18, 12)); nb.add(lg, text="Log")
        hint(lg, "Everything KillFeed does, newest at the bottom. This is what “Send feedback” includes.").pack(anchor="w", pady=(0, 6))
        self.txt = tk.Text(lg, wrap="word", state="disabled", font=FMONO, bg=PANEL, fg=FG, relief="flat", padx=10, pady=8, insertbackground=FG)
        self.txt.pack(fill="both", expand=True)
        try:
            with open(C.LOGFILE, encoding="utf-8", errors="replace") as f: tail = f.read()[-20000:]
            self.txt.configure(state="normal"); self.txt.insert("end", tail); self.txt.see("end"); self.txt.configure(state="disabled")
        except Exception: pass

    # ================================================================ settings helpers
    def _slider_row(self, parent, row, label, key, lo, hi, step, hint_fn, tip):
        """Glidebryter + tallfelt paa samme verdi, og en forklaring som foelger med.

        Glidebryteren runder til `step` (50 GB, 10 GB, 1 dag). Feltet tar hvilket som helst tall, ogsaa
        utenfor glidebryterens omraade - da staar glidebryteren i enden, og tallet ditt gjelder."""
        v = tk.IntVar(value=self._get(key)); self.adv[key] = v
        quiet = {"on": False}                       # glidebryteren flyttes av feltet: ikke rund av tallet ditt
        def from_scale(x):
            if quiet["on"]: return
            n = int(round(float(x) / step) * step)
            if n != v.get(): v.set(n)
        l = ttk.Label(parent, text=label); l.grid(row=row, column=0, sticky="w", pady=2, padx=(0, 12))
        sc = ttk.Scale(parent, from_=lo, to=hi, orient="horizontal", length=240, command=from_scale)
        sc.grid(row=row, column=1, sticky="we", pady=2)
        sp = ttk.Spinbox(parent, from_=0, to=99999, increment=step, textvariable=v, width=7)
        sp.grid(row=row, column=2, sticky="w", padx=8)
        hint = ttk.Label(parent, text="", style="Muted.TLabel"); hint.grid(row=row, column=3, sticky="w")
        def sync(*_):
            try: n = int(v.get())
            except (tk.TclError, ValueError): return    # halvskrevet tall i feltet - vent
            want = min(max(n, lo), hi)
            if abs(float(sc.get()) - want) > 0.01:
                quiet["on"] = True
                try: sc.set(want)
                finally: quiet["on"] = False
            hint.configure(text=hint_fn(n) if hint_fn else "")
        v.trace_add("write", sync); sync()
        for w in (l, sc, sp): Tip(w, tip)
        return v

    def _get(self, key):
        d = self.s
        for k in key: d = d[k]
        return d

    def _pick(self, var):
        d = filedialog.askdirectory(initialdir=var.get() if os.path.isdir(var.get()) else os.path.expanduser("~"))
        if d: var.set(d.replace("/", "\\"))

    def save_settings(self):
        s = self.s
        s["input_dir"] = self.v_in.get().strip(); s["output_dir"] = self.v_out.get().strip()
        s["extra_input_dirs"] = [x.strip() for x in self.v_extra.get().split(";") if x.strip()]
        s["vertical_dir"] = self.v_vertdir.get().strip(); s["prefer_vertical"] = self.v_prefv.get()
        s["autostart"] = self.v_auto.get(); s["pause_while_game_running"] = self.v_pause.get(); s["notify"] = self.v_notify.get()
        s["obs_autorecord"] = self.v_obsrec.get()
        s["style"] = self.v_style.get(); s["make_shorts"] = self.v_shorts.get()
        C.apply_rule_choice(s["shorts"], self.v_rule.get())   # skriver shorts.publish - det koen faktisk bruker
        s["shorts"]["fallback_single_when_empty"] = self.v_fallback.get()
        s["montage"]["enabled"] = self.v_menabled.get(); s["montage"]["auto"] = self.v_mauto.get()
        s["montage"]["min_minutes"] = max(1, self.v_mmin.get()); s["montage"]["max_minutes"] = max(s["montage"]["min_minutes"], self.v_mmax.get())
        s["montage"]["label"] = self.v_mlabel.get().strip() or "recap"
        s["cleanup"]["delete_source_after_clip"] = self.v_delsrc.get()
        s["cleanup"]["keep_source_for_recap"] = self.v_keeprecap.get()
        s["cleanup"]["recap_bank"] = self.v_bank.get()
        for key, v in self.adv.items():
            d = s
            for k in key[:-1]: d = d[k]
            try: d[key[-1]] = int(v.get())
            except Exception: pass
        before = self._clip_signature
        rule_before = self._rule_signature()
        C.save_settings(s); set_autostart(s["autostart"])
        if rule_before != self._rule_signature():
            try:
                np, na = C.resort_clips(s, self.L, log=self.log)
                if np or na:
                    self.status(f"Re-sorted with the new rule: {np} to Publish, {na} to Other.", "")
                    self.refresh_stats()
            except Exception as e:
                self.log(f"Could not re-sort existing clips: {e}")
        probs = C.preflight(self.s, killclip)
        self.log("Settings saved."); self.v_saved.set(f"Saved {datetime.datetime.now():%H:%M}" + ("" if not probs else " – but: " + probs[0]))
        self.status("Settings saved.", "")
        self._clip_signature = self._sig()
        if before != self._clip_signature and self.L["processed"]:
            # A line, not a dialog. Saving a setting should never put a button that deletes every
            # clip you have in front of the cursor - press "Rescan everything" when you mean it.
            self.v_saved.set(f"Saved {datetime.datetime.now():%H:%M} - clips you already have used the old values")
            self.status("Settings saved.", "Existing clips were cut with the old values - press "
                                           "\u201cRescan everything\u201d below when you want them redone.")
            self.log("Settings saved - existing clips still have the old values (Rescan everything redoes them).")

    def _rule_signature(self):
        """What decides Publish vs Other. Changing this re-sorts the clips we already have."""
        sh = self.s["shorts"]
        p = sh.get("publish") or {}
        return (p.get("double_s"), p.get("pace_s"), p.get("pace_need"), p.get("vehicle_qualifies"))

    def _sig(self):
        return tuple(self._get(k) for k in sorted(C.CLIP_KEYS))

    def reset_defaults(self):
        if not messagebox.askyesno(APP, "Reset the timing and detection values to the defaults?"): return
        for key, v in self.adv.items():
            d = C.DEFAULTS
            for k in key: d = d[k]
            v.set(d)
        self.save_settings()

    def rescan_all(self, reason=None):
        """Stop whatever is running right now, ask how to rescan, then do it as soon as the current file has let go."""
        self.log(f"Rescan requested (busy={self.busy})."); self.show()
        nfail = C.failed_count(self.L)
        opts = [("Start fresh", "fresh"), ("Re-clip, keep clips", "keep")]
        if nfail: opts.append((f"Retry {nfail} failed", "retry"))
        opts.append(("Cancel", None))
        ans = choose(self, "Rescan recordings",
                     (reason + "\n\n" if reason else "") +
                     "Start fresh – deletes everything in Publish, Other and Recaps, then clips every recording again with the current settings.\n\n"
                     "Re-clip, keep clips – clips every recording again; a new clip with the same name replaces the old one, recaps get a (2) suffix.\n\n"
                     + (f"Retry failed – only the {nfail} recording(s) that ended in an error are tried again.\n\n" if nfail else "") +
                     "Your own recordings are never touched.", opts)
        if not ans:
            self.log("Rescan cancelled."); return
        self._pending_action = ans; self.nb.select(0)
        if self.busy:
            # abort only now that the answer is in - Cancel used to leave the current file killed anyway
            self.stop_req = True; killclip.ABORT = True
            for pr in list(getattr(killclip, "_procs", [])):
                try: pr.kill()
                except Exception: pass
            self.status("Stopping…", "Rescan starts as soon as the current file has been aborted.")
        else: self._apply_rescan()

    def reset_all(self):
        """Empty the queue and clip everything again - the one button for 'start over with the current rules'.
        It deliberately stops at the disk: recordings are never deleted here, and neither is anything that has
        already gone to YouTube. The nightly job skips a re-cut clip of a kill it has already uploaded, because
        it matches on the clock time of the kills and not on the file name."""
        n_clips = len(self.L.get("clips", {}))
        ok = choose(self, "Reset and start over",
                    "This throws away everything KillFeed has made and starts again:\n\n"
                    f"   • {n_clips} clip(s) in Publish\\, Other\\ and Recaps\\ are deleted\n"
                    "   • the recap bank is emptied\n"
                    "   • every recording is clipped again with the settings you have now\n\n"
                    "Your own recordings are not touched, and videos already on YouTube are left alone – the "
                    "nightly job recognises a kill it has already uploaded even if the clip is cut slightly "
                    "differently this time.\n\n"
                    "Clipping everything again takes hours, and until it is done you have no clips at "
                    "all - the deleting happens first. You can keep using the PC while it runs.",
                    [("Reset and start over", "fresh"), ("Cancel", None)])
        if not ok:
            self.log("Reset cancelled."); return
        self.log("Reset requested."); self.show()
        if self.busy:
            self.stop_req = True; killclip.ABORT = True
            for pr in list(getattr(killclip, "_procs", [])):
                try: pr.kill()
                except Exception: pass
            self._pending_action = "fresh"
            self.status("Stopping…", "The reset starts as soon as the current file has been aborted.")
            self.nb.select(0); return
        self._pending_action = "fresh"; self.nb.select(0); self._apply_rescan()

    def _apply_rescan(self):
        ans, self._pending_action = self._pending_action, None
        if ans == "retry":
            n = C.retry_failed(self.L); self.log(f"Retrying {n} failed recording(s).")
        else:
            if ans == "fresh":
                n = C.delete_outputs(self.s); self.log(f"Deleted {n} old clip files from Publish/Other/Recaps.")
            C.reset_ledger(self.L); self.log("Ledger reset – all recordings will be clipped again.")
        self.refresh_stats(); self.run_now()

    # ================================================================ clip list
    def refresh_stats(self):
        st = C.ledger_stats(self.L)
        for k in ("today", "week", "recaps", "sources"): self.v_nums[k].set(str(st[k]))
        self.tree.delete(*self.tree.get_children()); self.rows = {}
        q = self.v_search.get().strip().lower(); flt = self.v_filter.get()
        for row in st["recent"]:
            if flt != "All" and row["where"] != flt: continue
            if q:
                title = self.L["clips"].get(row["name"], {}).get("title") or ""
                hay = " ".join([row["name"], title, " ".join(row["victims"]), f"{row['at']:%d.%m.%Y}", "vehicle" if row["vehicles"] else "", "multikill" if row["kills"] >= 2 else ""]).lower()
                if q not in hay: continue
            iid = self.tree.insert("", "end", values=(f"{row['at']:%d.%m %H:%M}" if row["at"].year > 2000 else "", row["name"], row["kills"], row["vehicles"] or "",
                                                       f"{row['dist']} m" if row["dist"] else "", row["where"]), tags=("pub" if row["where"] == "Publish" else "other",))
            self.rows[iid] = row
        self._stats_dirty = False

    def _sel(self):
        s = self.tree.selection()
        return self.rows.get(s[0]) if s else None

    def _tree_menu(self, e):
        iid = self.tree.identify_row(e.y)
        if iid: self.tree.selection_set(iid); self.menu.tk_popup(e.x_root, e.y_root)

    def clip_open(self):
        r = self._sel()
        if r and os.path.exists(r["path"]): os.startfile(r["path"])
        elif r: messagebox.showinfo(APP, "That file is no longer there (moved or deleted).")

    def clip_reveal(self):
        r = self._sel()
        if r and os.path.exists(r["path"]): subprocess.Popen(["explorer", "/select,", r["path"]])
        elif r: messagebox.showinfo(APP, "That file is no longer there (moved or deleted).")

    def clip_copy_title(self):
        r = self._sel()
        if not r: return
        t = self.L["clips"].get(r["name"], {}).get("title") or os.path.splitext(r["name"])[0]
        self.clipboard_clear(); self.clipboard_append(t); self.status("Title copied.", t)

    def clip_why(self):
        r = self._sel()
        if r: messagebox.showinfo(APP, C.why_text(r, self.s))

    def clip_forget_source(self):
        r = self._sel()
        if not r or not r["source"]: return
        src = os.path.basename(r["source"])
        if self.busy: messagebox.showinfo(APP, "Wait until the current run has finished."); return
        if not messagebox.askyesno(APP, f"Clip {src} again on the next run?\n\nThe clips it produced stay in their folders; new ones will be added next to them."): return
        n = C.forget_source(self.L, src); self.log(f"Forgot {src} ({n} entries) – it will be clipped again."); self._stats_dirty = True; self.run_now()

    # ================================================================ log / status
    def _log_hook(self, msg): self.lines.append(msg)
    def log(self, msg): C.log(msg)

    def _pump(self):
        # Spillet kjoerer: ingenting tegnes, ingenting regnes ut. Et synlig vindu over et
        # fullskjermspill tvinger Windows til aa komponere skrivebordet i stedet for aa la spillet
        # kjoere eksklusivt, og en loekke som tegner tre ganger i sekundet holder den komposisjonen
        # i gang. Det kostet bilder selv med klippingen stoppet. Her gjoer vi ingenting i det hele
        # tatt, og ser etter igjen hvert annet sekund.
        if self._dormant:
            return self.after(2000, self._pump)
        if self.busy:
            self._spin_i = (self._spin_i + 1) % 4; self.v_spin.set("◐◓◑◒"[self._spin_i])
            self.v_primary.set("■   Stop after this file" if not self.stop_req else ("■   Stop now" if not killclip.ABORT else "Stopping…"))
            self.b_run.configure(state="disabled" if killclip.ABORT else "normal"); self.b_recap.configure(state="disabled")
        else:
            self.v_spin.set(" "); self.v_primary.set("▶   Run now"); self.b_run.configure(state="normal"); self.b_recap.configure(state="normal")
        badge, col = ("● paused", MUTED) if self.paused else (("● working", GOLD) if self.busy else ("● watching", GREEN))
        if self.v_badge.get() != badge: self.v_badge.set(badge); self.l_badge.configure(foreground=col)
        self._tray_update()
        if self.lines:
            self.txt.configure(state="normal")
            while self.lines: self.txt.insert("end", self.lines.pop(0) + "\n")
            self.txt.see("end"); self.txt.configure(state="disabled")
        if self._stats_dirty and not self.busy: self.refresh_stats()
        elif self.busy and time.time() - getattr(self, "_last_stats", 0) > 5: self.refresh_stats(); self._last_stats = time.time()
        if not self.busy and getattr(self, "_pending_action", None):      # rescan chosen while clipping: run it now that the file let go
            self._apply_rescan()
        self.after(300, self._pump)

    def status(self, msg, sub=None):
        def go():
            self.v_status.set(msg)
            if sub is not None: self.v_sub.set(sub)
        self.after(0, go)
    def progress(self, n, tot):
        self.after(0, lambda: self.prog.configure(maximum=max(1, tot), value=n))

    def show(self):
        self.deiconify(); self.lift(); self.focus_force()
    def hide(self):
        self.withdraw()
        if not self.s.get("tray_hint_shown"):
            self.s["tray_hint_shown"] = True; C.save_settings(self.s)
            toast(APP, "KillFeed keeps running in the tray (next to the clock). Right-click the icon to open or quit.")

    def open_out(self):
        d = self.s.get("output_dir")
        if d and os.path.isdir(d): os.startfile(d)
        else: messagebox.showinfo(APP, "The output folder does not exist yet – it is created with the first clip.")

    # ================================================================ tray
    def _start_tray(self):
        try:
            import pystray
            self.icons = tray_icons()
            menu = pystray.Menu(
                pystray.MenuItem("Open KillFeed", lambda: self.after(0, self.show), default=True),
                pystray.MenuItem(lambda i: "Working…" if self.busy else "Run now", lambda: self.after(0, self.run_now), enabled=lambda i: not self.busy),
                pystray.MenuItem("Make recap now", lambda: self.after(0, self.montage_now)),
                pystray.MenuItem("Open output folder", lambda: self.after(0, self.open_out)),
                pystray.MenuItem("Browse clips", lambda: self.after(0, self.open_clip_browser)),
                pystray.MenuItem("Pause", lambda: self.after(0, self.toggle_pause), checked=lambda i: self.paused),
                pystray.MenuItem("Discord", lambda: self.after(0, self.open_discord)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", lambda: self.after(0, self.quit_app)))
            self.icon = pystray.Icon(APP, self.icons["idle"], f"{APP} – watching recordings", menu)
            self.icon.run_detached()
            self.log("Tray icon active (Windows 11 hides it under ^ next to the clock until you drag it out). The close button hides the window; Quit is in the menu.")
        except Exception as e:
            self.icon = None; self.log(f"Tray icon could not be created ({e}). The window stays open; use Quit to stop.")
            self.protocol("WM_DELETE_WINDOW", self.quit_app); self.show()

    def _start_clip_server(self):
        """A tiny local web server so the clip browser can write your marks back into the ledger.

        127.0.0.1 only, a port the OS picks, and it answers exactly two things: the page itself and a
        rating. Nothing on the network can reach it and it serves no path of its own choosing - anything
        else gets a 404. Without it the page still opens from disk, it just cannot save."""
        import http.server, threading, json as _json, urllib.parse
        app = self
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass          # keep the console quiet
            def _send(self, code, body=b"", ctype="text/plain; charset=utf-8"):
                self.send_response(code); self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store"); self.end_headers()
                if body: self.wfile.write(body)
            def _send_clip(self, full, ctype):
                """Serve a clip, honouring Range so the browser can scrub and so hover-preview works."""
                try: size = os.path.getsize(full)
                except OSError: return self._send(404, b"not found")
                start, end, status = 0, size - 1, 200
                rng = self.headers.get("Range") or ""
                if rng.startswith("bytes="):
                    try:
                        a, _, b = rng[6:].partition("-")
                        if a: start = int(a)
                        if b: end = min(int(b), size - 1)
                        if start > end or start >= size: raise ValueError
                        status = 206
                    except ValueError:
                        self.send_response(416); self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers(); return
                length = end - start + 1
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                if status == 206: self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                try:
                    with open(full, "rb") as fh:
                        fh.seek(start); left = length
                        while left > 0:
                            chunk = fh.read(min(262144, left))
                            if not chunk: break
                            self.wfile.write(chunk); left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass                      # the browser moved on mid-clip; nothing to report

            def do_GET(self):
                path = urllib.parse.urlparse(self.path).path
                if path in ("/", "/clips.html"):
                    f = C.clip_page_path(app.s)
                    try: body = open(f, "rb").read()
                    except OSError: return self._send(404, b"no clip page yet")
                    return self._send(200, body, "text/html; charset=utf-8")
                if path.startswith("/clip/"):
                    # only ever files inside the output folder, and only the kinds we produce
                    base = os.path.abspath(app.s.get("output_dir") or "")
                    rel = urllib.parse.unquote(path[len("/clip/"):])
                    full = os.path.abspath(os.path.join(base, rel))
                    if not base or not os.path.isdir(base): return self._send(404, b"no output folder")
                    if full != base and not full.startswith(base + os.sep): return self._send(404, b"not found")
                    ct = {".mp4": "video/mp4", ".mkv": "video/x-matroska", ".mov": "video/quicktime",
                          ".jpg": "image/jpeg", ".txt": "text/plain; charset=utf-8"}.get(os.path.splitext(full)[1].lower())
                    if not ct or not os.path.isfile(full): return self._send(404, b"not found")
                    return self._send_clip(full, ct)
                return self._send(404, b"not found")
            def do_POST(self):
                _p = urllib.parse.urlparse(self.path).path
                if _p == "/truth": return self._truth()
                if _p != "/rate":
                    return self._send(404, b"not found")
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > 4096: return self._send(413, b"too big")
                    d = _json.loads(self.rfile.read(n) or b"{}")
                    name, rating = str(d.get("name") or ""), int(d.get("rating") or 0)
                except Exception:
                    return self._send(400, b"bad request")
                if not name: return self._send(400, b"no clip named")
                ok = C.set_rating(app.L, name, rating)
                if not ok: return self._send(404, b"unknown clip")
                app.after(0, lambda: app.log(f"Marked {name}: {'keep' if rating > 0 else ('never post' if rating < 0 else 'undecided')}"))
                return self._send(200, b'{"ok":true}', "application/json")

            def _truth(self):
                """Fasit fra et menneske som har sett klippet: hva skjedde faktisk.

                Det er dette som gjoer at treffsikkerheten kan MAALES i stedet for resonneres fram.
                Samme sperrer som /rate: bare loopback, liten kropp, ukjent klipp gir 404."""
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > 4096: return self._send(413, b"too big")
                    d = _json.loads(self.rfile.read(n) or b"{}")
                    name = str(d.get("name") or "")
                    if d.get("clear"):
                        kills = veh = None; confirm = None
                    elif d.get("confirm"):
                        kills = veh = None; confirm = True
                    else:
                        kills = None if d.get("kills") is None else int(d["kills"])
                        veh = None if d.get("vehicles") is None else int(d["vehicles"])
                        confirm = None
                except Exception:
                    return self._send(400, b"bad request")
                if not name: return self._send(400, b"no clip named")
                if not C.set_truth(app.L, name, kills, veh, confirm):
                    return self._send(404, b"unknown clip")
                what = ("not checked" if (kills is None and veh is None and not confirm)
                        else "counts are right" if confirm else f"{kills} kills, {veh} vehicles")
                app.after(0, lambda: app.log(f"You said about {name}: {what}"))
                # Og saa gjoer vi noe med det: tittel, poeng og plassering settes etter DITT tall.
                # Svaret sendes tilbake til sida, saa kortet kan si hva rettelsen foerte til i stedet
                # for bare "saved" - det var umulig aa se at merkingen hadde noen virkning.
                try:
                    did = C.apply_truth(app.s, app.L, name, killclip, log=lambda m: None)
                except Exception as e:
                    did = {"did": f"saved, but could not re-sort: {e}"}
                # apply_truth gir en ordbok med did/title/score/kills/veh/where, og de skal ligge
                # FLATT i svaret - sida leser out.kills og out.title direkte. Pakket inn under "did"
                # ble de usynlige for sida, og da sto tallet stille paa kortet selv om hvert trykk
                # ble lagret: sytten trykk, sytten lagringer, ingen bevegelse paa skjermen.
                out = {"ok": True}
                out.update(did if isinstance(did, dict) else {"did": str(did)})
                return self._send(200, _json.dumps(out).encode("utf-8"), "application/json")
        # A fixed port first: clips.html has the address baked into it, so a page written yesterday (or by
        # a run that finished overnight) only keeps working if we land on the same port again. Fall back to
        # whatever is free if something else has taken it.
        srv = None
        for port in (8771, 8772, 8773, 0):
            try:
                srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H); break
            except OSError:
                continue
        if srv is None:
            self.log("Clip server could not start – marking clips will not save."); return None
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self._clip_srv = srv
        C.API_BASE = f"http://127.0.0.1:{srv.server_address[1]}"
        self.log(f"Clip server on {C.API_BASE}")
        return C.API_BASE

    def open_clip_browser(self):
        """Build clips.html from the ledger and open it. Reading only, so it works during a run too –
        thumbnails are cached, so only clips we have not seen before cost an ffmpeg call."""
        self.status("Building the clip browser…" + (" (a run is going, so new clips open without a picture)" if self.busy else ""), "")
        self.log("Building the clip browser…")
        if not getattr(self, "_clip_srv", None): self._start_clip_server()
        def work():
            p, err = None, None
            try:
                p = C.write_clip_page(self.s, self.L, killclip, log=self.log, make_thumbs=not self.busy)
            except Exception as e:
                err = e; self.log(f"Clip browser failed: {e}")
            if not p:
                old = C.clip_page_path(self.s)                 # fall back to the last one we managed to build
                if os.path.exists(old): p = old; self.log(f"Opening the previous clip browser: {old}")
            def done():
                if p and os.path.exists(p):
                    self.status("Clip browser opened in your browser.", "")
                    if C.API_BASE:            # served by us, so the up/down marks can be saved
                        webbrowser.open(C.API_BASE + "/clips.html")
                    else:
                        try: os.startfile(p)
                        except OSError: webbrowser.open("file:///" + os.path.abspath(p).replace("\\", "/"))
                else:
                    self.status("Could not build the clip browser.", "The Log tab has the details.")
                    messagebox.showerror("KillFeed", "Could not build the clip browser.\n\n"
                                         + (str(err) if err else "No clips with a file on disk yet.")
                                         + "\n\nThe Log tab has the details.")
            self.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def _tray_update(self):
        if not self.icon or not self.icons: return
        st = "paused" if self.paused else (("work1" if self._spin_i % 2 else "work0") if self.busy else "idle")
        if st != self._tray_state:
            self._tray_state = st
            try:
                self.icon.icon = self.icons[st]
                self.icon.title = f"{APP} – " + ("paused" if self.paused else ("working" if self.busy else "watching recordings"))
            except Exception: pass

    def toggle_pause(self):
        self.paused = not self.paused
        if self.paused:
            self.v_pausebtn.set("▶   Resume")
            self.status("Paused – not watching the folder.", "Finishing the file being clipped now, then stopping." if self.busy else "Press Resume to continue.")
        else:
            self.v_pausebtn.set("⏸   Pause"); self.status("Watching for new recordings.", self.s["input_dir"])
        if self.icon: self.icon.update_menu()

    def check_updates(self):
        import webbrowser
        url = self.s.get("update_url") or ""
        if url: webbrowser.open(url)
        else: messagebox.showinfo(APP, f"You are running {VERSION}. No update page is set yet.")

    def open_discord(self):
        import webbrowser
        url = self.s.get("discord_invite") or ""
        if url: webbrowser.open(url)
        else: messagebox.showinfo(APP, "No Discord link set (settings.json → discord_invite).")

    def quit_app(self):
        if self.busy and not messagebox.askyesno(APP, "KillFeed is clipping right now. Quit anyway? (The current file starts over next time.)"):
            return
        self.stop_flag = True
        try:
            if self.icon: self.icon.visible = False; self.icon.stop()
        except Exception: pass
        try:
            for pr in getattr(killclip, "_procs", []):      # kill ffmpeg/tesseract running now
                try: pr.kill()
                except Exception: pass
            n = C.clean_work()
            if n: C.log(f"Quit: removed {n} half-finished files.")
        except Exception: pass
        C.log("Quit by user.")
        try: self.destroy()
        finally: os._exit(0)

    # ================================================================ work
    def _game_guard_loop(self):
        """Spillet vinner alltid, ogsaa midt i en kjoering.

        pause_while_game_running stoppet bare NYE kjoeringer. En kjoering som alt var i gang klippet
        videre mens spillet hakket og innputs hang - og paa en harddisk er det ikke CPU-en som gjoer
        vondt, det er kjoen til disken spillet streamer fra. Her avbrytes fila med en gang spillet
        dukker opp. Den er da ikke ferdig og blir ikke ført i hovedboka, saa den klippes helt om
        neste gang: vi mister noen minutters arbeid, aldri et klipp.

        Egen traad fordi tasklist tar et par hundre millisekunder, og det skal ikke skje i GUI-traaden."""
        held = False; gone = 0
        while not self.stop_flag:
            try:
                on = C.game_running(self.s.get("game_process_hint", "wardogs"))
                if on is None:
                    raise _SkipRound()          # vet ikke - gjoer ingenting, spoer igjen om fem sekunder
                # Vaakne krever to "nei" paa rad (ti sekunder). Ett enkelt feilaktig svar fra tasklist
                # skal aldri kunne vekke appen mens du spiller.
                gone = 0 if on else gone + 1
                if C.should_hold_for_game(self.s, self.busy, on, held):
                    held = True
                    self.stop_req = True; killclip.ABORT = True
                    for pr in list(getattr(killclip, "_procs", [])):
                        try: pr.kill()
                        except Exception: pass
                    self.log("Game detected - clipping stopped at once. It picks up when you close the game.")
                if on and not self._dormant:
                    self.after(0, self._sleep_for_game)
                elif not on:
                    held = False
                    if self._dormant and gone >= 2: self.after(0, self._wake_after_game)
                # OBS-opptaket foelger spillet (av som standard). Lukket = to nei paa rad, som for aa vaakne.
                if on or gone >= 2: self._obs_follow(bool(on))
            except _SkipRound:
                pass
            except Exception as e:
                self.log(f"ERROR in game guard: {e}")
            for _ in range(5):
                if self.stop_flag: return
                time.sleep(1)

    def _obs_follow(self, game_on):
        """Start/stopp OBS-opptaket i egen traad: et nystartet OBS kan bruke sekunder paa aa svare,
        og vakta skal ikke vente paa det."""
        if not self.s.get("obs_autorecord"): return
        st = self.__dict__.setdefault("_obs_st", {})
        if game_on == bool(st.get("handled")): return           # ingenting nytt
        t = getattr(self, "_obs_thread", None)
        if t is not None and t.is_alive(): return
        self._obs_thread = threading.Thread(target=C.obs_on_game, args=(self.s, game_on, st, self.log), daemon=True)
        self._obs_thread.start()

    def _sleep_for_game(self):
        """Gaa helt i dvale mens spillet kjoerer: gjem vinduet og la tegneloekka sove.

        Aa stoppe klippingen holdt ikke. Vinduet og _pump kostet bilder for seg selv, og det er
        ikke rart: tre oppdateringer i sekundet av et vindu som ligger over et fullskjermspill
        holder skrivebordskomposisjonen i gang og tar spillet ut av eksklusiv fullskjerm."""
        if self._dormant: return
        self._dormant = True
        self._hid_for_game = False
        try:
            # Bare gjem hvis vi har en vei tilbake - ellers blir appen borte. Og husk at det var VI
            # som gjemte det: hadde du alt lagt det i kurven selv, skal det ligge der etterpaa.
            if self.icon and self.state() == "normal":
                self._hid_for_game = True; self.withdraw()
        except Exception: pass
        self.status("Game is running - KillFeed is asleep.", "Nothing is clipped or drawn until you close it.")
        self.log("Game detected - window hidden and the interface put to sleep.")

    def _wake_after_game(self):
        """Spillet er borte: vaakne, men ikke sprett opp foran brukeren."""
        if not self._dormant: return
        self._dormant = False
        if self._hid_for_game:
            # Tilbake dit du hadde det. Uten dette ble vinduet borte fra oppgavelinja for godt, og
            # det eneste sporet av appen var et ikon Windows 11 gjemmer under ^ ved klokka. WARDOGS
            # ligger noen sekunder i prosesslista etter at du lukker det, saa det var nok aa starte
            # KillFeed rett etter en oekt: ett femsekunders sveip, og vinduet forsvant.
            self._hid_for_game = False
            # iconify, ikke deiconify: vinduet kommer tilbake i oppgavelinja minimert. deiconify kan
            # aktivere vinduet paa Windows, og et vindu som aktiveres tar fokus fra et spill.
            try: self.iconify()
            except Exception: pass
        self.status("Watching for new recordings.", self.s["input_dir"])
        self.log("Game closed - KillFeed is awake again.")

    def _watch_loop(self):
        time.sleep(3)
        while not self.stop_flag:
            try:
                if not self.paused and not self.busy:
                    if self.s.get("pause_while_game_running", True) and C.game_running(self.s.get("game_process_hint", "wardogs")) is not False:
                        self.status("WARDOGS is running – waiting.", "Clipping starts when you close the game.")
                    elif C.ready_sources(self.s, self.L):
                        self._do_run()
                    else:
                        self.status("Watching for new recordings.", f"{self.s['input_dir']} · nothing new at {datetime.datetime.now():%H:%M}")
            except Exception as e:
                self.log(f"ERROR in watcher: {e}")
            for _ in range(int(self.s.get("watch_interval_s", 60))):
                if self.stop_flag: return
                time.sleep(1)

    def primary_action(self):
        if self.busy:
            self.stop_req = True
            if self._stop_clicks:   # second click = abort the current file right now
                killclip.ABORT = True
                for pr in list(getattr(killclip, "_procs", [])):
                    try: pr.kill()
                    except Exception: pass
                self.status("Stopping now…", "The current file is left for next time.")
            else:
                self._stop_clicks = 1; self.status(self.v_status.get(), "Stopping after this file… (click again to stop right now)")
        else: self.run_now()

    def run_now(self):
        """Asking for work means asking for work: lift the pause rather than starting a run that
        stops on the first file. A paused app used to accept Run now, abort instantly and report
        "Done: 0 ready to publish" - and after a Reset that left everything deleted and nothing
        clipped again, which is the worst state this app can be in."""
        if self.busy: return
        if self.paused:
            self.toggle_pause()                      # sets paused = False and updates the button
            self.log("Pause lifted - you asked for a run.")
        threading.Thread(target=self._do_run, daemon=True).start()

    def montage_now(self):
        if self.busy: return
        ready, cands = C.montage_ready(self.s, self.L, killclip)
        if not cands:
            messagebox.showinfo(APP, "No qualifying clips for a recap yet.\nRecaps are built from kills in your normal 16:9 recordings."); return
        have = sum(c["len"] for c in cands) / 60
        q = (f"Only {have:.1f} min collected – the minimum is {self.s['montage']['min_minutes']} min.\nBuild a shorter recap anyway?" if not ready
             else f"Build a recap now from {len(cands)} clip(s), about {min(have, self.s['montage']['max_minutes']):.1f} min?\nIt lands in Recaps\\ and takes a minute or two.")
        if not messagebox.askyesno(APP, q): return
        self.nb.select(0)
        def go():
            self.busy = True; self.status("Building recap…", "Concatenating the collected clips.")
            try:
                out = C.build_montage(self.s, self.L, killclip, force=True, log=self.log)
                if out:
                    self.status("Recap ready.", os.path.basename(out))
                    if self.s.get("notify", True): toast("Recap ready", os.path.basename(out), os.path.dirname(out))
                else:
                    self.status("No qualifying clips for a recap yet.", "Recaps use kills from your normal 16:9 recordings.")
            finally:
                self.busy = False; self._stats_dirty = True
        threading.Thread(target=go, daemon=True).start()

    def _do_run(self):
        self.busy = True; self.stop_req = False; killclip.ABORT = False; self._stop_clicks = 0
        cpu = self.s.get("cpu", {}) or {}
        killclip.WORKERS = cpu.get("workers", 0) or 0
        killclip.HWACCEL = (cpu.get("hwaccel", "") or "").strip()
        cores = cpu.get("worker_cores", "")
        mask = killclip.parse_cores(cores)
        if mask and killclip.set_affinity(mask):
            n = bin(mask).count("1")
            self.log(f"Clipping is pinned to {n} logical CPU(s): {cores}")
        try:
            probs = C.preflight(self.s, killclip)
            if probs:
                self.status("Cannot clip yet.", probs[0]); self.log("PROBLEM: " + probs[0]); return
            def prog(n, tot, name):
                self.progress(n, tot); self.status(f"Clipping {n} of {tot}", name)
            self.status("Looking for new recordings…", "")
            r = C.run_once(self.s, self.L, killclip, log=self.log, progress=prog, stop=lambda: self.stop_flag or self.paused or self.stop_req)
            self.progress(0, 1)
            npub, nand = len(r["publiser"]), len(r["andre"])
            if r.get("stopped"):
                left = r["sources"] - r.get("done", 0)
                sub = f"{r.get('done', 0)} of {r['sources']} recording(s) done, {left} left for next time"
                self.status("Stopped before it finished.", sub); self.log(f"Stopped: {sub}.")
            elif r["sources"]:
                msg = f"{npub} ready to publish, {nand} in Other" + (f", {r['duplicate']} duplicate(s) removed" if r["duplicate"] else "")
                self.status("Done.", msg); self.log(f"Done: {msg}.")
                if self.s.get("notify", True) and (npub or r["montage"]):
                    parts = []
                    if npub: parts.append(f"{npub} short{'s' if npub != 1 else ''} ready in Publish")
                    if r["montage"]: parts.append("new recap in Recaps")
                    toast(APP, " · ".join(parts), os.path.join(self.s["output_dir"], "Publish" if npub else "Recaps"))
            else:
                self.status("Nothing new.", f"Checked at {datetime.datetime.now():%H:%M}")
        except Exception as e:
            self.log(f"ERROR: {e}"); self.status("Something went wrong.", f"{e} – see the Log tab, or press Send feedback.")
        finally:
            if mask: killclip.set_affinity(0)       # tilbake til alle kjerner naar vi er ferdige
            self.busy = False; self.stop_req = False; self._stats_dirty = True

    def feedback(self):
        out = os.path.join(desktop_dir(), f"killfeed-feedback-{datetime.datetime.now():%Y%m%d-%H%M}.zip")
        try:
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                for p in [C.LOGFILE, C.SETTINGS, C.LEDGER]:
                    if os.path.exists(p): z.write(p, os.path.basename(p))
                for j in glob.glob(os.path.join(C.REPORTS, "*.json")):
                    z.write(j, "reports/" + os.path.basename(j))
            messagebox.showinfo(APP, f"Feedback zip created:\n{out}\n\nDrag it into #feedback on Discord (opening now) and say what went wrong. It contains the log and text hits only – never video.")
            try: subprocess.Popen(["explorer", "/select,", out])
            except Exception: pass
            self.open_discord()
        except Exception as e:
            messagebox.showerror(APP, f"Could not create the zip: {e}")

# ------------------------------------------------------------------ start
def main():
    if "--run" in sys.argv:                       # one pass without GUI (debugging / task scheduler)
        s = C.load_settings(); L = C.load_ledger()
        r = C.run_once(s, L, killclip, log=lambda m: print(m, flush=True))
        print(r); return
    if not single_instance():
        return
    C.log(f"{APP} {VERSION} started")
    app = App(start_hidden="--tray" in sys.argv)
    try:
        app.mainloop()
    except tk.TclError:
        pass

if __name__ == "__main__":
    main()
