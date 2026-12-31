"""Publish date-wise Instagram posts from antigravity-posts/<date>/ (Instagram API when the
SAMADHAN_IG_TOKEN secret exists, otherwise Windsor).

A folder holds caption.txt plus either reel.mp4 (published as a Reel) or
slide_*.jpg (published as a carousel). A post is due at its folder's IST time
(see post_time) and is caught up for CATCHUP_HOURS if a run comes late.
The .posted marker stops a post from ever being published twice.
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

WINDSOR_MCP_URL = "https://mcp.windsor.ai/"
IG_ACCOUNT_ID = "17841403896270316"
REPO_SLUG = os.environ.get("GITHUB_REPOSITORY", "samuls/ramadastatva-media")
BRANCH = "main"
IST = timezone(timedelta(hours=5, minutes=30))
CATCHUP_HOURS = 14
MAX_WAIT_HOURS = 5
ROOT = Path("antigravity-posts")
UPLOAD_URL = "https://connectors.windsor.ai/instagram/actions"


class UnknownOutcome(RuntimeError):
    """The publish call was sent but we cannot tell whether the post is live."""


def post_time(day: str) -> datetime:
    """7:00 PM IST from 1 January 2027; 9:00 AM for the older folders."""
    hour = 19 if day >= "2027-01-01" else 9
    return datetime.strptime(day, "%Y-%m-%d").replace(hour=hour, tzinfo=IST)


def pending(day: str) -> bool:
    return (ROOT / day).is_dir() and not (ROOT / day / ".posted").exists()


def due_dates(now: datetime) -> list[str]:
    if now.hour < 6:  # never publish in the middle of the night
        return []
    days = [(now - timedelta(days=1)).strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d")]
    return [d for d in days if pending(d) and post_time(d) <= now <= post_time(d) + timedelta(hours=CATCHUP_HOURS)]


def wait_for_today() -> int:
    """Started early? Sleep until today's post is due, so it goes out on time."""
    now = datetime.now(IST)
    day = now.strftime("%Y-%m-%d")
    left = (post_time(day) - now).total_seconds()
    if pending(day) and 0 < left <= MAX_WAIT_HOURS * 3600:
        print(f"{day} is due at {post_time(day):%H:%M} IST. Waiting {left / 60:.0f} min...", flush=True)
        time.sleep(left + 5)
    else:
        print(f"{now:%Y-%m-%d %H:%M} IST: no need to wait.")
    return 0


def upload_video(api_key: str, path: Path) -> str | None:
    """Give Windsor the file and return its temporary link. Publishes nothing."""
    boundary = "----ghactions" + os.urandom(12).hex()
    body = b""
    for name, value in (("account", IG_ACCOUNT_ID), ("action", "upload_video"), ("params", "{}")):
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    body += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
        "Content-Type: video/mp4\r\n\r\n"
    ).encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"{UPLOAD_URL}?api_key={api_key}",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").replace(api_key, "***")
        print(f"Video upload failed (HTTP {exc.code}): {detail[:300]}")
        return None
    except OSError as exc:
        print(f"Video upload failed: {type(exc).__name__}")
        return None

    def links(node):
        if isinstance(node, dict):
            for v in node.values():
                yield from links(v)
        elif isinstance(node, list):
            for v in node:
                yield from links(v)
        elif isinstance(node, str) and node.startswith("https://"):
            yield node

    try:
        payload = json.loads(text)
    except ValueError:
        payload = {}
    found = next(links(payload), None)
    if not found:
        print(f"Video upload gave no link: {text.replace(api_key, '***')[:300]}")
    return found


def mcp_request(api_key: str, payload: dict, session_id: str | None = None, timeout: int = 60) -> tuple[int, dict | None, str | None]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session_id:
        headers["mcp-session-id"] = session_id

    req = urllib.request.Request(
        WINDSOR_MCP_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            sid = resp.headers.get("mcp-session-id") or session_id
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if not raw:
                return status, None, sid
            # Handle SSE ("event: message\ndata: {...}") or plain JSON
            for line in raw.splitlines():
                if line.startswith("data:"):
                    raw_json = line[5:].strip()
                    if raw_json:
                        return status, json.loads(raw_json), sid
            return status, json.loads(raw), sid
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {err_body}") from exc


def call_publish(api_key: str, action: str, params: dict) -> dict:
    # 1. MCP initialize
    _, init_resp, sid = mcp_request(
        api_key,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "github-actions-scheduler", "version": "1.0"},
            },
        },
    )
    if init_resp and "error" in init_resp:
        raise RuntimeError(f"MCP initialize failed: {init_resp['error']}")

    # 2. notifications/initialized
    mcp_request(api_key, {"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)

    # 3. tools/call -> execute_action
    try:
        _, call_resp, _ = mcp_request(
            api_key,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "execute_action",
                    "arguments": {
                        "connector": "instagram",
                        "account": IG_ACCOUNT_ID,
                        "action": action,
                        "params": params,
                    },
                },
            },
            sid,
            timeout=600,
        )
    except RuntimeError as exc:
        if str(exc).startswith("HTTP 5"):
            raise UnknownOutcome(str(exc)[:300]) from None
        raise
    except (OSError, ValueError) as exc:  # timeout, dropped connection, cut-off answer
        raise UnknownOutcome(f"{type(exc).__name__}: {exc}") from None

    if not call_resp:
        raise UnknownOutcome("empty answer")
    if "error" in call_resp:
        raise RuntimeError(f"MCP execute_action failed: {call_resp}")
    result = call_resp.get("result", {})
    text = json.dumps(result, ensure_ascii=False)
    # Windsor can report a failure with isError=false, so look at the answer itself.
    failed = result.get("isError") or (result.get("structuredContent") or {}).get("error") or "Error calling tool" in text
    if not failed and "Published" not in text:
        raise UnknownOutcome(text[:300])
    if failed:
        if any(w in text.lower() for w in ("timeout", "timed out", "still processing")):
            raise UnknownOutcome(text[:300])
        raise RuntimeError(f"Instagram publish returned error: {text[:600]}")
    return result


def graph(method: str, path: str, params: dict) -> dict:
    """Instagram's own API. An "IG..." token belongs to graph.instagram.com."""
    token = os.environ["IG_TOKEN"].strip()
    host = "graph.instagram.com" if token.startswith("IG") else "graph.facebook.com"
    data = urllib.parse.urlencode({**params, "access_token": token})
    url = f"https://{host}/v26.0/{path}"
    if method == "GET":
        req = urllib.request.Request(f"{url}?{data}")
    else:
        req = urllib.request.Request(url, data=data.encode(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace").replace(token, "***")
        raise RuntimeError(f"{method} {path}: HTTP {exc.code}: {body[:400]}") from None


def graph_publish(reel: bool, media: list[str], caption: str, dry_run: bool) -> dict | None:
    user = "me" if os.environ["IG_TOKEN"].strip().startswith("IG") else IG_ACCOUNT_ID
    name = graph("GET", user, {"fields": "username"}).get("username")
    if name != "samadhan.nirali":
        raise RuntimeError(f"The token belongs to @{name}, not @samadhan.nirali. Nothing was posted.")
    if dry_run:
        print(f"Instagram token OK for @{name}.")
        return None

    def wait_ready(cid: str) -> None:
        for _ in range(90):
            status = graph("GET", cid, {"fields": "status_code"}).get("status_code")
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Instagram could not process the media ({status}).")
            time.sleep(10)
        raise RuntimeError("Instagram is still processing the media. Nothing was posted.")

    if reel:
        params = {"media_type": "REELS", "video_url": media[0], "caption": caption, "share_to_feed": "true"}
    else:
        children = [graph("POST", f"{user}/media", {"image_url": u, "is_carousel_item": "true"})["id"] for u in media]
        for child in children:
            wait_ready(child)
        params = {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption}
    container = graph("POST", f"{user}/media", params)["id"]
    wait_ready(container)
    try:
        return {"via": "instagram-api", "media_id": graph("POST", f"{user}/media_publish", {"creation_id": container})["id"]}
    except Exception as exc:  # the post can be live even when this last call fails
        raise UnknownOutcome(str(exc)) from None


def publish(api_key: str, post_date: str, dry_run: bool) -> None:
    post_dir = ROOT / post_date
    posted_marker = post_dir / ".posted"
    raw = f"https://raw.githubusercontent.com/{REPO_SLUG}/{BRANCH}/{ROOT}/{post_date}"
    caption_file = post_dir / "caption.txt"
    caption = caption_file.read_text(encoding="utf-8").strip() if caption_file.exists() else ""
    reel = post_dir / "reel.mp4"
    direct = bool(os.environ.get("IG_TOKEN", "").strip())  # else fall back to Windsor

    if reel.exists():
        kind, media = "reel", [f"{raw}/reel.mp4"]
        link = None if direct else upload_video(api_key, reel)
        if not direct:
            print(f"Reel {post_date}: video upload {'OK' if link else 'not available, using the GitHub link'}.")
        action, params = "create_video_post", {"video_url": link or media[0], "caption": caption}
    else:
        slides = sorted(post_dir.glob("slide_*.jpg"))
        if len(slides) < 2:
            raise RuntimeError(f"Need reel.mp4 or at least 2 slides in {post_dir}, found {len(slides)}.")
        kind, media = "carousel", [f"{raw}/{s.name}" for s in slides]
        action, params = "create_carousel_post", {"image_urls": media, "caption": caption}

    if dry_run:
        if direct:
            graph_publish(reel.exists(), media, caption, True)
        print(f"DRY RUN {post_date}: would publish a {kind} ({len(media)} file(s), caption {len(caption)} chars).")
        return

    print(f"Publishing {kind} for {post_date}...", flush=True)
    marker = {"post_date": post_date, "type": kind, "media_urls": media}
    unknown = None
    try:
        if direct:
            marker["result"] = graph_publish(reel.exists(), media, caption, False)
        else:
            marker["result"] = call_publish(api_key, action, params)
    except UnknownOutcome as exc:
        # It may be live. Mark it, so that no later run can post it twice.
        unknown = marker["unknown_outcome"] = str(exc)
    marker["published_at_utc"] = datetime.now(timezone.utc).isoformat()
    posted_marker.write_text(json.dumps(marker, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if unknown:
        raise RuntimeError(
            f"No clear answer for {post_date} ({unknown}). Check Instagram. "
            f"If the post is not there, delete {posted_marker} and run again with this date."
        )
    print(f"Successfully published {post_date}! Marker written to {posted_marker}.")


def main() -> int:
    if "--wait" in sys.argv:
        return wait_for_today()

    api_key = os.environ.get("WINDSOR_API_KEY", "").strip()
    if not api_key and not os.environ.get("IG_TOKEN", "").strip():
        print("ERROR: add the secret SAMADHAN_IG_TOKEN (or WINDSOR_API_KEY).", file=sys.stderr)
        return 1

    dry_run = os.environ.get("DRY_RUN", "").strip().lower() == "true"
    asked = os.environ.get("POST_DATE", "").strip()
    now = datetime.now(IST)
    if asked:
        datetime.strptime(asked, "%Y-%m-%d")
        if not pending(asked):
            print(f"{asked}: no folder, or already published. Skipping.")
            return 0
        days = [asked]
    else:
        days = due_dates(now)
        if not days:
            print(f"{now:%Y-%m-%d %H:%M} IST: nothing due. Skipping.")
            return 0

    failed = 0
    for day in days:
        try:
            publish(api_key, day, dry_run)
        except Exception as exc:  # a red run makes GitHub email the owner
            failed += 1
            print(f"FAILED {day}: {str(exc).replace(api_key or '\0', '***')}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
