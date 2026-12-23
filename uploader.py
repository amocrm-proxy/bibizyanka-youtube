"""Bibizyanka -> YouTube auto-uploader.

Reads the content plan (JSON on Google Drive, fallback plan.json in repo),
finds posts with the "yt" channel due in the next WINDOW_HOURS hours,
and uploads each video as a scheduled premiere: private + publishAt.
Videos already on the channel (same title, same publish date) are skipped.
"""
import datetime as dt
import json
import os
import sys
import tempfile
import urllib.parse
import urllib.request
import uuid

TZ = dt.timezone(dt.timedelta(hours=5))  # Asia/Almaty
WINDOW_HOURS = int(os.environ.get("WINDOW_HOURS", "72"))
MIN_LEAD_MIN = 20  # YouTube needs publishAt in the future
PLAN_ID = os.environ.get("PLAN_DRIVE_ID", "")  # empty = plan.json from this repo (main source)
DRY = os.environ.get("DRY_RUN") == "1"
API = "https://www.googleapis.com/youtube/v3"


def http(url, data=None, headers=None, method=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=600) as r:
        return r.read()


def token():
    body = urllib.parse.urlencode({
        "client_id": os.environ["YT_CLIENT_ID"],
        "client_secret": os.environ["YT_CLIENT_SECRET"],
        "refresh_token": os.environ["YT_REFRESH_TOKEN"],
        "grant_type": "refresh_token",
    }).encode()
    return json.loads(http("https://oauth2.googleapis.com/token", body))["access_token"]


def drive_url(fid):
    return f"https://drive.google.com/uc?export=download&id={fid}"


def load_plan():
    if not PLAN_ID:
        print("plan: repo plan.json")
        return json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "plan.json"), encoding="utf-8"))
    try:
        raw = http(drive_url(PLAN_ID))
        plan = json.loads(raw)
        print("plan: Google Drive", PLAN_ID)
        return plan
    except Exception as e:  # noqa: BLE001
        print("plan from Drive failed:", e, "-> using plan.json")
        return json.load(open(os.path.join(os.path.dirname(__file__), "plan.json"), encoding="utf-8"))


def existing(a):
    """(title, YYYY-MM-DD local) for recent channel uploads incl. scheduled."""
    h = {"Authorization": f"Bearer {a}"}
    ch = json.loads(http(f"{API}/channels?part=contentDetails&mine=true", headers=h))
    pl = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    items = json.loads(http(f"{API}/playlistItems?part=contentDetails&maxResults=50&playlistId={pl}", headers=h))
    ids = ",".join(i["contentDetails"]["videoId"] for i in items.get("items", []))
    out = set()
    if not ids:
        return out
    vids = json.loads(http(f"{API}/videos?part=snippet,status&id={ids}", headers=h))
    for v in vids.get("items", []):
        when = v["status"].get("publishAt") or v["snippet"]["publishedAt"]
        d = dt.datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(TZ).date().isoformat()
        out.add((v["snippet"]["title"].strip(), d))
    return out


def upload(a, path, post, publish_at):
    meta = {
        "snippet": {
            "title": post["yt_title"][:100],
            "description": post.get("yt", "")[:4900],
            "categoryId": "27",
            "defaultLanguage": "kk",
            "defaultAudioLanguage": "kk",
        },
        "status": {
            "privacyStatus": "private",
            "publishAt": publish_at,
            "selfDeclaredMadeForKids": True,
            "embeddable": True,
        },
    }
    b = uuid.uuid4().hex
    video = open(path, "rb").read()
    body = (
        f"--{b}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
        + json.dumps(meta, ensure_ascii=False).encode()
        + f"\r\n--{b}\r\nContent-Type: video/mp4\r\n\r\n".encode()
        + video
        + f"\r\n--{b}--\r\n".encode()
    )
    url = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=multipart&part=snippet,status"
    r = http(url, body, {"Authorization": f"Bearer {a}", "Content-Type": f"multipart/related; boundary={b}"}, "POST")
    return json.loads(r)


def main():
    plan = load_plan()
    now = dt.datetime.now(TZ)
    a = token()
    have = existing(a)
    due = []
    for p in plan["posts"]:
        if "yt" not in p.get("channels", []) or not p.get("yt_title"):
            continue
        t = dt.datetime.fromisoformat(f"{p['date']}T{p['time']}:00").replace(tzinfo=TZ)
        if now + dt.timedelta(minutes=MIN_LEAD_MIN) <= t <= now + dt.timedelta(hours=WINDOW_HOURS):
            due.append((t, p))
    print(f"now {now:%d/%m/%Y %H:%M}, due in window: {len(due)}")
    fails = 0
    for t, p in sorted(due, key=lambda x: x[0]):
        key = (p["yt_title"][:100].strip(), p["date"])
        tag = f"{t:%d/%m/%Y %H:%M} {p.get('label', '')}"
        if key in have:
            print("skip (already on channel):", tag)
            continue
        if DRY:
            print("would upload:", tag)
            continue
        try:
            with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
                f.write(http(drive_url(p["drive_id"])))
                path = f.name
            if os.path.getsize(path) < 100_000:
                raise RuntimeError("Drive returned no video (file too small)")
            pub = t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            j = upload(a, path, p, pub)
            print("uploaded:", tag, "->", j.get("id"), j.get("status", {}).get("publishAt"))
            have.add(key)
        except Exception as e:  # noqa: BLE001
            fails += 1
            print("FAILED:", tag, e)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
