#!/usr/bin/env python3
"""kf_core.py – KillFeed-kjernen som deles av tray-appen og (senere) nattjobben.

Alt som ikke er GUI ligger her:
  * innstillinger i %APPDATA%\\KillFeed\\settings.json (engangs-veiviser fyller dem ut)
  * hovedbok (ledger.json): hvilke opptak som er klippet, hvilke klipp som finnes og hva de er
  * klokketid-dedup: samme kill fra OBS-replay + Aitum-backtrack -> ett klipp
  * utvalg: multikill/vehicle -> Publiser\\, resten -> Andre\\, reserve hvis en økt ikke gir noe
  * montasje: kronologisk 16:9-sammendrag (min–maks minutter) fra vanlige opptak, rene kutt,
    bygget av treffene som allerede ligger i -auto.json (ingen ny OCR)
  * rydding (valgfritt) av Andre\\ etter N dager – aldri brukerens egne opptak

Ingen opplasting her. Brukeren publiserer fra synkmappa (YouTube-appen på telefonen).
"""
import os, sys, re, json, glob, time, shutil, tempfile, subprocess, datetime

APP = "KillFeed"
VERSION = "0.5.2-alpha"
CF = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# ------------------------------------------------------------------ stier
def appdata_dir():
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    d = os.path.join(base, APP)
    os.makedirs(d, exist_ok=True)
    return d

def work_dir():
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    d = os.path.join(base, APP, "work")
    os.makedirs(d, exist_ok=True)
    return d

SETTINGS = os.path.join(appdata_dir(), "settings.json")
LEDGER = os.path.join(appdata_dir(), "ledger.json")
LOGFILE = os.path.join(appdata_dir(), "killfeed.log")
REPORTS = os.path.join(appdata_dir(), "reports")
os.makedirs(REPORTS, exist_ok=True)

def clean_work():
    """Tøm arbeidsmappa (halvferdige klipp/rapporter). Kalles ved avslutning og ved start."""
    n = 0
    for f in glob.glob(os.path.join(work_dir(), "*")):
        try: os.remove(f); n += 1
        except OSError: pass
    return n

def exe_dir():
    return os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))

# ------------------------------------------------------------------ logg
_log_hooks = []
def add_log_hook(fn): _log_hooks.append(fn)
def log(msg):
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    try:
        with open(LOGFILE, "a", encoding="utf-8") as f: f.write(line + "\n")
    except Exception: pass
    for h in list(_log_hooks):
        try: h(msg)
        except Exception: pass

# ------------------------------------------------------------------ json
def jload(p, default):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except Exception: return default

def jsave(p, obj):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(obj, f, indent=1, ensure_ascii=False)
    os.replace(tmp, p)

# ------------------------------------------------------------------ innstillinger
DEFAULTS = {
    "input_dir": "",                 # der OBS / Aitum / Instant Replay legger opptak
    "extra_input_dirs": [],          # flere opptaksmapper (f.eks. både backtracks og hele opptak)
    "vertical_dir": "",              # valgfri: mappe med ferdig 9:16-opptak (Aitum Vertical o.l.)
    "prefer_vertical": True,         # samme kill i 9:16 og 16:9 -> behold 9:16 som short (ferdig formatert)
    "output_dir": "",                # synkmappe: får Publish\\, Other\\, Recaps\\
    "style": "center",               # 9:16-stil for 16:9-opptak: center | blur
    "autostart": True,               # snarvei i Startup-mappa
    "watch_interval_s": 60,          # hvor ofte opptaksmappa sjekkes
    "min_file_age_s": 120,           # ikke rør filer som fortsatt skrives
    "pause_while_game_running": True,# ikke OCR mens spillet kjører (CPU)
    "game_process_hint": "wardogs",   # flere gaar an: "wardogs, cs2, premiere" - komma mellom  # delstreng i prosessnavn
    "obs_autorecord": False,         # start OBS-opptaket naar spillet starter, stopp det naar spillet lukkes (OBS WebSocket)
    "obs_extra_outputs": ["Vertical Record"],   # Aitum-utganger som startes/stoppes sammen med opptaket (bare med vertical_dir)
    "shorts": {"fps": 2, "pre": 8, "post": 3, "gap": 12, "min": 15, "max": 30,   # analysis 17.09: viewers watch ~17-23 s whatever the length -> keep shorts short
               "min_kills": 2, "min_vehicles": 1, "fallback_single_when_empty": True,
               # Hva som faar lov til aa havne i Publish. Tetthet, ikke antall: tre spredte
               # enkeltkills er ikke en short, et dobbelkill er det.
               "publish": {"double_s": 3,          # to hendelser innenfor saa mange sekunder = dobbelkill
                           "pace_s": 5,            # ... eller et tempo paa ett kill hvert N sekund
                           "pace_need": 3,         # ... holdt over saa mange hendelser (3 innen 10 s)
                           "vehicle_qualifies": False},   # True: et enslig kjoeretoey-kill slipper gjennom alene
               "lonely_gap_s": 15},   # hopp over klipp med ett ensomt kill og ingenting innen N sek (0 = av)
    "dedup_seconds": 5,
    "make_shorts": True,             # lag shorts i det hele tatt (recap-only er mulig)
    "montage": {"enabled": True, "auto": True, "min_minutes": 5, "max_minutes": 10, "pre": 5, "post": 2, "gap": 6,
                "clip_min": 6, "clip_max": 30, "min_kills": 1, "count_vehicles": True, "lookback_days": 14,
                "resolution": "1080p", "label": "recap", "title_prefix": "WARDOGS Daily Recap"},
    "cleanup": {"andre_days": 0,                 # 0 = aldri slett noe i Other\\ (alfa-standard)
                "delete_source_after_clip": False,  # slett gamle opptak naar det trengs plass (se under)
                # Kompromiss mellom tid og plass. Opptak beholdes til de til sammen er over keep_max_gb,
                # eldste foerst - men aldri yngre enn keep_min_days, saa du rekker aa se gjennom klippene
                # og vi rekker aa klippe om hvis noe var galt. Disken vinner over tiden: blir det mindre
                # enn min_free_gb ledig, slettes ogsaa nyere opptak (fortsatt eldste foerst).
                "keep_max_gb": 500,                 # 0 = ingen grense, slett bare naar disken blir full
                "min_free_gb": 100,
                "keep_min_days": 7,                 # en uke: tid til aa se gjennom en hel oekt, ogsaa etter en uke borte
                "keep_source_for_recap": True,      # ... men vent til killene er brukt i en recap
                "recap_bank": True},                # ... eller: ta vare paa recap-bitene, saa trengs ikke opptaket
    # Hvilke logiske CPU-er klippingen faar bruke. Tom streng = alle, som er riktig for de fleste:
    # ffmpeg og tesseract kjoerer alt under normal prioritet, saa de viker for spill og andre
    # programmer av seg selv, og med alle kjerner blir de fortere ferdige naar PC-en staar stille.
    # Paa en hybrid-CPU (Intel 12. gen og nyere) kan det likevel vaere verdt aa legge klippingen paa
    # E-kjernene: "16-31" eller "8,9,10,11". Da staar P-kjernene fritt for spillet.
    "cpu": {"worker_cores": "",      # "" = alle. "16-31" legger klippingen paa E-kjernene.
            "workers": 0,            # 0 = halvparten av de logiske CPU-ene. Var alle, og det kostet ~40 fps.
            "hwaccel": ""},          # "cuda" = dekod opptaket paa GPU. Test paa ett opptak foerst.
    "clip_browser": True,            # skriv clips.html i utmappa (bla gjennom klippene i nettleseren)
    "notify": True,
    "discord_invite": "https://discord.gg/YSRt9t7gq",   # KillFeed-serveren: #feedback, #showcase, #setup-help
    "update_url": "https://github.com/kristofferlending/killfeed/releases",   # "Check for updates" i Advanced
    "setup_done": False,
}

def _merge(d, s):
    out = dict(d)
    for k, v in s.items():
        out[k] = _merge(d[k], v) if isinstance(v, dict) and isinstance(d.get(k), dict) else v
    return out

def load_settings():
    s = _merge(DEFAULTS, jload(SETTINGS, {}))
    if not s.get("setup_done"):
        # gammel alfa lagret innstillinger ved siden av exe-en – ta dem med
        old = jload(os.path.join(exe_dir(), "killfeed_settings.json"), {})
        if old:
            s["input_dir"] = s["input_dir"] or old.get("input_dir", "")
            s["output_dir"] = s["output_dir"] or old.get("output_dir", "")
            s["style"] = old.get("style", s["style"])
    return s

def save_settings(s):
    jsave(SETTINGS, s)

def guess_input_dir():
    home = os.path.expanduser("~")
    cands = [os.path.join(home, "Videos", "Wardogs"), os.path.join(home, "Videos", "WARDOGS"),
             os.path.join(home, "Videos", "WARDOGS"), os.path.join(home, "Videos", "NVIDIA", "WARDOGS"),
             os.path.join(home, "Videos", "Medal", "WARDOGS"), os.path.join(home, "Videos", "Captures"), os.path.join(home, "Videos")]
    for c in cands:
        if os.path.isdir(c) and source_files([c]): return c
    return os.path.join(home, "Videos")

def guess_output_dir():
    home = os.path.expanduser("~")
    for c in ["OneDrive", "Google Drive", "iCloudDrive", "Dropbox"]:
        p = os.path.join(home, c)
        if os.path.isdir(p): return os.path.join(p, APP)
    w = os.path.join(home, "Videos", "Wardogs")
    return os.path.join(w if os.path.isdir(w) else os.path.join(home, "Videos"), APP)

# ------------------------------------------------------------------ første-kjøring-sjekk
def _write_check(out, tries=5, wait=0.4):
    """Kan vi skrive i mappa? Returnerer None (ok) eller feiltekst.
    Eget filnavn per kjøring, og selve skrivingen er beviset. Windows Defender/indeksering
    kan holde en helt ny fil åpen et øyeblikk (WinError 32) – da prøver vi å slette igjen,
    og klarer vi det ikke, blir fila liggende til neste sjekk i stedet for å stoppe klippingen."""
    import time, glob
    try:
        os.makedirs(out, exist_ok=True)
    except Exception as e:
        return str(e)
    for old in glob.glob(os.path.join(out, ".killfeed-write-test*")):   # rester fra før
        try: os.remove(old)
        except Exception: pass
    t = os.path.join(out, f".killfeed-write-test-{os.getpid()}-{int(time.time()*1000)}")
    last = None
    for i in range(tries):
        try:
            with open(t, "w") as f: f.write("ok")
            break
        except PermissionError as e:          # låst av noe annet: vent litt og prøv igjen
            last = e; time.sleep(wait)
        except Exception as e:
            return str(e)
    else:
        return str(last)
    for i in range(tries):
        try: os.remove(t); break
        except FileNotFoundError: break
        except Exception: time.sleep(wait)
    return None

def preflight(s, killclip):
    """Returnerer liste med problemer i klartekst (tom = alt ok)."""
    probs = []
    for exe, what in ((getattr(killclip, "FFMPEG", ""), "ffmpeg"), (getattr(killclip, "FFPROBE", ""), "ffprobe"), (getattr(killclip, "TESS", ""), "Tesseract")):
        if not exe or (os.sep in str(exe) and not os.path.exists(exe)):
            probs.append(f"{what} was not found. The built exe bundles it – please download KillFeed again. (Running from source: see dev-run.cmd.)")
    if not s.get("input_dir") or not os.path.isdir(s["input_dir"]):
        probs.append(f"Recordings folder does not exist: {s.get('input_dir')}. Pick the right folder under Settings.")
    out = s.get("output_dir") or ""
    err = _write_check(out)
    if err:
        probs.append(f"Cannot write to the output folder {out}: {err}. Pick another folder under Settings.")
    try:
        free = shutil.disk_usage(out if os.path.isdir(out) else os.path.expanduser("~")).free
        if free < 5 * 1024**3: probs.append(f"Low disk space: {free/1024**3:.1f} GB free. KillFeed needs at least 5 GB for clips and work files.")
    except Exception: pass
    return probs

def rotate_logs(max_bytes=5_000_000, report_days=60):
    """Hold loggen under max_bytes (beholder siste halvdel) og fjern rapporter eldre enn report_days."""
    try:
        if os.path.exists(LOGFILE) and os.path.getsize(LOGFILE) > max_bytes:
            with open(LOGFILE, "rb") as f: f.seek(-max_bytes // 2, 2); tail = f.read()
            with open(LOGFILE, "wb") as f: f.write(b"... (log rotated)\n" + tail)
    except Exception: pass
    cutoff = time.time() - report_days * 86400
    for rep in glob.glob(os.path.join(REPORTS, "*.json")):
        try:
            if os.path.getmtime(rep) < cutoff: os.remove(rep)
        except OSError: pass

# ------------------------------------------------------------------ hovedbok
def load_ledger():
    L = jload(LEDGER, {})
    L.setdefault("processed", {})   # kildefil -> {clips, at} | {error, at}
    L.setdefault("clips", {})       # klippnavn -> {status: publiser|andre|duplicate, abs_events, score, kills, vehicles, source, at, path}
    L.setdefault("montages", [])    # [{file, at, from, to, kills, vehicles, seconds, used: [abs_events...]}]
    L.setdefault("sizes", {})       # kildefil -> størrelse ved forrige skann (stabil-sjekk)
    return L

def save_ledger(L): jsave(LEDGER, L)

# ------------------------------------------------------------------ verktøy
def game_running(hint):
    """Kjoerer noe vi skal holde oss unna? hint kan vaere flere navn med komma mellom:
    "wardogs, cs2, helldivers" - saa KillFeed kan sove for alt som tar maskinen, ikke bare WARDOGS."""
    if os.name != "nt" or not hint: return False
    names = [x.strip().lower() for x in str(hint).replace(";", ",").split(",") if x.strip()]
    if not names: return False
    try:
        r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=CF, timeout=10)
        out = (r.stdout or "").lower()
        return any(n in out for n in names)
    except Exception:
        # Ukjent er IKKE det samme som "spillet er lukket". En tasklist som henger under tung last
        # ville ellers sett ut som at spillet nettopp ble avsluttet - og da vaakner KillFeed midt i
        # en runde. None = vet ikke; kallerne behandler det som "kan fortsatt kjoere".
        return None

# ------------------------------------------------------------------ OBS: opptaket foelger spillet
# Fra 17. til 28.12.2026 kjoerte WARDOGS rundt ti timer uten at et eneste minutt ble tatt opp: OBS sto
# paa hele tiden, men opptaket startes for haand, og ingen husket det. KillFeed ser alt naar spillet
# starter og lukkes (vakta under), saa den kan like gjerne trykke paa opptaksknappen. Det gaar gjennom
# OBS sin egen WebSocket-server (innebygd i OBS 28+), med passordet OBS selv har lagret paa denne PC-en.
# Ingen ekstra pakke i exe-en: klienten er skrevet med standardbiblioteket.

def obs_ws_config_path():
    return os.path.join(os.environ.get("APPDATA", ""), "obs-studio", "plugin_config", "obs-websocket", "config.json")

def obs_ws_settings(path=None):
    """(server_enabled, port, password) fra OBS sin egen WebSocket-konfig, eller None uten OBS."""
    try:
        with open(path or obs_ws_config_path(), encoding="utf-8") as f: c = json.load(f)
    except Exception:
        return None
    pw = (c.get("server_password") or "") if c.get("auth_required", True) else ""
    return bool(c.get("server_enabled")), int(c.get("server_port") or 4455), pw

class ObsWS:
    """Minste mulige obs-websocket-5-klient: koble til, logge inn, sende foresporsler."""
    def __init__(self, port=4455, password="", host="127.0.0.1", timeout=4.0):
        import socket, base64, hashlib
        self._b64, self._sha = base64, hashlib
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                           f"Sec-WebSocket-Protocol: obswebsocket.json\r\n\r\n").encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            ch = self.sock.recv(4096)
            if not ch: raise ConnectionError("OBS closed the connection during the handshake")
            resp += ch
        head, self._buf = resp.split(b"\r\n\r\n", 1)
        want = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        if b" 101 " not in head.split(b"\r\n")[0] + b" " or want not in head:
            raise ConnectionError("OBS did not accept the WebSocket connection")
        hello = self._recv()
        if hello.get("op") != 0: raise ConnectionError("OBS did not say hello")
        ident = {"rpcVersion": 1, "eventSubscriptions": 0}
        auth = (hello.get("d") or {}).get("authentication")
        if auth:
            if not password: raise PermissionError("OBS asks for a password, but none is saved in its WebSocket settings")
            secret = base64.b64encode(hashlib.sha256((password + auth["salt"]).encode()).digest()).decode()
            ident["authentication"] = base64.b64encode(hashlib.sha256((secret + auth["challenge"]).encode()).digest()).decode()
        self._send({"op": 1, "d": ident})
        try:
            ok = self._recv()
        except ConnectionError as e:
            raise PermissionError(f"OBS refused the login ({e})")
        if ok.get("op") != 2: raise PermissionError("OBS refused the login")
        self._n = 0

    def _raw_send(self, opcode, payload):
        n = len(payload); hdr = bytes([0x80 | opcode])
        if n < 126: hdr += bytes([0x80 | n])
        elif n < 65536: hdr += bytes([0x80 | 126]) + n.to_bytes(2, "big")
        else: hdr += bytes([0x80 | 127]) + n.to_bytes(8, "big")
        mask = os.urandom(4)
        self.sock.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _send(self, obj): self._raw_send(1, json.dumps(obj).encode())

    def _read(self, n):
        while len(self._buf) < n:
            ch = self.sock.recv(65536)
            if not ch: raise ConnectionError("OBS closed the connection")
            self._buf += ch
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _recv(self):
        msg = b""
        while True:
            b0, b1 = self._read(2)
            op, n = b0 & 0x0F, b1 & 0x7F
            if n == 126: n = int.from_bytes(self._read(2), "big")
            elif n == 127: n = int.from_bytes(self._read(8), "big")
            mask = self._read(4) if b1 & 0x80 else None
            data = self._read(n)
            if mask: data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if op == 8:
                code = int.from_bytes(data[:2], "big") if len(data) >= 2 else 0
                raise ConnectionError(f"OBS closed the connection, code {code} {data[2:].decode('utf-8', 'replace')}".strip())
            if op == 9: self._raw_send(10, data); continue
            if op == 10: continue
            msg += data
            if b0 & 0x80: return json.loads(msg.decode("utf-8"))

    def request(self, rtype, data=None):
        self._n += 1; rid = f"kf{self._n}"
        self._send({"op": 6, "d": {"requestType": rtype, "requestId": rid, "requestData": data or {}}})
        while True:
            m = self._recv()
            if m.get("op") == 7 and (m.get("d") or {}).get("requestId") == rid:
                d = m["d"]; st = d.get("requestStatus") or {}
                if not st.get("result"):
                    raise RuntimeError(f"OBS said no to {rtype}: {st.get('comment') or st.get('code')}")
                return d.get("responseData") or {}

    def close(self):
        try: self._raw_send(8, (1000).to_bytes(2, "big"))
        except Exception: pass
        try: self.sock.close()
        except Exception: pass

def obs_exe():
    for base in (os.environ.get("ProgramFiles") or r"C:\Program Files", os.environ.get("ProgramFiles(x86)") or ""):
        p = os.path.join(base, "obs-studio", "bin", "64bit", "obs64.exe")
        if base and os.path.exists(p): return p
    return None

def _obs_launch(exe):
    # OBS maa startes fra sin egen mappe, ellers finner den ikke locale-filene sine
    subprocess.Popen([exe, "--startrecording", "--minimize-to-tray", "--disable-shutdown-check"],
                     cwd=os.path.dirname(exe), creationflags=CF)

OBS_OFF_HINT = ("OBS's WebSocket server is off, so KillFeed cannot start the recording. Turn it on once in OBS: "
                "Tools → WebSocket Server Settings → Enable WebSocket server. KillFeed uses the password OBS saves there.")

def obs_extra_outputs(s):
    """Vertikalopptaket i Aitum Stream Suite er en egen utgang som IKKE starter med hovedopptaket
    (testet 29.12.2026: Start Recording i OBS ga ingen fil i short-format). Navnene startes derfor
    for seg, men bare naar KillFeed er satt opp med en mappe for vertikalopptak."""
    if not s.get("vertical_dir"): return []
    return [n for n in (s.get("obs_extra_outputs") or ["Vertical Record"]) if n]

def _obs_vendor(ws, action, names, log):
    """Start/stopp Aitum-utganger ved navn gjennom Aitum Stream Suite sin WebSocket-utvidelse."""
    ok = []
    for n in names:
        try:
            ws.request("CallVendorRequest", {"vendorName": "aitum-stream-suite", "requestType": f"{action}_output",
                                             "requestData": {"name": n}})
            ok.append(n)
        except Exception as e:
            log(f"OBS: could not {action} the Aitum output \u201c{n}\u201d ({e}). "
                f"{'Start' if action == 'start' else 'Stop'} it in Aitum's output dock.")
    return ok

def _newest_after(folder, t0):
    try:
        fs = [os.path.join(folder, f) for f in os.listdir(folder)]
        fs = [f for f in fs if os.path.isfile(f) and os.path.getmtime(f) >= t0 - 5]
        return max(fs, key=os.path.getmtime) if fs else None
    except OSError:
        return None

def obs_on_game(s, game_on, st, log, connect=None, settings=None, running=None, launch=None, exe=None, wait=None,
                check_after=20):
    """Kalles av spillvakta: game_on True naar spillet kjoerer, False naar det er lukket (etter to nei paa rad).

    st er en dict vakta holder paa mellom kallene. Ett forsoek per spilloekt. Stopper bare opptak
    KillFeed selv startet: har du startet det selv, er det ditt. Resten er avhengigheter tester kan bytte ut.
    """
    if not s.get("obs_autorecord"): return None
    connect = connect or (lambda port, pw: ObsWS(port, pw))
    settings = settings or obs_ws_settings
    running = running or (lambda: bool(game_running("obs64.exe")))
    launch = launch or _obs_launch
    exe = exe if exe is not None else obs_exe()
    wait = wait or time.sleep
    extra = obs_extra_outputs(s)

    def connected(port, pw, tries=1):
        last = None
        for k in range(tries):
            try: return connect(port, pw)
            except Exception as e:
                last = e
                if k < tries - 1: wait(5)
        raise last

    if game_on:
        if st.get("handled"): return None
        st["handled"] = True
        cfg = settings()
        if cfg is None:
            log("OBS: could not find OBS on this PC, so the recording was not started."); return "no-obs"
        enabled, port, pw = cfg
        if not enabled:
            log("Game started. " + OBS_OFF_HINT); return "ws-off"
        t0 = time.time()
        result = "started"
        if not running():
            if not exe:
                log("Game started, but OBS is not running and KillFeed could not find obs64.exe to start it."); return "no-exe"
            launch(exe)
            st["started"] = True; result = "launched"
            log("Game started - OBS was not running, so KillFeed started it with the recording on.")
            if not extra: return result
            try: ws = connected(port, pw, tries=8)       # nystartet OBS bruker litt tid paa WebSocket
            except Exception as e:
                log(f"OBS started, but KillFeed could not reach it to start the vertical recording: {e}"); return result
        else:
            try:
                ws = connected(port, pw)
                if ws.request("GetRecordStatus").get("outputActive"):
                    ws.close()
                    log("Game started - OBS is already recording, so KillFeed leaves it alone."); return "already"
                ws.request("StartRecord")
            except Exception as e:
                log(f"Game started, but KillFeed could not start the OBS recording: {e}"); return "error"
            st["started"] = True
            log("Game started - KillFeed started the OBS recording.")
        try:
            st["extra"] = _obs_vendor(ws, "start", extra, log)
        finally:
            ws.close()
        # Ikke ta det for gitt: se etter at en ny fil faktisk dukker opp i mappa for vertikalopptak.
        if st.get("extra") and check_after:
            wait(check_after)
            f = _newest_after(s["vertical_dir"], t0)
            log(f"Vertical recording is running: {os.path.basename(f)}" if f else
                f"No vertical recording appeared in {s['vertical_dir']} - check Aitum's output dock.")
        return result
    # spillet er lukket
    if not st.get("handled"): return None
    started, extra_on = st.get("started"), st.get("extra") or []
    st.clear()
    if not started: return None
    cfg = settings()
    if not cfg or not cfg[0]: return None
    try:
        ws = connected(cfg[1], cfg[2], tries=6)
    except Exception as e:
        log(f"Game closed, but KillFeed could not stop the OBS recording: {e}. Stop it in OBS yourself."); return "error"
    try:
        if extra_on: _obs_vendor(ws, "stop", extra_on, log)
        if ws.request("GetRecordStatus").get("outputActive"):
            ws.request("StopRecord")
            log("Game closed - KillFeed stopped the OBS recording it started.")
            return "stopped"
        return "not-recording"
    except Exception as e:
        log(f"Game closed, but KillFeed could not stop the OBS recording: {e}. Stop it in OBS yourself."); return "error"
    finally:
        ws.close()

def should_hold_for_game(s, busy, game_on, already_held=False):
    """Skal en kjoering som ALLEREDE er i gang stoppe fordi spillet er startet?

    Ligger her, og ikke inne i GUI-klassen, nettopp fordi den hoerte hjemme i GUI-et foer og derfor
    aldri ble testet. pause_while_game_running satt bare i vaktloekka, som avgjoer om en NY kjoering
    skal starte - saa en kjoering som var i gang klippet videre gjennom hele spilleoekta. Alt som kan
    svare paa et sporsmaal med ja eller nei skal ligge et sted en test kommer til."""
    if not s.get("pause_while_game_running", True): return False
    return bool(game_on) and bool(busy) and not already_held

_CLIP_RE = re.compile(r"-auto\d\d-\d", re.I)
def source_files(dirs, skip_dir=None, depth=2):
    """Opptak i mappene og undermapper (2 nivaa). Hopper over utmappa og ferdige KillFeed-klipp,
    saa brukeren kan peke paa Videos\\ eller Videos\\Wardogs\\ og la den finne alt selv."""
    out = []; skip = os.path.normcase(os.path.abspath(skip_dir)) if skip_dir else None
    for d in dirs:
        if not d or not os.path.isdir(d): continue
        base_depth = os.path.abspath(d).rstrip(os.sep).count(os.sep)
        for root, subdirs, files in os.walk(d):
            r = os.path.normcase(os.path.abspath(root))
            if skip and (r == skip or r.startswith(skip + os.sep)):
                subdirs[:] = []; continue
            if root.count(os.sep) - base_depth >= depth: subdirs[:] = []
            subdirs[:] = [x for x in subdirs if not x.startswith(".") and x.lower() not in ("publish", "other", "recaps", "clips", "schedules", "publiser", "andre", "montasje", "gamle-uten-dedup")]
            for f in files:
                if f.lower().endswith((".mkv", ".mp4", ".mov")) and not _CLIP_RE.search(f):
                    out.append(os.path.join(root, f))
    return sorted(set(out), key=os.path.getmtime)

def src_key(path):
    """The ledger key for a recording. Full path, not the file name: OBS and Aitum Vertical use the same
    naming scheme, so "2026-09-28 20-15-01.mkv" routinely exists in both the full-format and the vertical
    folder. Keyed by name they collapse into one entry - the second is never clipped, and the cleanup
    would look up the wrong entry and delete a recording it never processed."""
    return os.path.normcase(os.path.abspath(path))

def ready_sources(s, L):
    """Kildefiler som er nye, gamle nok og har stabil størrelse siden forrige skann."""
    files = source_files([s["input_dir"], s.get("vertical_dir") or ""] + list(s.get("extra_input_dirs") or []), skip_dir=s.get("output_dir"))
    now = time.time(); ready = []; sizes = L.setdefault("sizes", {})
    for f in files:
        b = os.path.basename(f)
        # b is the old key shape - honoured so an existing ledger is not re-clipped from scratch
        ent = L["processed"].get(src_key(f)) or L["processed"].get(b) or L["processed"].get(f)
        # Et opptak som feilet i en eldre versjon, faar ett nytt forsoek med denne: feilen kan vaere
        # rettet. 25.11.2026 laa 6,8 timer uklippet i en maaned fordi feilen ble husket for alltid.
        if ent is not None and not (ent.get("error") and ent.get("build") != VERSION): continue
        try:
            st = os.stat(f)
        except OSError: continue
        if now - st.st_mtime < s["min_file_age_s"]: sizes[b] = st.st_size; continue
        if sizes.get(b) not in (None, st.st_size):
            sizes[b] = st.st_size; continue           # vokser fortsatt
        sizes[b] = st.st_size
        ready.append(f)
    return ready

def _same(ea, eb, tol):
    return any(abs(x - y) <= tol for x in ea for y in eb)

def _basename_noext(p): return os.path.splitext(os.path.basename(p))[0]

# ------------------------------------------------------------------ shorts: klipp én fil
def process_source(path, s, L, killclip, log=log, stop=None):
    """Kjør killclip på én kildefil, flytt klippene til Publiser/Andre etter dedup og regler.
    Returnerer liste over (navn, status)."""
    sh = s["shorts"]; wd = work_dir()
    for junk in glob.glob(os.path.join(wd, "*")):
        try: os.remove(junk)
        except OSError: pass
    t0 = time.time()
    try:
        segs = killclip.process(path, wd, fps=sh["fps"], pre=sh["pre"], post=sh["post"], gap=sh["gap"],
                                mn=sh["min"], mx=sh["max"], style=s.get("style", "center"),
                                lonely_gap=sh.get("lonely_gap_s", 0) or 0, log=log)
    except Exception as e:
        if stop and stop():                       # aborted by the user: not an error, leave the file for next time
            log(f"  Aborted {os.path.basename(path)} – will be clipped next time."); return []
        msg = str(e)
        if "CalledProcessError" in type(e).__name__ or "ffmpeg" in msg.lower():
            hint = "ffmpeg could not read the file – is the recording finished writing, or damaged? Try playing it."
        elif "tesseract" in msg.lower():
            hint = "Tesseract (text reading) failed – the built exe bundles it; please download KillFeed again."
        elif "No space left" in msg or "ENOSPC" in msg:
            hint = "The disk is full."
        else:
            hint = msg[:160]
        L["processed"][src_key(path)] = {"file": os.path.basename(path), "error": hint, "build": VERSION,
                                         "at": datetime.datetime.now().isoformat()}
        save_ledger(L); log(f"  Skipped {os.path.basename(path)}: {hint}")
        return []
    # rapport (treff + segmenter) tas vare på – montasjen bygger på den
    rep = os.path.join(wd, _basename_noext(path) + "-auto.json")
    if os.path.exists(rep):
        filed = os.path.join(REPORTS, os.path.basename(rep))
        shutil.move(rep, filed)
        # recap-banken: smaa 16:9-biter, saa recapen overlever at opptaket slettes
        if s.get("cleanup", {}).get("recap_bank", True) and s["montage"].get("enabled", True):
            try: bank_segments(s, filed, killclip, log)
            except Exception as e: log(f"  recap bank failed: {e}")
    junk = [x for x in segs if not x.get("kills") and not x.get("vehicles")]       # bare assist/penger: ikke verdt en short
    for seg in junk:
        for ext in (".mp4", ".json", ".txt"):
            try: os.remove(os.path.join(wd, os.path.splitext(seg["file"])[0] + ext))
            except OSError: pass
    if junk: log(f"  {len(junk)} clip(s) without a kill/vehicle dropped (assist only)")
    segs = [x for x in segs if x not in junk]
    if not s.get("make_shorts", True):
        for seg in segs:                                  # recap-only: rapporten er tatt vare paa, selve shortsene kastes
            for ext in (".mp4", ".json", ".txt"):
                try: os.remove(os.path.join(wd, os.path.splitext(seg["file"])[0] + ext))
                except OSError: pass
        segs = []
    results = place_clips(segs, wd, s, L, log, killclip)
    L["processed"][src_key(path)] = {"file": os.path.basename(path), "hits": len(getattr(killclip, "_last_hits", []) or []),
                                     "clips": len(segs), "kept": len([r for r in results if r[1] != "duplicate"]),
                                              "at": datetime.datetime.now().isoformat(), "seconds": round(time.time() - t0)}
    save_ledger(L)
    return results

def enrich_from_reports(seg, killclip, tol):
    """Backtracks (9:16) mangler kill-feed-sonen. Finn avstand/offer i rapporter fra 16:9-opptak
    av samme oyeblikk (klokketid), og oppdater tittel/score."""
    if seg.get("kill_details") or not seg.get("abs_events"): return False
    found = []
    for rep in glob.glob(os.path.join(REPORTS, "*-auto.json")):
        for fe in jload(rep, {}).get("feed", []):
            if any(abs(fe["abs"] - e) <= tol for e in seg["abs_events"]) and fe not in found:
                found.append(fe)
    if not found: return False
    seg["kill_details"] = found; seg["max_dist_m"] = max(x["dist_m"] for x in found)
    seg["score"] = seg.get("score", 0) + seg["max_dist_m"] // 100
    seg["title"] = killclip.auto_title(seg.get("solo_kills", seg.get("kills", 0)), 0, seg.get("vehicles", 0), seg.get("money", 0), None, seg["max_dist_m"])
    return True

def _merge_into_kept(kept, seg, killclip, log=log):
    """A duplicate carries information the kept clip may lack (the 16:9 sees the kill feed and often the vehicle
    text that the 9:16 crop misses). Take the richer counts, distance and victims, and rewrite the kept title/.txt."""
    if not kept or not killclip: return False
    changed = False
    for k in ("kills", "vehicles", "money", "max_dist_m"):
        if seg.get(k, 0) > kept.get(k, 0): kept[k] = seg[k]; changed = True
    vic = [x["victim"] for x in seg.get("kill_details", []) if x.get("victim")]
    if vic and len(vic) > len(kept.get("victims") or []): kept["victims"] = vic; changed = True
    if not changed: return False
    kept["title"] = killclip.auto_title(kept.get("solo_kills", kept.get("kills", 0)), 0, kept.get("vehicles", 0), kept.get("money", 0), None, kept.get("max_dist_m", 0))
    kept["score"] = killclip.clip_score(killclip.solo_kills_of(kept), kept.get("vehicles", 0), kept.get("max_dist_m", 0), kept.get("len", 0))
    p = kept.get("path", "")
    if p:
        try:
            with open(os.path.splitext(p)[0] + ".txt", "w", encoding="utf-8") as f:
                f.write(kept["title"] + "\n\n" + ", ".join(f"{x} " for x in kept.get("victims", [])).strip() + "\n")
        except OSError: pass
    log(f"  kept clip updated from duplicate: {kept['title']}"); return True

_RULE_MIN = {"multi_or_veh": (2, 1), "all": (1, 1), "multi_only": (2, 99)}

def rule_choice(sh):
    """Hvilket av de tre valgene i oppsettet som faktisk gjelder - lest fra shorts.publish.

    Settings-fanen viste valget ut fra min_kills/min_vehicles, som ingenting leser lenger. Skjermen
    kunne derfor si "Multikill or vehicle destroyed" mens regelen sa nei til kjoeretoey, og et nytt
    valg der ble lagret et sted ingen saa. Naa leser og skriver begge steder samme felt."""
    p = sh.get("publish") or {}
    if float(p.get("double_s", 3.0) or 3.0) >= 8: return "all"
    return "multi_or_veh" if p.get("vehicle_qualifies") else "multi_only"

def apply_rule_choice(sh, choice):
    """Skriv et av de tre valgene inn i regelen som faktisk brukes (shorts.publish)."""
    if choice not in _RULE_MIN: return
    p = sh.setdefault("publish", {})
    sh["min_kills"], sh["min_vehicles"] = _RULE_MIN[choice]      # bare for eldre lesere
    p["vehicle_qualifies"] = (choice == "multi_or_veh")
    if choice == "all": p["double_s"] = 8.0
    elif float(p.get("double_s", 3.0) or 3.0) >= 8: p["double_s"] = 3.0

WRONG_PLACE = "_wrong-place"     # under Other\\ - klipp som ble skaaret ut paa feil sted i opptaket

def _scrambled(rep, fps):
    """Ble tidslinjen i denne rapporten stokket? Gjelder rapporter fra foer 0.5.1 (uten "timeline")
    for opptak med flere enn 99 999 bilder, fra bilde 10 000 og utover."""
    if not rep or rep.get("timeline", 1) >= 2: return None
    f = float(rep.get("fps") or fps or 2)
    if float(rep.get("duration") or 0) * f <= 99999: return None
    return (10000 - 1) / f          # sekunder: alt etter dette fikk feil tidspunkt

def quarantine_scrambled(s, L, killclip, log=log, save=True):
    """Flytt klipp som ble skaaret ut paa feil sted til Other\\_wrong-place\\ og ta dem ut av koen.

    Opptak paa over 13,9 timer (2 fps) fikk stokket tidslinje i alle bygg foer 0.5.1, se killclip.
    Klippene derfra viser et tomt rom eller noe tilfeldig i stedet for killet - de kan ikke rettes,
    for opptakene er slettet. De slettes ikke her heller: de flyttes, saa du kan se dem selv.
    Returnerer antall klipp som ble flyttet."""
    out = s.get("output_dir") or ""
    if not out: return 0
    dest = os.path.join(out, "Other", WRONG_PLACE)
    fps = (s.get("shorts") or {}).get("fps", 2)
    cache, moved = {}, 0
    def report(base):
        if base not in cache:
            cache[base] = jload(os.path.join(REPORTS, base + "-auto.json"), None)
        return cache[base]
    def move(path):
        if not path: return path
        if not os.path.exists(path):                      # nattjobben kan ha flyttet den allerede
            there = os.path.join(dest, os.path.basename(path))
            return there if os.path.exists(there) else path
        os.makedirs(dest, exist_ok=True)
        new = os.path.join(dest, os.path.basename(path))
        shutil.move(path, new)
        t = os.path.splitext(path)[0] + ".txt"
        if os.path.exists(t): shutil.move(t, os.path.splitext(new)[0] + ".txt")
        return new
    for name, c in (L.get("clips") or {}).items():
        if c.get("status") not in ("publiser", "andre"): continue
        m = re.match(r"^(.+)-auto\d+-([\d.]+)-([\d.]+)\.mp4$", name)
        if not m: continue
        limit = _scrambled(report(m.group(1)), fps)
        if limit is None or float(m.group(3)) <= limit: continue
        try:
            c["path"] = move(c.get("path"))
        except OSError as e:
            log(f"  could not move {name}: {e}"); continue
        c["was"] = c.get("status"); c["status"] = "broken"
        c["broken"] = "cut from the wrong place in a recording over 13.9 hours (fixed in 0.5.1)"
        moved += 1
    # recap-banken ble skaaret med samme gale tider
    for base, rep in list(cache.items()):
        limit = _scrambled(rep, fps)
        if limit is None or not rep.get("bank"): continue
        try: t0 = killclip.file_start_epoch(rep.get("input") or base, float(rep["duration"]))
        except Exception: continue
        keep = []
        for seg in rep["bank"]:
            if float(seg.get("abs", 0)) - t0 + float(seg.get("len", 0)) > limit:
                try: move(seg.get("file"))
                except OSError: pass
            else: keep.append(seg)
        if len(keep) != len(rep["bank"]):
            rep["bank"] = keep; jsave(os.path.join(REPORTS, base + "-auto.json"), rep)
    if moved:
        log(f"Moved {moved} clip(s) to Other\\{WRONG_PLACE}\\: they were cut from the wrong place in a "
            f"recording longer than 13.9 hours (a bug fixed in 0.5.1). Nothing was deleted.")
        if save: save_ledger(L)
    return moved

def counts_of(c, killclip):
    """Hva klippet inneholder: DITT svar hvis du har sett det, ellers detektorens telling.

    Ett sted, saa tittelen, poengsummen, koen og opplastingen ikke kan si tre forskjellige ting om
    samme klipp. Returnerer (kills, kjoeretoey, sagt_av_menneske)."""
    t = c.get("truth") or {}
    if t:
        return int(t.get("kills") or 0), int(t.get("vehicles") or 0), True
    return killclip.solo_kills_of(c), int(c.get("vehicles") or 0), False

def qualifies(seg, sh):
    """Skal dette klippet til Publish? Tetthet avgjoer, ikke antall.

    min_kills telte bare hvor mange hendelser klippet hadde, og kunne derfor ikke skille et
    dobbelkill fra tre tilfeldige enkeltkills spredt over halvannet minutt. En short som heter
    "3 kills" skal vise tre kills som hoerer sammen.

    Terskler i settings.json under shorts.publish - double_s, pace_s, pace_need,
    vehicle_qualifies. Maalt paa fire opptak slipper standarden gjennom rundt 3 klipp per opptak,
    og alle er ekte dobbelkills."""
    import killclip
    p = sh.get("publish") or {}
    # Ett oeyeblikk = en hendelse: et okkupert kjoeretoey fyrer kill og kjoeretoey i samme sekund,
    # og ligger derfor som samme tidspunkt to ganger i abs_events.
    ev = sorted(set(seg.get("abs_events") or []))
    ok, _tight, why = killclip.worth_posting(ev, p.get("double_s", 3.0),
                                             p.get("pace_s", 5.0), p.get("pace_need", 3))
    need = int(p.get("pace_need", 3))
    t = seg.get("truth") or {}
    if t:
        # Du har sett klippet. Da gjelder ditt tall, ogsaa naar det gjoer klippet daarligere enn
        # detektoren trodde: sier du ett kill, har tetthetsmaalingen maalt et banner som ikke var
        # to kills, og da er "dobbel" en innbilt dobbel.
        k, v = int(t.get("kills") or 0), int(t.get("vehicles") or 0)
        if k >= need: return True                       # en kjede du har sett med egne oeyne
        if k >= 2 and why == "double": return True      # to kills, og detektoren saa dem tett
        if p.get("vehicle_qualifies", False) and v >= 1: return True
        return False
    if ok: return True
    if p.get("vehicle_qualifies", False) and seg.get("vehicles", 0) >= 1: return True
    return False


# ---------------------------------------------------------------- clip browser
API_BASE = ""      # the app sets this to http://127.0.0.1:<port> while its clip server is running
THUMB_DIR = "thumbs"          # inside the output folder; cached, cheap to rebuild
CLIP_PAGE = "clips.html"

def _thumb_for(path, dst, killclip, log=log, cache_only=False):
    """One frame from a third of the way into the clip, 320 px wide. Cached: made once per clip.

    cache_only returns what is already on disk and makes nothing new. Each thumbnail is an ffmpeg call,
    and while a clipping run is going those calls queue behind it - measured at about four seconds each
    instead of a fraction of one. With a few hundred clips that turns opening the browser into a
    twenty-minute wait, so during a run we show the page immediately with the pictures we have."""
    if os.path.exists(dst) and os.path.getmtime(dst) >= os.path.getmtime(path): return True
    if cache_only: return False
    try:
        dur = killclip.duration(path)
    except Exception:
        dur = 6.0
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        subprocess.run([killclip.FFMPEG, "-v", "error", "-y", "-ss", str(round(dur / 3.0, 2)), "-i", path,
                        "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "7", dst],
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True)
        return os.path.exists(dst)
    except Exception as e:
        log(f"  no thumbnail for {os.path.basename(path)}: {e}"); return False

def clip_page_path(s):
    return os.path.join(s["output_dir"], CLIP_PAGE)

def set_truth(L, name, kills=None, vehicles=None, confirm=None):
    """Hva som FAKTISK skjedde i klippet, sagt av et menneske som har sett det.

    Hele terskeldiskusjonen har vaert gjetning fordi ingen har verifisert hva som skjer i klippene.
    Med fasit kan treffsikkerheten maales i stedet for resonneres fram: hvor ofte teller detektoren
    riktig, og hvilke klipp bommer den paa. Det er ogsaa det eneste som kan si om en terskel er for
    streng eller for slapp.

    Tre tilstander per klipp, og forskjellen mellom dem er poenget:
      ingen        - ikke sett paa enda
      confirm      - sett, og detektoren har rett (lagres, saa "ikke sett" og "riktig" ikke blandes)
      kills/veh    - sett, og det riktige tallet er dette

    Returnerer True hvis klippet finnes."""
    c = L.get("clips", {}).get(name)
    if c is None: return False
    if confirm:
        c["truth"] = {"kills": int(c.get("solo_kills") if c.get("solo_kills") is not None else (c.get("kills") or 0)),
                      "vehicles": int(c.get("vehicles") or 0), "confirmed": True,
                      "at": datetime.datetime.now().isoformat(timespec="seconds")}
    elif kills is None and vehicles is None:
        c.pop("truth", None)                                  # angret: tilbake til "ikke sett paa"
    else:
        t = dict(c.get("truth") or {})
        if kills is not None: t["kills"] = max(0, int(kills))
        if vehicles is not None: t["vehicles"] = max(0, int(vehicles))
        t["confirmed"] = False
        t["at"] = datetime.datetime.now().isoformat(timespec="seconds")
        c["truth"] = t
    # Skriv til disk med en gang, som set_rating gjoer. Uten dette laa merkingen bare i minnet og
    # forsvant naar appen ble avsluttet - en time med klipping sett igjennom, borte uten en lyd.
    save_ledger(L)
    return True

def set_rating(L, name, rating):
    """Remember what you thought of a clip: 1 keep, -1 never post, 0 undecided.

    This is the only judgement in the whole pipeline that is not a formula. Measured against the channel,
    no weighting of kills, vehicles, distance or length predicted views, so the score can order the queue
    but cannot pick what is worth posting. You can."""
    c = L.get("clips", {}).get(name)
    if c is None: return False
    r = int(rating or 0)
    if r: c["rating"] = max(-1, min(1, r))
    else: c.pop("rating", None)
    save_ledger(L)
    return True

def write_clip_page(s, L, killclip, log=log, limit=400, make_thumbs=True):
    """Write a self-contained page listing the clips: picture, title, kills, distance, length.
    Thumbnails are embedded in the file, so it still works after syncing to a phone."""
    import base64
    out = s["output_dir"]
    if not out or not os.path.isdir(out): return None
    rows = []; missing = 0
    snapshot = list(L.get("clips", {}).items())     # a run may be adding clips while we read
    items = [(k, v) for k, v in snapshot
             if v.get("status") in ("publiser", "andre") and v.get("path") and os.path.exists(v["path"])]
    items.sort(key=lambda kv: kv[1].get("at", ""), reverse=True)
    for name, c in items[:limit]:
        p = c["path"]
        th = os.path.join(out, THUMB_DIR, os.path.splitext(name)[0] + ".jpg")
        img = ""
        if _thumb_for(p, th, killclip, log, cache_only=not make_thumbs):
            try: img = "data:image/jpeg;base64," + base64.b64encode(open(th, "rb").read()).decode("ascii")
            except OSError: img = ""
        # Title and score are derived from the counts, never read back from the ledger: clips cut by
        # an older build have a stored title that counted an occupied vehicle twice ("2 kills, 2
        # vehicles destroyed" for two vehicle kills). The counts themselves are right, so deriving
        # here shows the truth without re-cutting anything. Same formula as the nightly upload uses.
        solo, veh, _human = counts_of(c, killclip)
        dist = c.get("max_dist_m") or 0
        length = round(float(c.get("len") or 0), 1)
        if c.get("kills") is not None or c.get("truth"):
            title = killclip.auto_title(solo, 0, veh, 0, None, dist)
            score = killclip.clip_score(solo, veh, dist, length)
        else:
            title = c.get("title") or ""
            score = c.get("score") or 0
        if not title:
            t = os.path.splitext(p)[0] + ".txt"
            try: title = open(t, encoding="utf-8").read().split("\n")[0]
            except OSError: title = os.path.splitext(name)[0]
        if not img: missing += 1
        rows.append({"name": name, "title": title, "img": img,
                     "rel": os.path.relpath(p, out).replace("\\", "/"),
                     "kills": solo, "veh": veh,
                     # det detektoren selv kom til, saa kortet kan vise forskjellen mellom hva
                     # maskinen trodde og hva du saa - uten den er de to tallene alltid like
                     "det_kills": killclip.solo_kills_of(c), "det_veh": int(c.get("vehicles") or 0),
                     "dist": dist, "len": length,
                     "score": score, "at": (c.get("at") or "")[:16].replace("T", " "),
                     "rating": int(c.get("rating") or 0), "truth": c.get("truth") or None,
                     "where": "Publish" if c["status"] == "publiser" else "Other"})
    page = _CLIP_PAGE_HTML.replace("__DATA__", json.dumps(rows, ensure_ascii=False)) \
                          .replace("__API__", API_BASE) \
                          .replace("__MADE__", datetime.datetime.now().strftime("%d.%m.%Y %H:%M"))
    dst = clip_page_path(s)
    try:
        tmp = dst + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f: f.write(page)
        os.replace(tmp, dst)
    except OSError as e:
        log(f"Could not write the clip browser: {e}"); return None
    log(f"Clip browser: {len(rows)} clips -> {dst}"
        + (f" ({missing} without a picture yet - they get one when the run is done)" if missing else ""))
    return dst

_CLIP_PAGE_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>KillFeed clips</title>
<style>
:root{--bg:#0f0f10;--panel:#18181b;--field:#232326;--fg:#f2f2f2;--muted:#9a9a9a;--gold:#d4af37;--line:#2a2a2e}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 "Segoe UI",system-ui,-apple-system,sans-serif}
a{color:inherit;text-decoration:none}
.wrap{max-width:1240px;margin:0 auto;padding:0 16px 48px}
header{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;padding:20px 0 6px}
h1{font-size:20px;letter-spacing:.08em;margin:0;font-weight:800}
h1 span{color:var(--gold)}
.made{color:var(--muted);font-size:13px}
.bar{position:sticky;top:0;z-index:5;background:var(--bg);padding:10px 0 12px;border-bottom:1px solid var(--line);display:flex;gap:8px;flex-wrap:wrap;align-items:center}
input[type=search],select{background:var(--field);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font:inherit;min-height:38px}
input[type=search]{flex:1;min-width:180px}
.seg{display:flex;flex-wrap:wrap;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.seg button{background:var(--field);color:var(--muted);border:0;padding:8px 14px;font:inherit;cursor:pointer;min-height:38px}
.seg button[aria-pressed=true]{background:var(--gold);color:#111;font-weight:700}
.count{color:var(--muted);font-size:13px;margin-left:auto}
#resort{background:var(--field);color:var(--gold);border:1px solid var(--gold);border-radius:8px;padding:8px 12px;font:inherit;font-size:13px;cursor:pointer;min-height:38px}
#resort[hidden]{display:none}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px;padding-top:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;overflow:hidden;display:flex;flex-direction:column}
.card.up{border-color:var(--gold)}
.card.down{opacity:.42}
.rate{display:flex;gap:6px}
.rate button[aria-pressed=true]{background:var(--gold);color:#101010;border-color:var(--gold);font-weight:700}
.saved{color:var(--muted);font-size:12px;margin-left:auto;align-self:center}
.saved.bad{color:#e0736d}

.truth{gap:8px;flex-wrap:wrap;align-items:center;border-top:1px solid #2a2a2a;padding-top:8px;margin-top:6px}
.truth .lab{color:#8a8a8a;font-size:12px;flex-basis:100%}
.truth .cnt{display:inline-flex;align-items:center;gap:4px;color:#8a8a8a;font-size:12px}
.truth .cnt b{min-width:1.6em;text-align:center;color:#e8e8e8;font-size:15px}
.truth .cnt b.fix{color:#d8a33a}
.truth .cnt button{flex:0 0 auto;min-width:34px;min-height:34px;padding:0;font-size:17px;line-height:1}
.truth .ok,.truth .undo{flex:0 0 auto;min-height:34px;padding:4px 10px}
.truth .ok.on{border-color:#4a7a4a;color:#8fc98f}
.truth .undo{color:#8a8a8a}
.truth .saved{flex-basis:100%;margin-left:0;min-height:1.4em}
.card a.shot{display:block;position:relative;aspect-ratio:9/16;background:#000}
.card a.shot video{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:0;transition:opacity .12s}
.card a.shot.playing video{opacity:1}
.card a.shot.playing img{opacity:0}
.card a.shot .hint{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);background:rgba(0,0,0,.6);border-radius:999px;padding:6px 12px;font-size:12px;color:#fff;opacity:0;transition:opacity .12s;pointer-events:none}
.card a.shot:hover .hint{opacity:1}
.card a.shot.playing .hint{opacity:0}
.card img{width:100%;height:100%;object-fit:cover;display:block}
.noimg{display:flex;align-items:center;justify-content:center;height:100%;color:var(--muted);font-size:13px}
.tag{position:absolute;top:8px;left:8px;background:rgba(0,0,0,.72);border:1px solid var(--line);border-radius:999px;padding:3px 9px;font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
.tag.pub{border-color:var(--gold);color:var(--gold)}
.len{position:absolute;bottom:8px;right:8px;background:rgba(0,0,0,.72);border-radius:6px;padding:2px 7px;font-size:12px;color:var(--fg)}
.meta{padding:10px 12px 12px;display:flex;flex-direction:column;gap:8px;flex:1}
.t{font-size:14px;line-height:1.35}
.nums{display:flex;gap:10px;flex-wrap:wrap;color:var(--muted);font-size:12.5px;margin-top:auto}
.nums b{color:var(--gold)}
.row{display:flex;gap:8px}
.row button{flex:1;background:var(--field);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:7px;font:inherit;font-size:13px;cursor:pointer;min-height:36px}
.row button:hover{border-color:var(--gold);color:var(--gold)}
.empty{color:var(--muted);padding:40px 0;text-align:center}
.empty p{margin:0 0 14px}
.empty button{background:var(--gold);color:#111;border:0;border-radius:8px;padding:10px 18px;font:inherit;font-weight:700;cursor:pointer;min-height:44px;margin:0 4px}
.empty button.alt{background:var(--field);color:var(--fg);border:1px solid var(--line);font-weight:400}
.empty small{display:block;margin-top:14px;font-size:12px}
/* Fingers need bigger targets than a mouse pointer */
@media(pointer:coarse){
  .row button,.seg button,#resort,input[type=search],select{min-height:44px}
  .truth .cnt button{min-width:44px;min-height:44px}
  .truth .ok,.truth .undo{min-height:44px}
}
@media(max-width:560px){.grid{grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}.t{font-size:13px}}
@media(max-width:480px){.grid{grid-template-columns:1fr}.card a.shot{aspect-ratio:4/5}}
</style>
</head>
<body>
<div class="wrap">
<header><h1>KILL<span>FEED</span> clips</h1><div class="made">built __MADE__</div></header>

<div class="bar">
  <input type="search" id="q" placeholder="Search title or file…" autocomplete="off" aria-label="Search title or file">
  <select id="sort" aria-label="Sort by">
    <option value="kills">Most kills</option>
    <option value="dist">Longest shot</option>
    <option value="score">Best score</option>
    <option value="at">Newest</option>
    <option value="len">Shortest</option>
  </select>
  <div class="seg" id="where">
    <button data-w="Publish" aria-pressed="true">Publish</button>
    <button data-w="Other" aria-pressed="false">Other</button>
    <button data-w="all" aria-pressed="false">All</button>
    <button data-w="up" aria-pressed="false">Marked &#9650;</button>
    <button data-w="down" aria-pressed="false">Marked &#9660;</button>
    <button data-w="new" aria-pressed="false">Not checked</button>
  </div>
  <button id="resort" hidden title="The numbers changed since the list was sorted">Sort again</button>
  <div class="count" id="count"></div>
</div>

<div class="grid" id="grid"></div>
<div class="empty" id="empty" hidden>
  <p id="emptytext">No clips here.</p>
  <button id="clearq" hidden>Clear the search</button><button id="showall" class="alt">Show all clips</button>
</div>
<div class="empty" id="alldone" hidden>
  <p>Every clip has been looked at.</p>
  <button id="showall2">Show all clips</button>
  <small>queue-preview.cmd shows how often the counting was right.</small>
</div>
</div>

<script>
const CLIPS = __DATA__;
const API = "__API__";          // filled in while KillFeed is running; empty in a synced copy of this file
const $ = s => document.querySelector(s);
let where = "Publish";
// Klipp du har tatt i mens du er i denne visningen. De blir liggende der de er - ogsaa om tallene
// eller mappa endrer seg - til du bytter visning, soeker eller trykker "Sort again". Ellers flytter
// eller forsvinner kortet under fingeren, og en kjede paa tre kills krever to trykk paa samme sted.
const touched = new Set();
const lastDid = {};          // klippnavn -> hva den siste rettelsen foerte til, vist paa kortet
const notes = {};            // klippnavn(+":rate") -> {text, bad}: lagrer / feilet, vist paa kortet
const chain = {};            // klippnavn -> siste lagring, saa raske trykk sendes i riktig rekkefoelge
let order = null;            // navnene i rekkefoelgen de vises; null = sorter paa nytt

// Marking a clip writes straight back to KillFeed's ledger, so the nightly job sees it: a clip marked
// down is never uploaded, one marked up goes to the front of the queue.
function jn(x){ return JSON.stringify(x).replace(/"/g, "&quot;"); }
const find = name => CLIPS.find(x => x.name === name);

function post(path, body){
  return fetch(API + path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
    .then(r => { if (!r.ok) throw new Error(r.status); return r.json().catch(() => ({})); });
}

// Svar med en gang: tallet paa kortet flytter seg i samme oyeblikk som du trykker. Lagringen gaar i
// bakgrunnen; feiler den, settes kortet tilbake og sier hvorfor. Bare dette ene kortet tegnes paa nytt.
function sendTruth(name, body, apply){
  const c = find(name);
  if (!API){ notes[name] = {text: "open via Browse clips in the app to save", bad: true}; refresh(name); return; }
  const before = JSON.stringify({truth: c.truth || null, kills: c.kills, veh: c.veh});
  apply();
  if (c.truth){ c.kills = c.truth.kills; c.veh = c.truth.vehicles; }
  else { c.kills = c.det_kills; c.veh = c.det_veh; }
  touched.add(name);
  notes[name] = {text: "saving\u2026", bad: false}; delete lastDid[name];
  refresh(name);
  chain[name] = (chain[name] || Promise.resolve()).then(() => post("/truth", body)).then(out => {
    if (out.did){
      // Kortet skal si hva rettelsen GJORDE, ikke bare at den ble lagret. Tittel og plassering regnes
      // paa PC-en og kommer tilbake i svaret.
      if (out.title) c.title = out.title;
      if (out.where) c.where = out.where;
      if (out.score !== undefined) c.score = out.score;
      if (out.kills !== undefined) c.kills = out.kills;
      if (out.veh !== undefined) c.veh = out.veh;
      lastDid[name] = out.did;
    }
    delete notes[name]; refresh(name);
  }).catch(() => {
    const b = JSON.parse(before);
    if (b.truth) c.truth = b.truth; else delete c.truth;
    c.kills = b.kills; c.veh = b.veh;
    notes[name] = {text: "could not save \u2013 is KillFeed still running?", bad: true}; refresh(name);
  });
}

// Tallene starter paa det detektoren trodde. Foerste trykk gjoer dem til dine.
function bump(name, field, d){
  const c = find(name);
  const cur = c.truth ? c.truth : {kills: c.kills, vehicles: c.veh, confirmed: false};
  const next = Math.max(0, (field === "kills" ? cur.kills : cur.vehicles) + d);
  const body = {name: name, kills: field === "kills" ? next : cur.kills,
                vehicles: field === "vehicles" ? next : cur.vehicles};
  sendTruth(name, body, () => { c.truth = {kills: body.kills, vehicles: body.vehicles, confirmed: false}; });
}
function confirmTruth(name){
  const c = find(name);
  sendTruth(name, {name: name, confirm: true}, () => { c.truth = {kills: c.kills, vehicles: c.veh, confirmed: true}; });
}
function clearTruth(name){
  const c = find(name);
  sendTruth(name, {name: name, clear: true}, () => { delete c.truth; });
}

function rate(name, val){
  const c = find(name), k = name + ":rate";
  if (!API){ notes[k] = {text: "open via Browse clips in the app to save", bad: true}; refresh(name); return; }
  const before = c.rating || 0, next = before === val ? 0 : val;
  c.rating = next; touched.add(name); notes[k] = {text: "saving\u2026", bad: false}; refresh(name);
  chain[k] = (chain[k] || Promise.resolve()).then(() => post("/rate", {name: name, rating: next}))
    .then(() => { delete notes[k]; refresh(name); })
    .catch(() => { c.rating = before; notes[k] = {text: "could not save \u2013 is KillFeed still running?", bad: true}; refresh(name); });
}

function num(c, k){ return k === "len" ? -c.len : (k === "at" ? c.at : c[k]); }
function inSet(c){
  if (touched.has(c.name)) return true;            // det du nettopp har tatt i, blir der det er
  return where === "all" ? true
       : where === "up" ? c.rating === 1
       : where === "down" ? c.rating === -1
       : where === "new" ? (!c.truth && !c.rating)
       : c.where === where;
}
function sorted(list){
  const key = $("#sort").value;
  return list.slice().sort((a, b) => {
    const x = num(b, key), y = num(a, key);
    if (x > y) return 1; if (x < y) return -1;
    return a.at < b.at ? 1 : -1;
  });
}
function visible(){
  const q = $("#q").value.trim().toLowerCase();
  return CLIPS.filter(c => inSet(c) && (!q || (c.title + " " + c.name).toLowerCase().includes(q)));
}

// Hele lista tegnes bare naar du ber om det: ny visning, nytt soek, ny sortering eller "Sort again".
function render(){
  order = sorted(visible()).map(c => c.name);
  $("#grid").innerHTML = order.map(n => card(find(n))).join("");
  wireHover(); status();
}

// Ett kort tegnes paa nytt der det staar. Lista sorteres ikke om; "Sort again" dukker opp hvis
// rekkefoelgen ikke lenger stemmer.
function refresh(name){
  const el = document.querySelector('.card[data-n="' + CSS.escape(name) + '"]');
  if (el){ el.outerHTML = card(find(name)); wireHover(); }
  status();
}

function status(){
  const shown = order ? order.length : 0;
  const left = CLIPS.filter(c => !c.truth && !c.rating).length;
  $("#count").textContent = shown + " clip" + (shown === 1 ? "" : "s") + (where === "new" ? " \u2013 " + left + " to go" : "");
  const fresh = sorted(visible()).map(c => c.name);
  $("#resort").hidden = !order || fresh.join("\n") === order.join("\n");
  const q = $("#q").value.trim();
  const done = where === "new" && !left && !shown;
  $("#alldone").hidden = !done;
  $("#empty").hidden = shown > 0 || done;
  $("#clearq").hidden = !q;
  $("#showall").hidden = where === "all" && !q;
  const what = {Publish: "Nothing in Publish right now.", Other: "Nothing in Other right now.",
                up: "No clips marked \u25b2 Post yet.", down: "No clips marked \u25bc Never.",
                new: "Nothing left to check.", all: "No clips yet."}[where];
  $("#emptytext").textContent = q ? "No clips match \u201c" + q + "\u201d here." : what;
}

function card(c){
  const shot = c.img ? `<img loading="lazy" src="${c.img}" alt="">` : `<div class="noimg">no preview</div>`;
  // Staar det noe annet her enn det du sa, skal det vaere synlig HVA maskinen trodde.
  const det = c.truth && (c.truth.kills !== c.det_kills || c.truth.vehicles !== c.det_veh)
            ? `the detector said ${c.det_kills}k / ${c.det_veh} veh` : "";
  const bits = [];
  if (c.kills) bits.push(`<span><b>${c.kills}</b> kill${c.kills > 1 ? "s" : ""}</span>`);
  if (c.veh) bits.push(`<span><b>${c.veh}</b> vehicle${c.veh > 1 ? "s" : ""}</span>`);
  if (c.dist) bits.push(`<span><b>${c.dist}</b> m</span>`);
  bits.push(`<span>${c.at}</span>`);
  const cls = c.rating === 1 ? " up" : (c.rating === -1 ? " down" : "");
  const url = clipUrl(c), n = jn(c.name);
  const tn = notes[c.name], rn = notes[c.name + ":rate"];
  const tnote = tn ? tn : (lastDid[c.name] ? {text: lastDid[c.name]} : (det ? {text: det} : {text: ""}));
  return `<div class="card${cls}" data-n="${esc(c.name)}">
    <a class="shot" href="${url}" target="_blank" rel="noopener" data-src="${url}">${shot}<span class="hint">hover to play</span>
      <span class="tag ${c.where === "Publish" ? "pub" : ""}">${c.where}</span>
      <span class="len">${c.len}s</span>
    </a>
    <div class="meta">
      <div class="t">${esc(c.title)}</div>
      <div class="nums">${bits.join("")}</div>
      <div class="row truth">
        <span class="lab">What happened in the clip</span>
        <span class="cnt"><button onclick="bump(${n},'kills',-1)" aria-label="One kill fewer">&minus;</button>
          <b class="${c.truth && c.truth.kills !== c.det_kills ? 'fix' : ''}">${c.kills}</b>
          <button onclick="bump(${n},'kills',1)" aria-label="One kill more">+</button> kills</span>
        <span class="cnt"><button onclick="bump(${n},'vehicles',-1)" aria-label="One vehicle fewer">&minus;</button>
          <b class="${c.truth && c.truth.vehicles !== c.det_veh ? 'fix' : ''}">${c.veh}</b>
          <button onclick="bump(${n},'vehicles',1)" aria-label="One vehicle more">+</button> vehicles</span>
        <button class="ok ${c.truth && c.truth.confirmed ? 'on' : ''}" onclick="confirmTruth(${n})"
                title="The numbers above are right">&#10003; Numbers are right</button>
        <button class="undo" onclick="clearTruth(${n})" title="Forget my numbers and use what the detector read">Reset</button>
        <span class="saved${tnote.bad ? ' bad' : ''}">${esc(tnote.text)}</span>
      </div>
      <div class="row rate">
        <button title="Worth posting - goes to the front of the upload queue" aria-pressed="${c.rating === 1}" onclick="rate(${n}, 1)">&#9650; Post</button>
        <button title="Never upload this clip" aria-pressed="${c.rating === -1}" onclick="rate(${n}, -1)">&#9660; Never</button>
        <button onclick="copyTitle(this, ${jn(c.title)})">Copy title</button>
      </div>
      ${rn ? `<span class="saved${rn.bad ? ' bad' : ''}" style="margin-left:0">${esc(rn.text)}</span>` : ""}
    </div>
  </div>`;
}

// Served by KillFeed when it is running, straight off disk otherwise. Both work for playing a clip.
function clipUrl(c){ return (API ? API + "/clip/" : "") + encodeURI(c.rel); }

// Hover to play. The video element is only made on the first hover and nothing is fetched before that,
// so a page with a few hundred clips on it stays light until you actually look at one.
function wireHover(){
  document.querySelectorAll(".card a.shot").forEach(a => {
    if (a.dataset.wired) return;
    a.dataset.wired = "1";
    let v = null;
    a.addEventListener("mouseenter", () => {
      if (!v){
        v = document.createElement("video");
        v.muted = true; v.loop = true; v.playsInline = true; v.preload = "none";
        v.src = a.dataset.src;
        a.appendChild(v);
      }
      try { v.currentTime = 0; } catch (e) {}
      // Say so when it cannot play rather than doing nothing: a browser without H.264 fails silently
      // otherwise, and the card just sits there looking broken.
      v.onerror = () => { const h = a.querySelector(".hint"); if (h) h.textContent = "click to open"; };
      v.play().then(() => a.classList.add("playing"))
              .catch(() => { const h = a.querySelector(".hint"); if (h) h.textContent = "click to open"; });
    });
    a.addEventListener("mouseleave", () => {
      if (!v) return;
      v.pause(); a.classList.remove("playing");
    });
  });
}

function esc(s){ const d = document.createElement("div"); d.textContent = s == null ? "" : s; return d.innerHTML; }

function copyTitle(btn, text){
  const done = () => { const old = btn.textContent; btn.textContent = "Copied"; setTimeout(() => btn.textContent = old, 1200); };
  try {
    navigator.clipboard.writeText(text).then(done, () => fallback(text, done));
  } catch (e) { fallback(text, done); }
}
function fallback(text, done){
  const ta = document.createElement("textarea");
  ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
  document.body.appendChild(ta); ta.select();
  try { document.execCommand("copy"); done(); } catch (e) { prompt("Copy the title:", text); }
  ta.remove();
}

function setWhere(w){
  // Bytter du visning, er du ferdig med kortene du tok i: lista viser igjen det som FAKTISK hoerer hjemme.
  if (w !== where) touched.clear();
  where = w;
  [...$("#where").children].forEach(x => x.setAttribute("aria-pressed", x.dataset.w === w));
  render();
}
$("#q").addEventListener("input", () => { touched.clear(); render(); });
$("#sort").addEventListener("change", () => { touched.clear(); render(); });
$("#resort").addEventListener("click", () => { touched.clear(); render(); });
$("#where").addEventListener("click", e => { const b = e.target.closest("button"); if (b) setWhere(b.dataset.w); });
$("#clearq").addEventListener("click", () => { $("#q").value = ""; touched.clear(); render(); });
$("#showall").addEventListener("click", () => { $("#q").value = ""; setWhere("all"); });
$("#showall2").addEventListener("click", () => setWhere("all"));
render();
</script>
</body>
</html>"""

def _move_clip(c, want, s, log=log):
    """Flytt ett klipp mellom Publish\\ og Other\\ slik at mappa stemmer med statusen.
    Returnerer True hvis noe ble flyttet."""
    if c.get("status") == want: return False
    dst_dir = os.path.join(s["output_dir"], "Publish" if want == "publiser" else "Other")
    src = c.get("path") or ""
    if not src or not os.path.exists(src):
        c["status"] = want; return False                 # fila er alt borte - rett bare hovedboka
    try:
        os.makedirs(dst_dir, exist_ok=True)
        dst = os.path.join(dst_dir, os.path.basename(src))
        shutil.move(src, dst)
        for ext in (".txt", ".json"):
            t = os.path.splitext(src)[0] + ext
            if os.path.exists(t): shutil.move(t, os.path.splitext(dst)[0] + ext)
        c["path"] = dst; c["status"] = want
        return True
    except OSError as e:
        log(f"  could not move {os.path.basename(src)}: {e}"); return False

def apply_truth(s, L, name, killclip, log=log):
    """Etter at du har sagt hva som skjedde: skriv tittel og poeng om, og flytt klippet om regelen
    naa gir et annet svar. Returnerer en setning i klartekst om hva som ble gjort - den er svaret
    paa "hvordan vet jeg at rettelsen min virker"."""
    c = (L.get("clips") or {}).get(name)
    if not c: return {"did": "clip not found"}
    k, v, human = counts_of(c, killclip)
    dist = c.get("max_dist_m") or 0
    length = round(float(c.get("len") or 0), 1)
    title = killclip.auto_title(k, 0, v, 0, None, dist)
    score = killclip.clip_score(k, v, dist, length)
    before_title, before_status = c.get("title"), c.get("status")
    c["title"], c["score"] = title, score
    want = "publiser" if qualifies(c, s["shorts"]) else "andre"
    moved = _move_clip(c, want, s, log) if c.get("status") in ("publiser", "andre") else False
    # tittelen ligger ogsaa i sidecar-txt-en ved klippet, som nattjobben og du selv leser
    try:
        t = os.path.splitext(c.get("path") or "")[0] + ".txt"
        if t and os.path.exists(t):
            lines = open(t, encoding="utf-8").read().split("\n")
            if lines and lines[0].strip() != title:
                lines[0] = title; open(t, "w", encoding="utf-8").write("\n".join(lines))
    except OSError: pass
    save_ledger(L)
    bits = []
    if title != before_title: bits.append(f"title is now \u201c{title}\u201d")
    if want != before_status:
        bits.append("moved to Publish" if want == "publiser" else "moved to Other")
    elif moved: bits.append("file put back where it belongs")
    if not bits: bits.append("nothing changed \u2013 the queue already agreed with you" if human
                             else "back to the detector\u2019s own count")
    msg = ", ".join(bits)
    log(f"  {name}: {msg}")
    return {"did": msg, "title": title, "score": score, "kills": k, "veh": v,
            "where": "Publish" if want == "publiser" else "Other"}

def resort_clips(s, L, log=log):
    """Re-apply the Publish/Other rule to clips we already have, moving the files to match.
    Used when the rule itself changes, so a stricter setting cleans up the existing queue
    instead of only applying to whatever gets clipped next. Returns (to_publish, to_other)."""
    sh = s["shorts"]
    moved_pub = moved_other = 0
    for name, c in L.get("clips", {}).items():
        if c.get("status") not in ("publiser", "andre"): continue
        if c.get("fallback"): continue                      # the queue-is-empty pick stays where it is
        want = "publiser" if qualifies(c, sh) else "andre"
        if want == c["status"]: continue
        if _move_clip(c, want, s, log):
            if want == "publiser": moved_pub += 1
            else: moved_other += 1
    if moved_pub or moved_other:
        save_ledger(L)
        log(f"Re-sorted with the current rule: {moved_pub} to Publish, {moved_other} to Other.")
    return moved_pub, moved_other

def place_clips(segs, wd, s, L, log=log, killclip=None):
    """Dedup mot hovedboka og innbyrdes (beste først), så Publiser/Andre. Duplikater slettes fra disk."""
    sh = s["shorts"]; tol = s.get("dedup_seconds", 5)
    if killclip:
        for seg in segs:
            if enrich_from_reports(seg, killclip, tol):
                try:
                    with open(os.path.join(wd, os.path.splitext(seg["file"])[0] + ".txt"), "w", encoding="utf-8") as f:
                        f.write(seg["title"] + "\n\n" + ", ".join(f"{x['dist_m']} m {x['victim']}" for x in seg["kill_details"]) + "\n")
                except OSError: pass
    out_pub = os.path.join(s["output_dir"], "Publish"); out_andre = os.path.join(s["output_dir"], "Other")   # lages ved første klipp
    taken = [(k, v.get("abs_events") or []) for k, v in L["clips"].items() if v.get("status") in ("publiser", "andre") and v.get("abs_events")]
    pv = s.get("prefer_vertical", True)
    def is_vert(seg):
        try: w, h = map(int, str(seg.get("source_res", "0x0")).split("x")); return h > w
        except Exception: return False
    results = []
    for seg in sorted(segs, key=lambda x: ((is_vert(x) if pv else 0), x.get("score", 0), -x.get("clamped_start", False)), reverse=True):
        name = seg["file"]; src = os.path.join(wd, name)
        ev = seg.get("abs_events") or []
        dup_of = next((k for k, t in taken if ev and _same(ev, t, tol)), None)
        if dup_of and pv and is_vert(seg) and not L["clips"].get(dup_of, {}).get("vertical"):
            # 9:16 kom etter 16:9-versjonen av samme kill: bytt - den loddrette er ferdig formatert
            old = L["clips"][dup_of]
            for ext in (".mp4", ".txt"):
                try: os.remove(os.path.splitext(old.get("path", ""))[0] + ext)
                except OSError: pass
            old["status"] = "duplicate"; old["of"] = name
            taken = [(k, t) for k, t in taken if k != dup_of]
            log(f"  9:16 replaces the 16:9 crop of the same kill: {dup_of}")
            dup_of = None
        if dup_of:
            if _merge_into_kept(L["clips"].get(dup_of, {}), seg, killclip, log):
                kept = L["clips"][dup_of]
                if kept.get("status") == "andre" and qualifies(kept, sh) and kept.get("path") and os.path.exists(kept["path"]):
                    try:                                  # the duplicate proved it is a multikill/vehicle kill: promote to Publish
                        os.makedirs(out_pub, exist_ok=True); newp = os.path.join(out_pub, os.path.basename(kept["path"]))
                        shutil.move(kept["path"], newp)
                        t = os.path.splitext(kept["path"])[0] + ".txt"
                        if os.path.exists(t): shutil.move(t, os.path.splitext(newp)[0] + ".txt")
                        kept["path"] = newp; kept["status"] = "publiser"; log(f"  promoted to Publish: {dup_of}")
                    except OSError as e: log(f"  could not promote {dup_of}: {e}")
            for ext in (".mp4", ".json", ".txt"):
                try: os.remove(os.path.splitext(src)[0] + ext)
                except OSError: pass
            L["clips"][name] = {"status": "duplicate", "of": dup_of, "abs_events": ev, "at": datetime.datetime.now().isoformat()}
            results.append((name, "duplicate")); log(f"  duplicate of {dup_of}: {name}")
            continue
        status = "publiser" if qualifies(seg, sh) else "andre"
        dest = os.path.join(out_pub if status == "publiser" else out_andre, name)
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(src, dest)
            txt = os.path.splitext(src)[0] + ".txt"
            if os.path.exists(txt): shutil.move(txt, os.path.splitext(dest)[0] + ".txt")
            js = os.path.splitext(src)[0] + ".json"
            if os.path.exists(js): shutil.move(js, os.path.join(REPORTS, os.path.basename(js)))
        except Exception as e:
            log(f"  ERROR moving {name}: {e}"); continue
        L["clips"][name] = {"status": status, "abs_events": ev, "score": seg.get("score", 0), "kills": seg.get("kills", 0),
                            "vehicles": seg.get("vehicles", 0), "money": seg.get("money", 0), "source": seg.get("source"),
                            "title": seg.get("title"), "max_dist_m": seg.get("max_dist_m", 0), "victims": [x["victim"] for x in seg.get("kill_details", [])],
                            "vertical": is_vert(seg), "len": seg.get("len", 0), "clamped_start": seg.get("clamped_start", False),
                            "path": dest, "at": datetime.datetime.now().isoformat()}
        taken.append((name, ev)); results.append((name, status))
    return results

def promote_fallback(batch_results, s, L, log=log):
    """En økt uten et eneste Publiser-klipp: løft det beste enkeltkillet fra økta så det alltid kommer noe."""
    if not s["shorts"].get("fallback_single_when_empty", True): return None
    if any(st == "publiser" for _, st in batch_results): return None
    cands = [n for n, st in batch_results if st == "andre"]
    if not cands: return None
    best = max(cands, key=lambda n: L["clips"][n].get("score", 0))
    c = L["clips"][best]; dest = os.path.join(s["output_dir"], "Publish", best)
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(c["path"], dest)
        t = os.path.splitext(c["path"])[0] + ".txt"
        if os.path.exists(t): shutil.move(t, os.path.splitext(dest)[0] + ".txt")
        c["status"] = "publiser"; c["path"] = dest; c["fallback"] = True
        log(f"  no multikill this session – fallback: {best} -> Publish"); return best
    except Exception as e:
        log(f"  ERROR fallback {best}: {e}"); return None

# ------------------------------------------------------------------ montasje
def _waves(hits, a, b, pred):
    ts = [t for t, kk in hits if a <= t <= b and any(pred(x) for x in kk)]
    n = 0; last = -99
    for t in ts:
        if t - last > 3: n += 1
        last = t
    return n

def _money(hits, a, b):
    m = 0
    for t, kk in hits:
        if a <= t <= b:
            for x in kk:
                mm = re.match(r"\+\$([\d,]+)", x)
                if mm:
                    try: m = max(m, int(mm.group(1).replace(",", "")))
                    except ValueError: pass
    return m

BANK = "RecapBank"

def bank_dir(s):
    return os.path.join(s["output_dir"], BANK)

def bank_segments(s, rep_path, killclip, log=log):
    """Klipp ut recap-bitene av et opptak som egne smaa filer, og skriv dem inn i rapporten.

    Recapen klippes fra selve opptaket. Et opptak er titalls GB, recap-bitene til sammen under en GB,
    saa naar bitene ligger trygt kan opptaket slettes uten at recapen mister noe.

    Vi tar vare paa alt som har et kill eller et kjoeretoey i seg - ikke bare det montage.min_kills
    slipper gjennom naa - for terskelen kan senkes senere, og da er opptaket kanskje borte.
    Returnerer antall biter som ble lagt i banken."""
    r = jload(rep_path, {})
    src = r.get("input")
    if not src or not os.path.exists(src): return 0
    if r.get("bank"): return 0                            # allerede banket
    hits = [(float(t), k) for t, k in r.get("hits", [])]
    if not hits: return 0
    m = s["montage"]
    try:
        dur, W, H = float(r["duration"]), int(r["width"]), int(r["height"])
    except (KeyError, TypeError, ValueError):
        try: dur, W, H = killclip.probe(src)
        except Exception as e: log(f"  recap bank: could not read {os.path.basename(src)}: {e}"); return 0
    if H > W: return 0                                    # recapen bruker bare vanlige 16:9-opptak
    t0 = killclip.file_start_epoch(src, dur)
    d = bank_dir(s); os.makedirs(d, exist_ok=True)
    bursts = killclip.event_bursts(hits)
    base = _basename_noext(src); out = []
    for i, (a, b, kinds) in enumerate(killclip.cluster(hits, dur, m["pre"], m["post"], m["gap"], m["clip_min"], m["clip_max"]), 1):
        kills = _waves(hits, a, b, lambda x: x.startswith("KILLCONFIRMED"))
        veh = _waves(hits, a, b, lambda x: "DESTROYED" in x)
        if not kills and not veh: continue                # ren assist: ikke verdt plass i banken
        # samme regel som for shorts: et ensomt enkeltkill uten noe rundt seg bankes heller ikke
        lg = s["shorts"].get("lonely_gap_s", 0) or 0
        if lg and killclip.is_lonely_single(hits, a, b, kills, veh, lg, bursts): continue
        f = os.path.join(d, f"{base}-recap{i:02d}.mp4")
        if not os.path.exists(f):
            try:
                killclip.cut_plain(src, a, b, f)
            except Exception as e:
                log(f"  recap bank: {os.path.basename(f)} failed: {e}"); continue
        out.append({"file": f, "len": round(b - a, 1), "kills": kills, "vehicles": veh,
                    "money": _money(hits, a, b), "abs": round(t0 + a, 1),
                    "abs_events": [round(t0 + t, 1) for t, kk in hits if a <= t <= b]})
    if out:
        r["bank"] = out; jsave(rep_path, r)
        mb = sum(os.path.getsize(x["file"]) for x in out if os.path.exists(x["file"])) / 2**20
        log(f"  recap bank: {len(out)} segment(s), {mb:.0f} MB - the recording is no longer needed for the recap")
    return len(out)

def montage_candidates(s, L, killclip):
    """Segmenter fra 16:9-opptak (rapporter i REPORTS) som ikke er brukt i en montasje før. Kronologisk."""
    m = s["montage"]; tol = s.get("dedup_seconds", 5)
    used = [ev for mg in L["montages"] for ev in mg.get("used", [])]
    cutoff = time.time() - m["lookback_days"] * 86400
    cands = []
    for rep in glob.glob(os.path.join(REPORTS, "*-auto.json")):
        r = jload(rep, {})
        src = r.get("input"); hits = [(float(t), k) for t, k in r.get("hits", [])]
        # banken foerst: da spiller det ingen rolle om selve opptaket er slettet
        bank = [x for x in (r.get("bank") or []) if os.path.exists(x.get("file", ""))]
        if bank:
            for x in bank:
                if x["abs"] < cutoff: continue
                if x["kills"] < m["min_kills"] and not (m.get("count_vehicles", True) and x["vehicles"]): continue
                if any(_same(x["abs_events"], u, tol) for u in used): continue
                cands.append({"src": x["file"], "a": 0.0, "b": x["len"], "len": x["len"], "kills": x["kills"],
                              "vehicles": x["vehicles"], "money": x.get("money", 0), "abs": x["abs"],
                              "abs_events": x["abs_events"]})
            continue
        if not src or not os.path.exists(src) or not hits: continue
        if r.get("width") and r.get("height") and r.get("duration"):
            dur, W, H = float(r["duration"]), int(r["width"]), int(r["height"])
        else:                                             # older report: probe once and remember it
            try:
                dur, W, H = killclip.probe(src); r.update({"duration": dur, "width": W, "height": H}); jsave(rep, r)
            except Exception: continue
        if H > W: continue                                # bare vanlige 16:9-opptak i montasjen
        t0 = killclip.file_start_epoch(src, dur)
        if t0 < cutoff: continue
        for a, b, kinds in killclip.cluster(hits, dur, m["pre"], m["post"], m["gap"], m["clip_min"], m["clip_max"]):
            kills = _waves(hits, a, b, lambda x: x.startswith("KILLCONFIRMED"))
            veh = _waves(hits, a, b, lambda x: "DESTROYED" in x)
            if kills < m["min_kills"] and not (m.get("count_vehicles", True) and veh): continue
            ev = [round(t0 + t, 1) for t, kk in hits if a <= t <= b]
            if any(_same(ev, u, tol) for u in used): continue
            cands.append({"src": src, "a": a, "b": b, "len": round(b - a, 1), "kills": kills, "vehicles": veh,
                          "money": _money(hits, a, b), "abs": round(t0 + a, 1), "abs_events": ev})
    cands.sort(key=lambda c: c["abs"])
    # innbyrdes dedup (replay + hele opptak av samme øyeblikk): behold den med flest kills
    keep = []
    for c in cands:
        j = next((i for i, k in enumerate(keep) if _same(c["abs_events"], k["abs_events"], tol)), None)
        if j is None: keep.append(c)
        elif (c["kills"], c["vehicles"]) > (keep[j]["kills"], keep[j]["vehicles"]): keep[j] = c
    return keep

def montage_ready(s, L, killclip):
    """True + kandidater hvis det er samlet nok til minst min_minutes."""
    c = montage_candidates(s, L, killclip)
    return sum(x["len"] for x in c) >= s["montage"]["min_minutes"] * 60, c

def build_montage(s, L, killclip, force=False, log=log):
    """Sett sammen kronologisk montasje innenfor min–maks. force=True bygger med det som finnes."""
    m = s["montage"]
    ready, cands = montage_ready(s, L, killclip)
    if not cands: log("Recap: no qualifying clips yet."); return None
    if not ready and not force:
        log(f"Recap: {sum(c['len'] for c in cands)/60:.1f} of {m['min_minutes']} min collected – waiting."); return None
    chosen, total = [], 0.0
    for c in cands:
        if total + c["len"] > m["max_minutes"] * 60: break
        chosen.append(c); total += c["len"]
    if not chosen: return None
    out_dir = os.path.join(s["output_dir"], "Recaps"); os.makedirs(out_dir, exist_ok=True)
    d0 = datetime.datetime.fromtimestamp(chosen[0]["abs"]); d1 = datetime.datetime.fromtimestamp(chosen[-1]["abs"])
    kills = sum(c["kills"] for c in chosen); veh = sum(c["vehicles"] for c in chosen)
    span = f"{d0:%d.%m}" if d0.date() == d1.date() else f"{d0:%d.%m}–{d1:%d.%m}"
    fspan = f"{d0:%Y-%m-%d}" if d0.date() == d1.date() else f"{d0:%Y-%m-%d} to {d1:%m-%d}"
    mm, ss = divmod(int(total), 60)
    label = m.get("label", "recap").strip() or "recap"
    name = f"WARDOGS {label} {fspan}.mp4"
    out = os.path.join(out_dir, name); k = 2
    while os.path.exists(out):                          # to samme dag -> (2), (3) …
        out = os.path.join(out_dir, f"WARDOGS {label} {fspan} ({k}).mp4"); k += 1
    name = os.path.basename(out)
    res = {"1440p": (2560, 1440)}.get(m.get("resolution", "1080p"), (1920, 1080))
    log(f"Recap: {len(chosen)} clips, {mm}m{ss:02d}s, {kills} kills, {veh} vehicles -> {name}")
    try:
        _concat(chosen, out, res, killclip)
    except Exception as e:
        log(f"  ERROR recap: {e}"); return None
    bits = [f"{kills} kill{'s' if kills != 1 else ''}"] + ([f"{veh} vehicle{'s' if veh != 1 else ''} destroyed"] if veh else [])
    title = f"{m.get('title_prefix', 'WARDOGS Daily Recap')} {span} – {', '.join(bits)}"[:100]
    with open(os.path.splitext(out)[0] + ".txt", "w", encoding="utf-8") as f:
        f.write(title + f"\n\nLength {mm}:{ss:02d} · {len(chosen)} clips · {kills} kills · {veh} vehicles\n\n" + "\n".join(f"{datetime.datetime.fromtimestamp(c['abs']):%d.%m %H:%M}  {c['kills']} kills  {os.path.basename(c['src'])}  {c['a']:.0f}-{c['b']:.0f}s" for c in chosen) + "\n")
    L["montages"].append({"file": out, "at": datetime.datetime.now().isoformat(), "from": d0.isoformat(), "to": d1.isoformat(),
                          "kills": kills, "vehicles": veh, "seconds": round(total), "title": title,
                          "used": [c["abs_events"] for c in chosen]})
    save_ledger(L)
    return out

def _concat(chosen, out, res, killclip):
    """Én ffmpeg-kjøring: hvert klipp trimmes (-ss/-t), skaleres til samme størrelse og limes med concat-filteret.
    Bruker faststart så fila kan spilles mens den synkes."""
    W, H = res
    cmd = [killclip.FFMPEG, "-v", "error", "-y"]
    for c in chosen:
        cmd += ["-ss", f"{c['a']:.2f}", "-t", f"{c['len']:.2f}", "-i", c["src"]]
    parts = []
    for i in range(len(chosen)):
        parts.append(f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=60,format=yuv420p[v{i}];"
                     f"[{i}:a:0]aresample=48000,aformat=channel_layouts=stereo[a{i}]")
    fc = ";".join(parts) + ";" + "".join(f"[v{i}][a{i}]" for i in range(len(chosen))) + f"concat=n={len(chosen)}:v=1:a=1[v][a]"
    wm = os.path.join(killclip._appdir(), "watermark.png")
    if os.path.exists(wm) and getattr(sys, "frozen", False):
        cmd += ["-i", wm]; fc += f";[v][{len(chosen)}:v]overlay=W-w-24:H-h-24[vo]"; vmap = "[vo]"
    else:
        vmap = "[v]"
    cmd += ["-filter_complex", fc, "-map", vmap, "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
    subprocess.run(cmd, check=True, creationflags=CF)

# ------------------------------------------------------------------ opptaksguide (vises i appen)
RECORDING_GUIDE = """How to get recordings KillFeed can use

You need ONE of these. KillFeed reads the kill feed from the picture, so anything that produces a video file of the game works.

OBS Studio (recommended, free)
  1. Settings -> Output -> Recording: pick a folder (e.g. Videos\\Wardogs\\full-format), format MKV,
     encoder NVENC/AMF/QuickSync, quality "High Quality" or CQP 20.
  2. Settings -> Output -> Replay Buffer: on, 120 seconds. Settings -> Hotkeys -> "Save Replay": F9.
     Press F9 right after a good moment -> the file "Replay ... .mkv" lands in the folder.
  3. Want the whole session: Settings -> General -> "Automatically record when streaming", or Start Recording.
  Tip: keep the kill feed and HUD on. Do not scale the HUD below 100 %.

NVIDIA App / ShadowPlay (Instant Replay)
  Alt+Z -> Instant Replay -> on, 2 min. Alt+F10 saves. Folder: Videos\\Wardogs. Works out of the box.

Medal
  Medal saves clips in Videos\\Medal\\WARDOGS. Point KillFeed there.

Aitum Vertical (OBS plugin, 9:16 directly)
  Gives vertical backtracks that become shorts without cropping. Make sure the game sits in the 1:1 area
  and the kill text below the crosshair is visible. Note: the real kill feed (left side) is outside the crop,
  so distance/victim is taken from a 16:9 recording of the same moment if you also have one.

Steam / Xbox Game Bar
  Win+Alt+G (last 30 s) or Win+Alt+R. Folder: Videos\\Captures. Point KillFeed at Videos\\.

Common
  - 1080p or 1440p, 60 fps. 16:9 becomes a centre crop in shorts; 9:16 goes straight through.
  - KillFeed waits until the game is closed before it clips (saves CPU), and until the file is 2 min old.
  - Nothing is sent anywhere. Your clips stay with you.
"""


# ------------------------------------------------------------------ dashboard helpers
def ledger_stats(L):
    """Numbers for the dashboard: shorts today / last 7 days, recaps, and the most recent clips (newest first)."""
    now = datetime.datetime.now(); today = now.date(); week = now - datetime.timedelta(days=7)
    def when(v):
        try: return datetime.datetime.fromisoformat(v.get("at", ""))
        except Exception: return datetime.datetime.min
    clips = [(k, v) for k, v in L["clips"].items() if v.get("status") in ("publiser", "andre")]
    today_n = sum(1 for _, v in clips if v.get("status") == "publiser" and when(v).date() == today)
    week_n = sum(1 for _, v in clips if v.get("status") == "publiser" and when(v) >= week)
    recent = sorted(clips, key=lambda kv: when(kv[1]), reverse=True)[:200]
    rows = []
    for k, v in recent:
        rows.append({"name": k, "at": when(v), "kills": v.get("kills", 0), "vehicles": v.get("vehicles", 0),
                     "dist": v.get("max_dist_m", 0), "where": "Publish" if v.get("status") == "publiser" else "Other",
                     "path": v.get("path", ""), "source": v.get("source", ""), "score": v.get("score", 0),
                     "fallback": v.get("fallback", False), "vertical": v.get("vertical", False), "victims": v.get("victims", [])})
    return {"today": today_n, "week": week_n, "recaps": len(L.get("montages", [])), "total": len(clips),
            "sources": len(L.get("processed", {})), "recent": rows}

def why_text(row, s):
    """One-paragraph explanation of why a clip landed where it did."""
    sh = s["shorts"]; k, v = row["kills"], row["vehicles"]
    parts = [f"{k} kill{'s' if k != 1 else ''}" + (f", {v} vehicle{'s' if v != 1 else ''} destroyed" if v else "")]
    if row["dist"]: parts.append(f"longest {row['dist']} m")
    if row["victims"]: parts.append("victims: " + ", ".join(row["victims"]))
    p = sh.get("publish") or {}
    rule = (f"Publish needs two kills within {p.get('double_s', 3):g} s of each other, or "
            f"{p.get('pace_need', 3)} within {p.get('pace_s', 5) * (p.get('pace_need', 3) - 1):g} s"
            + (", or a vehicle kill." if p.get("vehicle_qualifies") else "."))
    if row["where"] == "Publish":
        verdict = "Fallback: best single kill of a session that had no multikill." if row["fallback"] else "Met the rule."
    else:
        verdict = "Did not meet the rule, so it went to Other (nothing is thrown away)."
    return "; ".join(parts) + ".\n" + rule + "\n" + verdict

def forget_source(L, name):
    """Make KillFeed treat this recording as new on the next run. Existing clips from it are kept in the folders.
    `name` is a file name; entries are keyed by full path now, so drop every entry whose file matches."""
    n = 0
    if L["processed"].pop(name, None) is not None: n += 1          # an old basename-keyed entry
    for k, v in list(L["processed"].items()):
        if (v.get("file") or os.path.basename(k)) == name:
            L["processed"].pop(k, None); L["sizes"].pop(k, None); n += 1
    L["sizes"].pop(name, None)
    for k, v in list(L["clips"].items()):
        if v.get("source") and os.path.basename(v["source"]) == name:
            L["clips"].pop(k); n += 1
    save_ledger(L); return n

def delete_outputs(s):
    """Delete every KillFeed-made file in Publish/Other/Recaps/RecapBank (mp4 + txt).
    Never touches the user's recordings."""
    out = s.get("output_dir") or ""
    if not out or not os.path.isdir(out):
        log(f"Not deleting anything: the output folder is not set up ({out!r}).")
        return 0
    n = 0
    for sub in ("Publish", "Other", "Recaps", BANK):
        d = os.path.join(out, sub)
        for f in glob.glob(os.path.join(d, "*")):
            if f.lower().endswith((".mp4", ".txt")):
                try: os.remove(f); n += 1
                except OSError: pass
    return n

CLIP_KEYS = {("shorts", "pre"), ("shorts", "post"), ("shorts", "gap"), ("shorts", "min"), ("shorts", "max"), ("style",), ("dedup_seconds",)}

def retry_failed(L):
    """Forget only the recordings that ended in an error/skip, so they are tried again next run. Returns how many."""
    bad = [k for k, v in L["processed"].items() if v.get("error")]
    for k in bad: L["processed"].pop(k, None); L["sizes"].pop(k, None)
    save_ledger(L); return len(bad)

def failed_count(L):
    return sum(1 for v in L["processed"].values() if v.get("error"))

def reset_ledger(L):
    """Forget everything: every recording is scanned again next run. Files already in Publish/Other/Recaps are left alone."""
    for k in ("processed", "clips", "sizes"): L[k] = {}
    L["montages"] = []
    # the recap bank is filled once per report and skipped if it is already there, so a report that keeps
    # its bank list would never be re-cut - drop the lists so the rescan fills the bank again
    for rep in glob.glob(os.path.join(REPORTS, "*-auto.json")):
        r = jload(rep, {})
        if r.pop("bank", None) is not None: jsave(rep, r)
    save_ledger(L)

# ------------------------------------------------------------------ rydding
def cleanup(s, L, log=log):
    days = s.get("cleanup", {}).get("andre_days", 0)
    if not days: return 0
    n = 0; cutoff = time.time() - days * 86400
    for name, c in list(L["clips"].items()):
        if c.get("status") == "andre" and c.get("path") and os.path.exists(c["path"]) and os.path.getmtime(c["path"]) < cutoff:
            for ext in (".mp4", ".txt"):
                try: os.remove(os.path.splitext(c["path"])[0] + ext); n += 1
                except OSError: pass
            c["status"] = "ryddet"
    if n: log(f"Cleanup: removed {n} files from Other\\ older than {days} days."); save_ledger(L)
    return n

GB = 1024 ** 3

def _free_bytes(path):
    try: return shutil.disk_usage(os.path.dirname(os.path.abspath(path)) or path).free
    except OSError: return None

def _source_dirs(s):
    return [s["input_dir"], s.get("vertical_dir") or ""] + list(s.get("extra_input_dirs") or [])

def recordings_status(s, L):
    """Hva som ligger av opptak: hvor mye, hvor langt tilbake, og hvor mye som ikke kan slettes automatisk."""
    files = []
    for f in source_files(_source_dirs(s), skip_dir=s.get("output_dir") or None):
        try: files.append((f, os.path.getsize(f), os.path.getmtime(f)))
        except OSError: pass
    blind = sum(sz for f, sz, _ in files
                if (L["processed"].get(src_key(f)) or {}).get("clips") is not None
                and not (L["processed"].get(src_key(f)) or {}).get("hits"))
    oldest = min((m for _, _, m in files), default=None)
    return {"count": len(files), "bytes": sum(sz for _, sz, _ in files), "oldest": oldest, "blind_bytes": blind,
            "free": _free_bytes(s["input_dir"]) if s.get("input_dir") else None}

def recording_pace_gb_per_day(L, days=28, now=None):
    """Hvor mange GB opptak det har kommet per dag i det siste - brukt til aa oversette GB til dager.

    Regnes fra stoerrelsene i hovedboka (L["sizes"]: opptak -> bytes ved skanning) og datoen i
    filnavnet, over de siste `days` dagene. None hvis det ikke finnes nok aa regne paa."""
    now = now or time.time()
    total = 0.0; first = None
    for path, sz in (L.get("sizes") or {}).items():
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", os.path.basename(str(path)))
        if not m or not isinstance(sz, (int, float)) or sz <= 0: continue
        try: t = datetime.datetime(*map(int, m.groups())).timestamp()
        except ValueError: continue
        if now - t > days * 86400 or t > now: continue
        total += sz; first = t if first is None else min(first, t)
    if not total or first is None: return None
    span = max(7.0, (now - first) / 86400)          # minst en uke, saa en enkelt oekt ikke gir en vill takt
    return total / GB / span

def recordings_status_text(s, L):
    """Samme status i klartekst, slik den vises i Settings og i loggen. Maskinen bestemmer etter
    plass, men sier det i tid - det er slik man tenker paa opptakene sine."""
    st = recordings_status(s, L); c = s.get("cleanup", {})
    if not st["count"]: return "No recordings in the recordings folder right now."
    cap = float(c.get("keep_max_gb", 500) or 0)
    parts = [f"Recordings: {st['bytes']/GB:.0f} GB" + (f" of {cap:.0f} GB" if cap else "")]
    if st["oldest"]:
        days = (time.time() - st["oldest"]) / 86400
        parts.append(f"you can re-clip back to {datetime.datetime.fromtimestamp(st['oldest']):%d %b} "
                     f"({days:.0f} day{'s' if round(days) != 1 else ''})")
    if st["free"] is not None: parts.append(f"{st['free']/GB:.0f} GB free on the disk")
    txt = " · ".join(parts)
    if st["blind_bytes"] > 5 * GB:
        txt += (f"\n{st['blind_bytes']/GB:.0f} GB is in recordings where no kill text was read – they are never "
                f"deleted automatically. Check them and delete them yourself if they are empty.")
    return txt

def delete_clipped_sources(s, L, killclip, log=log, now=None):
    """Slett gamle opptak naar det trengs plass - et kompromiss mellom tid og plass.

    Foer slettet denne hvert opptak saa snart det var klippet. Da kunne ingenting klippes om:
    da en feil i tidslinja ble funnet dagen etter, var natta med de beste klippene allerede borte.
    Naa beholdes opptakene, og det slettes bare naar det trengs:
      * over keep_max_gb til sammen  -> slett de eldste til vi er under, men ikke opptak som er
                                        yngre enn keep_min_days
      * under min_free_gb ledig      -> slett de eldste uansett alder, til det er nok plass igjen
    Sperrene fra foer gjelder fortsatt for hvert eneste opptak, fordi sletting ikke kan angres:
      * bare filer som staar i hovedboka uten feil (fullt filnavn - aldri bare navnet)
      * bare filer der kill-tekst faktisk ble lest (en oedelagt Tesseract ser ut som en stille oekt)
      * ikke filer som en recap fortsatt trenger
    Returnerer (antall, frigjorte bytes)."""
    c = s.get("cleanup", {})
    if not c.get("delete_source_after_clip"): return 0, 0
    now = now or time.time()
    cap = float(c.get("keep_max_gb", 500) or 0) * GB
    floor = float(c.get("min_free_gb", 100) or 0) * GB
    min_age = float(c.get("keep_min_days", 7) or 0) * 86400
    pending = set()
    if c.get("keep_source_for_recap", True):
        try:
            # kandidater som allerede kommer fra banken peker paa bank-fila, ikke paa opptaket,
            # saa et banket opptak havner ikke her
            pending = {os.path.normcase(os.path.abspath(x["src"])) for x in montage_candidates(s, L, killclip)}
        except Exception as e:
            log(f"Cleanup: could not check what the recap still needs ({e}) - keeping every recording."); return 0, 0
    files = []
    for f in source_files(_source_dirs(s), skip_dir=s["output_dir"]):
        try: files.append((f, os.path.getsize(f), os.path.getmtime(f)))
        except OSError: pass
    total = sum(sz for _, sz, _ in files)
    n = 0; freed = 0; kept_blind = 0; kept_young = 0
    for f, sz, mt in sorted(files, key=lambda x: x[2]):              # eldste foerst
        over = bool(cap) and total > cap
        free = _free_bytes(f)
        low = bool(floor) and free is not None and free < floor
        if not (over or low): continue
        ent = L["processed"].get(src_key(f))
        if not ent or ent.get("error") or "clips" not in ent: continue      # aldri klippet, eller feilet
        if not ent.get("hits"): kept_blind += 1; continue                  # ingen bevis for at lesingen virket
        if os.path.normcase(os.path.abspath(f)) in pending: continue        # en recap trenger det
        if not low and now - mt < min_age: kept_young += 1; continue       # for ferskt, og disken klarer seg
        try:
            os.remove(f)
            ent["source_deleted"] = datetime.datetime.now().isoformat(); ent["source_bytes"] = sz
            n += 1; freed += sz; total -= sz
            why = "the disk was nearly full" if low else "over the limit"
            log(f"  deleted the recording {os.path.basename(f)} ({sz/GB:.1f} GB, {(now-mt)/86400:.0f} days old) - {why}")
        except OSError as e:
            log(f"  could not delete {os.path.basename(f)}: {e}")
    if kept_young and cap and total > cap:
        log(f"Cleanup: over the {cap/GB:.0f} GB limit, but {kept_young} recording(s) are younger than "
            f"{min_age/86400:.0f} days and are kept so they can still be re-clipped.")
    if kept_blind:
        log(f"Cleanup: {kept_blind} recording(s) kept - no kill text was read in them. If that is every "
            f"recording, the text reading is broken rather than the sessions being quiet.")
    if n: save_ledger(L); log(f"Cleanup: {n} recording(s) deleted, {freed/GB:.1f} GB freed.")
    return n, freed

# ------------------------------------------------------------------ én full runde
def run_once(s, L, killclip, log=log, progress=None, stop=None):
    """Klipp alt som er klart, dedup, plasser, reserve, montasje. Returnerer oppsummering."""
    files = ready_sources(s, L); save_ledger(L)
    summary = {"sources": len(files), "publiser": [], "andre": [], "duplicate": 0, "montage": None,
               "stopped": False, "done": 0}
    if files: log(f"{len(files)} new recording(s) to go through")
    batch = []
    n_done = 0
    for n, f in enumerate(files, 1):
        if stop and stop():
            # Say WHY, and say what is left. "Stopped." on its own after 0 of 16 files looked
            # like a finished run, which is how a paused app came to report "Done: 0 ready".
            log(f"Stopped after {n_done} of {len(files)} recording(s) - the rest are clipped next time.")
            break
        if progress: progress(n, len(files), os.path.basename(f))
        log(f"[{n}/{len(files)}] {os.path.basename(f)}")
        for name, st in process_source(f, s, L, killclip, log, stop=stop):
            batch.append((name, st))
        n_done += 1
    stopped = bool(stop and stop())
    summary["stopped"] = stopped
    summary["done"] = n_done
    fb = promote_fallback(batch, s, L, log)
    for name, st in batch:
        if name == fb: st = "publiser"
        if st == "publiser": summary["publiser"].append(name)
        elif st == "andre": summary["andre"].append(name)
        else: summary["duplicate"] += 1
    if not stopped and s["montage"].get("enabled", True) and s["montage"].get("auto", True):
        summary["montage"] = build_montage(s, L, killclip, log=log)
    if not stopped:
        cleanup(s, L, log)
        try: delete_clipped_sources(s, L, killclip, log)
        except Exception as e: log(f"Cleanup of recordings failed: {e}")
    save_ledger(L)
    if s.get("clip_browser", True):
        try: write_clip_page(s, L, killclip, log=log)
        except Exception as e: log(f"Clip browser failed: {e}")
    return summary
