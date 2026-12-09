"""@ramadastatva carousel auto-post (separate from auto-post-instagram.yml / antigravity-posts).

Reads autopost/schedule.json and publishes any entry whose time (IST) has
arrived within the last WINDOW_HOURS, using the Instagram Graph API.

Safety:
- Never writes to the repo (no commits), so it cannot clash with other workflows.
- Before publishing, checks the account's latest posts; if the caption's first
  line is already there, it skips (so a post is never published twice, even if
  Claude or another process already posted it).
- Does nothing unless repo variable RAMADASTATVA_AUTOPOST is "true"
  (otherwise it only prints what it would do).
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
REPO = os.environ.get("GITHUB_REPOSITORY", "samuls/ramadastatva-media")
RAW = f"https://raw.githubusercontent.com/{REPO}/main"
GRAPH = (os.environ.get("IG_GRAPH_BASE", "").strip() or "https://graph.facebook.com/v26.0").rstrip("/")
TOKEN = os.environ.get("IG_ACCESS_TOKEN", "").strip()
USER_ID = os.environ.get("IG_USER_ID", "").strip()
ENABLED = os.environ.get("AUTOPOST_ENABLED", "").strip().lower() == "true"
WINDOW_HOURS = float(os.environ.get("WINDOW_HOURS", "6"))
FORCE_DATE = os.environ.get("FORCE_DATE", "").strip()


def api(method: str, path: str, params: dict) -> dict:
    params = {**params, "access_token": TOKEN}
    data = urllib.parse.urlencode(params).encode()
    url = f"{GRAPH}/{path}"
    if method == "GET":
        req = urllib.request.Request(f"{url}?{data.decode()}")
    else:
        req = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace").replace(TOKEN, "***")
        raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {body}") from None


def read_caption(path: Path) -> str:
    t = path.read_text(encoding="utf-8-sig").replace("\r", "")
    cap = t.split("========== CAPTION (copy करा) ==========")[1]
    cap, tags = cap.split("========== HASHTAGS ==========")
    tags = tags.strip().split("\n==========")[0].strip()
    return cap.strip() + ("\n\n" + tags if tags else "")


def first_line(s: str) -> str:
    return (s or "").strip().splitlines()[0].strip() if (s or "").strip() else ""


def already_posted(caption: str) -> bool:
    recent = api("GET", f"{USER_ID}/media", {"fields": "caption", "limit": 15}).get("data", [])
    key = first_line(caption)
    return any(first_line(m.get("caption", "")) == key for m in recent)


def wait_ready(container_id: str) -> None:
    for _ in range(30):
        st = api("GET", container_id, {"fields": "status_code"}).get("status_code")
        if st == "FINISHED":
            return
        if st in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"container {container_id} status {st}")
        time.sleep(5)
    raise RuntimeError(f"container {container_id} not ready in time")


def publish(entry: dict) -> str:
    folder = entry["folder"]
    urls = [f"{RAW}/{folder}/{name}" for name in entry["slides"]]
    caption = read_caption(Path(folder) / entry.get("caption_file", "caption_hashtags_keywords.txt"))
    if already_posted(caption):
        print(f"SKIP {entry['date']}: already on Instagram.")
        return "skipped"
    if not ENABLED:
        print(f"DRY RUN {entry['date']}: would post {len(urls)} slides from {folder}.")
        return "dry-run"
    children = []
    for u in urls:
        c = api("POST", f"{USER_ID}/media", {"image_url": u, "is_carousel_item": "true"})["id"]
        children.append(c)
    for c in children:
        wait_ready(c)
    parent = api("POST", f"{USER_ID}/media",
                 {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption})["id"]
    wait_ready(parent)
    try:
        api("POST", f"{USER_ID}/media_publish", {"creation_id": parent})
    except RuntimeError as e:
        # Publish sometimes errors even though the post went live: check first.
        time.sleep(20)
        if already_posted(caption):
            print(f"Publish returned an error but the post is live: {e}")
        else:
            raise
    print(f"POSTED {entry['date']} {entry.get('topic','')}")
    return "posted"


def main() -> int:
    if not TOKEN or not USER_ID:
        print("Secrets IG_ACCESS_TOKEN / IG_USER_ID are not set yet. Nothing to do.")
        return 0
    print(f"Mode: {'LIVE (will publish)' if ENABLED else 'DRY RUN (RAMADASTATVA_AUTOPOST not true)'}")
    sched = json.loads(Path("autopost/schedule.json").read_text(encoding="utf-8"))
    now = datetime.now(IST)
    due = []
    for e in sched["posts"]:
        when = datetime.fromisoformat(f"{e['date']}T{e['time']}:00").replace(tzinfo=IST)
        if FORCE_DATE:
            if e["date"] == FORCE_DATE:
                due.append(e)
        elif when <= now <= when + timedelta(hours=WINDOW_HOURS):
            due.append(e)
    if not due:
        print(f"{now:%Y-%m-%d %H:%M} IST: nothing due.")
        return 0
    failed = 0
    for e in due:
        try:
            publish(e)
        except Exception as ex:  # report and fail the run so GitHub emails the owner
            failed += 1
            print(f"FAILED {e['date']}: {ex}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
