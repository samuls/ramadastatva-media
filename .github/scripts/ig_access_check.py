"""Read-only: which Instagram accounts can the saved token reach? Prints no secrets."""
import json, os, urllib.error, urllib.parse, urllib.request

T = os.environ.get("IG_ACCESS_TOKEN", "").strip()
BASE = (os.environ.get("IG_GRAPH_BASE", "").strip() or "https://graph.facebook.com/v26.0").rstrip("/")
print("host:", urllib.parse.urlparse(BASE).netloc)


def get(path, **p):
    q = urllib.parse.urlencode({**p, "access_token": T})
    try:
        with urllib.request.urlopen(f"{BASE}/{path}?{q}", timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"error": e.read().decode(errors="replace").replace(T, "***")[:300]}


print("samadhan.nirali:", get("17841403896270316", fields="username"))
print("samadhan.nirali limit:", get("17841403896270316/content_publishing_limit", fields="quota_usage"))
if "facebook" in BASE:
    acc = get("me/accounts", fields="name,instagram_business_account{username}")
    print("pages:", [(a.get("name"), (a.get("instagram_business_account") or {}).get("username")) for a in acc.get("data", [])] or acc)
    print("permissions:", [p["permission"] for p in get("me/permissions").get("data", []) if p["status"] == "granted"])
