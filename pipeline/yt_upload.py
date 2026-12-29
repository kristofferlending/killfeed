#!/usr/bin/env python3
"""yt_upload.py – uploads KillFeed's finished clips to YouTube.

  Shorts:  <output>\\Publish\\*.mp4  -> uploaded as Shorts (9:16), best score first, max_per_run per night
  Recaps:  <output>\\Recaps\\*.mp4   -> uploaded as normal videos, max_recaps_per_run per night (default 1)
  <output> is KillFeed's output folder (settings.json, set by the tray app's wizard).
  Metadata (kills, vehicles, abs_events, title) comes from the ledger / report json; the recap title from its .txt.

With "privacy": "public" and "publish_times": ["17:00","21:00"] a clip is uploaded private with publishAt =
next free slot, so YouTube makes it public at the best time. Recaps use "recap_publish_time" (default 19:00).
Note: Google locks uploads from unverified API projects to private; the script prints what YouTube answered.

First time: python yt_upload.py --auth   (opens a browser, log in on the ThatsBonkers channel)
Then:       python yt_upload.py          (run by Task Scheduler via run_daily.py)
Requires: pip install google-api-python-client google-auth-oauthlib
OAuth client (Desktop app) saved as client_secret.json next to the script – NEVER share it.
"""
import os, sys, json, glob, time, argparse, datetime, re
import kf_bridge as B

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, "config.json")
STATE = os.path.join(HERE, "state.json")
SECRET = os.path.join(HERE, "client_secret.json")
TOKEN = os.path.join(HERE, "token.json")
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly", "https://www.googleapis.com/auth/yt-analytics.readonly"]

def load(p, default):
    try: return json.load(open(p, encoding="utf-8"))
    except Exception: return default

def creds(interactive):
    """token.json is used with the scopes it was actually granted (Google's consent screen lets the user untick
    some). If the token lacks a scope we need, say which one and how to fix it instead of failing on refresh."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    c = None
    if os.path.exists(TOKEN):
        c = Credentials.from_authorized_user_file(TOKEN)          # scopes = what is stored in the token
        missing = [x for x in SCOPES[:2] if x not in (c.scopes or [])]  # upload + readonly are required; analytics is optional
        if missing and not interactive:
            sys.exit("token.json lacks permission(s): " + ", ".join(m.rsplit("/", 1)[-1] for m in missing) +
                     "\nRun 3-auth-youtube.cmd again and tick EVERY box on Google's consent screen.")
        if missing: c = None
    if c and c.expired and c.refresh_token:
        try: c.refresh(Request()); open(TOKEN, "w").write(c.to_json())
        except Exception as e:
            if not interactive: sys.exit(f"Could not refresh the YouTube login ({str(e)[:120]}). Run 3-auth-youtube.cmd again.")
            c = None
    if not c or not c.valid:
        if not interactive:
            sys.exit("No valid token – run: 3-auth-youtube.cmd")
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow = InstalledAppFlow.from_client_secrets_file(SECRET, SCOPES)
        c = flow.run_local_server(port=0, prompt="consent")
        open(TOKEN, "w").write(c.to_json())
        got = c.scopes or []
        print("Granted: " + ", ".join(x.rsplit("/", 1)[-1] for x in got))
        lack = [x for x in SCOPES if x not in got]
        if lack: print("WARNING: not granted: " + ", ".join(x.rsplit("/", 1)[-1] for x in lack) + " – run again and tick every box.")
    return c

def meta_for(path, cfg, L):
    """Title/description/tags for a short: ledger + report json via kf_bridge, else a default title."""
    m = B.clip_meta(path, L)
    title = m.get("title")
    if not title:
        base = os.path.basename(path)
        d = re.search(r"(\d{4})-(\d{2})-(\d{2})", base)
        when = f"{d.group(3)}.{d.group(2)}" if d else ""
        kills, veh = m.get("kills", 0), m.get("vehicles", 0)
        bits = []
        if kills: bits.append(f"{kills} kill{'s' if kills>1 else ''}")
        if veh: bits.append(f"{veh} vehicle{'s' if veh>1 else ''} destroyed")
        title = cfg.get("title_prefix", "WARDOGS Little Bird") + (" – " + ", ".join(bits) if bits else "") + (f" ({when})" if when else "")
    title = re.sub(r"\s*\(\+\$[\d,]+\)", "", title).replace(" #shorts", "").strip()   # money = OCR noise, never in a title
    series = (cfg.get("series_tag") or "").strip()          # a running hook across shorts and recaps
    if series:
        # Merkelappen staar fast; blir det for langt, er det TALLENE som kortes. Foer ble merkelappen
        # droppet i stillhet naar tittelen var lang - altsaa paa klippene med flest kills og
        # kjoeretoey, som er de beste - saa de eneste shortsene uten kanalnavnet var de beste.
        room = 100 - len(" | ") - len(series) - len(" #shorts")
        if len(title) > room:
            cut = title[:max(0, room)]
            j = cut.rfind(",")                       # helst paa et komma: "3 kills (420 m)" staar helt
            if j < 20: j = cut.rfind(" ")            # ellers paa et mellomrom - aldri midt i et ord
            title = (cut[:j] if j > 20 else cut).rstrip(" ,-\u2013")
        title = f"{title} | {series}"
    title = (title + " #shorts")[:100]
    desc = m.get("description") or cfg.get("description", "")
    if series: desc = f"{series} – " + desc
    tags = list(m.get("tags") or cfg.get("tags", [])) + ([series] if series else [])
    return title, desc, tags, m

def times_for(day, cfg):
    """Publish times for a given date: config.weekend_publish_times on Sat/Sun (if set), else publish_times."""
    if day.weekday() >= 5 and cfg.get("weekend_publish_times"): return cfg["weekend_publish_times"]
    return cfg.get("publish_times") or []

def next_slots(times, n, start=None, cfg=None):
    """Next n publish times (local) after start, skipping anything < 1 h ahead. Weekends can have their own list."""
    now = start or datetime.datetime.now().astimezone()
    out, day = [], 0
    while len(out) < n and day < 60:
        d = now + datetime.timedelta(days=day)
        for t in sorted(times_for(d, cfg) if cfg else times):
            hh, mm = map(int, t.split(":"))
            cand = d.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand > now + datetime.timedelta(hours=1):
                out.append(cand)
                if len(out) == n: break
        day += 1
    return out

def _note_failure(state, path, err):
    """Remember that a clip failed, and park it when trying again cannot help.

    YouTube answers 409 "Requested entity already exists" when it believes the video is already on the
    channel. Retrying that forever would spend one of the day's two upload slots on a clip that can never
    go through, every night, silently. Quota and 5xx are different - those are worth another go."""
    name = os.path.basename(path)
    rec = state.setdefault("failed", {}).setdefault(name, {})
    rec["at"] = datetime.datetime.now().isoformat()
    rec["err"] = str(err)[:300]
    rec["tries"] = int(rec.get("tries") or 0) + 1
    msg = str(err).lower()
    if "already exists" in msg or "alreadyexists" in msg:
        rec["parked"] = True
        print("   YouTube says this video is already on the channel, so it will not be tried again.")
        print("   Check the channel for it - including private and scheduled videos. If it is not there,")
        print(f'   delete "{name}" from "failed" in state.json and it will be picked up on the next run.')
    elif rec["tries"] >= 3 and "quota" not in msg:
        rec["parked"] = True
        print(f"   Failed {rec['tries']} times - parked. Remove it from \"failed\" in state.json to try again.")
    return rec

def upload(yt, path, title, desc, tags, cfg, publish_at=None):
    from googleapiclient.http import MediaFileUpload
    from googleapiclient.errors import HttpError
    status = {"privacyStatus": cfg.get("privacy", "private"), "selfDeclaredMadeForKids": False}
    if publish_at is not None:
        # planlagt publisering: maa lastes opp privat + publishAt (UTC), YouTube gjor den offentlig selv
        status["privacyStatus"] = "private"
        status["publishAt"] = publish_at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {
        "snippet": {"title": title, "description": desc, "tags": tags, "categoryId": cfg.get("category_id", "20")},
        "status": status,
    }
    media = MediaFileUpload(path, chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp, retry = None, 0
    while resp is None:
        try:
            prog, resp = req.next_chunk()      # not "status" - that name is the body's status dict above
            if prog: print(f"  {int(prog.progress()*100)} %", flush=True)
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and retry < 5:
                retry += 1; time.sleep(2 ** retry); continue
            raise
    return resp["id"], resp.get("status", {})

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--auth", action="store_true", help="interactive login the first time")
    ap.add_argument("--dry", action="store_true", help="show what would be uploaded")
    ap.add_argument("--max", type=int, default=None, help="max shorts per run (overrides config)")
    A = ap.parse_args()
    cfg = load(CFG, {})
    if not cfg: sys.exit("Missing config.json")
    state = load(STATE, {"uploaded": {}})
    S = B.settings(); L = B.ledger()
    clips_dir = B.publish_dir(S); recaps_dir = B.recaps_dir(S)
    META = {}
    def meta(f):
        if f not in META: META[f] = B.clip_meta(f, L)
        return META[f]
    yt = None
    if A.auth or not A.dry:
        c = creds(A.auth)
        if A.auth: print("Login OK, token saved.")
    if not A.dry:
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", credentials=c, cache_discovery=False)

    files = []
    for ext in ("*.mp4", "*.mkv", "*.mov"):
        files += glob.glob(os.path.join(clips_dir, ext))
    files = [f for f in files if os.path.basename(f) not in state["uploaded"]]
    min_age = cfg.get("min_age_seconds", 120)   # ikke ta filer som fortsatt skrives
    files = [f for f in files if time.time() - os.path.getmtime(f) > min_age]
    # score: killclip.clip_score (kill 1, kjoretoy 2, 1 per 100 m; lengde teller ikke). Beste forst.
    def score_of(f):
        m = meta(f)
        return B.killclip.clip_score(B.killclip.solo_kills_of(m), m.get("vehicles", 0), m.get("max_dist_m", 0) or 0, m.get("len", 0) or 0)
    min_score = cfg.get("min_score", 0)
    min_kills = cfg.get("min_kills", 2)          # multikill ...
    min_vehicles = cfg.get("min_vehicles", 1)    # ... eller kjoretoy
    def ok(f):
        m = meta(f)
        if not m: return True                     # manual clip without metadata: let it through
        if int(m.get("rating") or 0) < 0: return False    # marked "never post" in the clip browser
        if int(m.get("rating") or 0) > 0: return True     # marked "worth posting" - your call beats the rules
        return score_of(f) >= min_score and (m.get("kills", 0) >= min_kills or m.get("vehicles", 0) >= min_vehicles)
    nixed = [f for f in files if int(meta(f).get("rating") or 0) < 0]
    if nixed: print(f"{len(nixed)} clip(s) you marked as never-post are skipped.")
    skipped = [f for f in files if not ok(f)]
    files = sorted((f for f in files if ok(f)), key=score_of, reverse=True)

    # ---- dedup: samme kill (klokketid) fra to backtracks/opptak -> behold beste, de andre merkes for alltid ----
    tol = cfg.get("dedup_seconds", 5)
    def abs_ev(f):
        return meta(f).get("abs_events", [])
    def same(ea, eb):
        return any(abs(x - y) <= tol for x in ea for y in eb)
    taken = [e["abs_events"] for e in state["uploaded"].values() if isinstance(e, dict) and e.get("abs_events")]
    # gamle opplastinger mangler abs_events - bruk kilde+tidsrom fra filnavnet ("<kilde>-autoNN-AAA.A-BBB.B") som fallback
    def fname_range(name):
        m = re.match(r"(.+)-auto\d+-(\d+\.\d)-(\d+\.\d)", os.path.splitext(name)[0])
        return (m.group(1), float(m.group(2)), float(m.group(3))) if m else None
    taken_rng = [r for r in (fname_range(k) for k in state["uploaded"]) if r]
    dups = state.setdefault("duplicate", {})
    files = [f for f in files if os.path.basename(f) not in dups]
    # A clip that failed in a way retrying cannot fix would otherwise be picked again every night,
    # fail again, and burn one of the day's upload slots for good.
    # only the explicit flag - _note_failure decides what is worth another go, and a quota failure is
    # (it resets every day). Counting tries here as well would park those too.
    parked = {k for k, v in (state.get("failed") or {}).items()
              if isinstance(v, dict) and v.get("parked")}
    if parked:
        print(f"{len(parked)} clip(s) parked after failing - they are skipped. See \"failed\" in state.json.")
    files = [f for f in files if os.path.basename(f) not in parked]
    keep = []
    for f in files:                                  # files er sortert beste forst
        ev = abs_ev(f)
        r = fname_range(os.path.basename(f))
        if r and any(r[0] == t[0] and r[1] < t[2] and t[1] < r[2] for t in taken_rng):
            dups[os.path.basename(f)] = {"of": "already uploaded (same source/time range)", "at": datetime.datetime.now().isoformat()}
            continue
        if ev and any(same(ev, t) for t in taken):
            dups[os.path.basename(f)] = {"of": "already uploaded", "at": datetime.datetime.now().isoformat()}
            continue
        if ev and any(same(ev, abs_ev(k)) for k in keep):
            dups[os.path.basename(f)] = {"of": next(os.path.basename(k) for k in keep if same(ev, abs_ev(k))), "at": datetime.datetime.now().isoformat()}
            continue
        keep.append(f)
    if len(keep) != len(files):
        print(f"Dedup: {len(files)-len(keep)} clip(s) are the same kill as a better clip / already uploaded – skipped for good.")
    files = keep

    # ---- utlop: klipp som har ligget i ko lenger enn queue_max_age_days uten aa naa opp, pensjoneres (rydding sletter dem senere) ----
    # Utlop skal holde koen fersk naar det er mer enn nok aa ta av - aldri gjoere kanalen stille.
    # 11.12.2026 ble fem godkjente klipp (blant dem et 4-kill) pensjonert og slettet samme natt mens
    # koen ellers var tom. Naa: gamle klipp pensjoneres bare naar det er nok ferske til aa fylle
    # kveldens plasser, og et klipp du har merket "worth posting" gaar aldri ut.
    max_age = cfg.get("queue_max_age_days", 21) * 86400
    expired = state.setdefault("expired", {})
    tonight = A.max if A.max is not None else cfg.get("max_per_run", 10)
    wk_slots = cfg.get("weekend_publish_times")
    if A.max is None and wk_slots and datetime.date.today().weekday() in (4, 5, 6):
        tonight = max(tonight, len(wk_slots))
    def is_old(f):
        return time.time() - os.path.getmtime(f) > max_age and int(meta(f).get("rating") or 0) <= 0
    fresh = [f for f in files if not is_old(f)]
    old = [f for f in files if is_old(f)]
    if old and len(fresh) >= tonight:
        for f in old:
            expired[os.path.basename(f)] = {"at": datetime.datetime.now().isoformat(), "score": score_of(f)}
        print(f"Expired: {len(old)} clip(s) waited > {cfg.get('queue_max_age_days',21)} days and are retired "
              f"(they stay in Publish {cfg.get('cleanup', {}).get('uploaded_clip_days', 7)} more days): "
              + ", ".join(os.path.basename(f) for f in old))
        files = fresh
    elif old:
        print(f"{len(old)} clip(s) are older than {cfg.get('queue_max_age_days',21)} days, but there are not enough "
              f"new ones to fill tonight - they stay in the queue.")

    # ---- tom ko: slipp gjennom det beste enkeltkillet saa kanalen aldri staar stille ----
    if not files and skipped and cfg.get("fallback_single_when_empty", True):
        cand = [f for f in skipped if os.path.basename(f) not in dups and os.path.basename(f) not in expired]
        if cand:
            best = max(cand, key=score_of)
            print(f"Queue is empty – letting the best of the rest through as fallback: {os.path.basename(best)}")
            files = [best]
    json.dump(state, open(STATE, "w", encoding="utf-8"), indent=1)
    limit = A.max if A.max is not None else cfg.get("max_per_run", 10)
    # weekend: fill Saturday/Sunday slots. On Fri-Sun, upload as many as needed to cover the weekend list.
    wk = cfg.get("weekend_publish_times")
    if A.max is None and wk and datetime.date.today().weekday() in (4, 5, 6):
        limit = max(limit, len(wk))
    # The vehicle weight used to be tuned from view counts here. Removed 28.09.2026: measured over 17
    # uploads, no weighting of kills, vehicles or distance correlated with views (rank correlation
    # between -0.36 and +0.09), so the loop was fitting noise and quietly overriding the fixed weights.
    # Run 9-analyse-channel.cmd and look at the numbers yourself instead; when the channel is large
    # enough for the signal to be real, this is the place to put it back.
    def rank(f):
        # one formula only: kf_core and the app score clips the same way, so the queue here is in the
        # same order as the clip browser shows. Vehicle is worth 2 and that is fixed - see clip_score.
        m = meta(f)
        r = B.killclip.clip_score(B.killclip.solo_kills_of(m), m.get("vehicles", 0),
                                  m.get("max_dist_m", 0) or 0, m.get("len", 0) or 0)
        if m.get("clamped_start"): r -= 3   # file started mid-action - the kill itself may be missing, rank down
        if int(m.get("rating") or 0) > 0: r += 100   # you said this one is good: straight to the front
        return r
    files = sorted(files, key=rank, reverse=True)

    privacy = cfg.get("privacy", "private")
    times = cfg.get("publish_times") or []
    # planlagte tider fortsetter etter siste planlagte video (state.last_publish_at), saa to netter aldri deler samme slot
    start = None
    if state.get("last_publish_at"):
        try: start = max(datetime.datetime.fromisoformat(state["last_publish_at"]), datetime.datetime.now().astimezone())
        except Exception: start = None
    slots = next_slots(times, limit, start, cfg) if (privacy == "public" and times) else []
    print(f"{len(files)} short(s) qualify (>= {min_kills} kills or >= {min_vehicles} vehicles, score >= {min_score}); {len(skipped)} stay local (fewer than {min_kills} kills and no vehicle). Uploading up to {limit}, best first.")
    print(f"Visibility: {privacy}" + (f", scheduled at {', '.join(times)}" if slots else ""))
    for i, f in enumerate(files[:limit]):
        title, desc, tags, _ = meta_for(f, cfg, L)
        when = slots[i] if i < len(slots) else None
        print(f"-> [rank {rank(f):.1f}] {os.path.basename(f)}\n   {title}" + (f"\n   goes public {when:%a %d.%m %H:%M}" if when else ""))
        if A.dry: continue
        try:
            vid, st = upload(yt, f, title, desc, tags, cfg, when)
        except Exception as e:
            print(f"   ERROR: {e}")
            _note_failure(state, f, e)
            json.dump(state, open(STATE, "w", encoding="utf-8"), indent=1)
            if "quota" in str(e).lower(): print("Quota used up – trying again next run"); break
            continue
        got = st.get("privacyStatus", "?")
        state.get("failed", {}).pop(os.path.basename(f), None)
        state["uploaded"][os.path.basename(f)] = {"id": vid, "at": datetime.datetime.now().isoformat(), "title": title, "kind": "short",
                                                  "privacy": got, "publishAt": st.get("publishAt"), "abs_events": abs_ev(f)}
        json.dump(state, open(STATE, "w", encoding="utf-8"), indent=1)
        print(f"   OK  https://youtube.com/shorts/{vid}  (YouTube answered: {got}" + (f", publishAt {st['publishAt']}" if st.get("publishAt") else "") + ")")
        if when is not None: state["last_publish_at"] = when.isoformat()
        if privacy == "public" and got != "public" and not st.get("publishAt"):
            print("   WARNING: asked for public, but YouTube set", got, "– unverified API projects are locked to private. Check Studio / apply for an API audit.")

    # ---- recaps: normal 16:9 videos, oldest first, max_recaps_per_run per night ----
    recaps = sorted((f for f in glob.glob(os.path.join(recaps_dir, "*.mp4"))
                     if os.path.basename(f) not in state["uploaded"] and time.time() - os.path.getmtime(f) > min_age), key=os.path.getmtime)
    rlimit = cfg.get("max_recaps_per_run", 1)
    if recaps:
        print(f"{len(recaps)} recap(s) waiting in Recaps. Uploading up to {rlimit} as normal video(s).")
    rtime = cfg.get("recap_publish_time", "19:00")
    for f in recaps[:rlimit]:
        title, body = B.recap_meta(f, L)
        series = (cfg.get("series_tag") or "").strip()
        if series:
            n = int(state.get("series_n", 0)) + 1
            title = f"{series} #{n} – {title}"
        desc = (cfg.get("recap_description") or cfg.get("description", "")).strip()
        if body: desc = desc + "\n\n" + body
        tags = [t for t in cfg.get("tags", []) if t.lower() != "shorts"] + ["recap"]
        when = next_slots([rtime], 1)[0] if (privacy == "public" and rtime) else None
        print(f"-> recap {os.path.basename(f)}\n   {title}" + (f"\n   goes public {when:%a %d.%m %H:%M}" if when else ""))
        if A.dry: continue
        try:
            vid, st = upload(yt, f, title[:100], desc, tags, cfg, when)
        except Exception as e:
            print(f"   ERROR: {e}")
            _note_failure(state, f, e)
            json.dump(state, open(STATE, "w", encoding="utf-8"), indent=1)
            if "quota" in str(e).lower(): print("Quota used up – trying again next run"); break
            continue
        state.get("failed", {}).pop(os.path.basename(f), None)
        if series: state["series_n"] = int(state.get("series_n", 0)) + 1
        state["uploaded"][os.path.basename(f)] = {"id": vid, "at": datetime.datetime.now().isoformat(), "title": title, "kind": "recap",
                                                  "privacy": st.get("privacyStatus"), "publishAt": st.get("publishAt")}
        json.dump(state, open(STATE, "w", encoding="utf-8"), indent=1)
        print(f"   OK  https://youtu.be/{vid}  (YouTube answered: {st.get('privacyStatus','?')})")

if __name__ == "__main__":
    main()
