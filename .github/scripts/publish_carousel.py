"""Publish a date-wise Instagram carousel from antigravity-posts/<date>/ via Windsor MCP."""

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

WINDSOR_MCP_URL = "https://mcp.windsor.ai/"
IG_ACCOUNT_ID = "17841403896270316"
REPO_SLUG = os.environ.get("GITHUB_REPOSITORY", "samuls/ramadastatva-media")
BRANCH = "main"


def get_ist_today() -> str:
    ist = timezone(timedelta(hours=5, minutes=30))
    return datetime.now(ist).strftime("%Y-%m-%d")


def mcp_request(api_key: str, payload: dict, session_id: str | None = None) -> tuple[int, dict | None, str | None]:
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
        with urllib.request.urlopen(req, timeout=60) as resp:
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


def main() -> int:
    api_key = os.environ.get("WINDSOR_API_KEY", "").strip()
    if not api_key:
        print("ERROR: WINDSOR_API_KEY secret is missing.", file=sys.stderr)
        return 1

    post_date = os.environ.get("POST_DATE", "").strip() or get_ist_today()
    post_dir = Path("antigravity-posts") / post_date
    posted_marker = post_dir / ".posted"

    if not post_dir.is_dir():
        print(f"No post folder for {post_date} ({post_dir}). Skipping.")
        return 0

    if posted_marker.exists():
        print(f"Post for {post_date} already published ({posted_marker}). Skipping.")
        return 0

    slides = sorted(post_dir.glob("slide_*.jpg"))
    if len(slides) < 2:
        print(f"ERROR: Need at least 2 slides in {post_dir}, found {len(slides)}.", file=sys.stderr)
        return 1

    caption_file = post_dir / "caption.txt"
    caption = caption_file.read_text(encoding="utf-8").strip() if caption_file.exists() else ""

    image_urls = [
        f"https://raw.githubusercontent.com/{REPO_SLUG}/{BRANCH}/antigravity-posts/{post_date}/{s.name}"
        for s in slides
    ]
    print(f"Publishing {len(image_urls)} slides for {post_date}...")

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

    # 3. tools/call -> execute_action(create_carousel_post)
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
                    "action": "create_carousel_post",
                    "params": {
                        "image_urls": image_urls,
                        "caption": caption,
                    },
                },
            },
        },
        sid,
    )

    if not call_resp or "error" in call_resp:
        raise RuntimeError(f"MCP execute_action failed: {call_resp}")

    result = call_resp.get("result", {})
    if result.get("isError"):
        raise RuntimeError(f"Instagram publish returned error: {result}")

    posted_marker.write_text(
        json.dumps(
            {
                "published_at_utc": datetime.now(timezone.utc).isoformat(),
                "post_date": post_date,
                "image_urls": image_urls,
                "result": result,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"Successfully published {post_date}! Marker written to {posted_marker}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
