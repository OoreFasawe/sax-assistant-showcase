"""Build step 1: one-time, read-only pull of your Instagram media + lifetime insights.

Usage (from the repo root):
    python3 scripts/ig_first_pull.py                  # every post's insights
    python3 scripts/ig_first_pull.py --recent-days 31 # insights only for posts < 31 days old
                                                      # (the daily job; DESIGN.md §11)

Reads IG_ACCESS_TOKEN and IG_USER_ID from .env. Writes data/raw/ig_pull_<UTC timestamp>.json.
Standard library only, so there is nothing to install yet.

Polite by design (see DESIGN.md §11): one call at a time with a pause between calls,
reads Meta's usage header after every call, and stops instead of retrying when told to.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# New Meta apps only get "Instagram API with Unified login" (system-user token, no Facebook Page),
# which is served from graph.facebook.com. Unversioned paths use the app's default API version.
BASE = "https://graph.facebook.com"
PAUSE_S = 1.0  # spread calls out; we only make a few dozen, so speed doesn't matter
USAGE_STOP_PCT = 75  # stop well before Meta's limit rather than at it

# Metric names from Meta's media-insights reference (verified 2026-11-07).
# Some may still be rejected for a given account/post; the script detects that and
# records it instead of failing, because "which metrics actually work" is part of what step 1 verifies.
REELS_METRICS = [
    "views", "reach", "saved", "shares", "likes", "comments", "total_interactions",
    "ig_reels_avg_watch_time", "ig_reels_video_view_total_time", "reels_skip_rate",
]
FEED_METRICS = ["views", "reach", "saved", "shares", "likes", "comments", "total_interactions"]

MEDIA_FIELDS = "id,caption,media_type,media_product_type,timestamp,permalink"


class StopPolitely(Exception):
    """Raised when Meta signals (or we predict) rate limiting. We stop; we never hammer."""


class ApiError(Exception):
    def __init__(self, code, message):
        super().__init__(f"[{code}] {message}")
        self.code = code


def load_env(path):
    """Tiny .env reader (no python-dotenv). In GitHub Actions there is no .env: secrets arrive
    as environment variables, so those are the base and a local .env overrides them."""
    env = dict(os.environ)
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    return env


max_usage_seen = 0


def check_usage(headers):
    # Header shape: {"<business_id>": [{"type": ..., "call_count": %, "total_cputime": %,
    #                 "total_time": %, "estimated_time_to_regain_access": minutes}]}
    global max_usage_seen
    raw = headers.get("X-Business-Use-Case-Usage")
    if not raw:
        return
    for entries in json.loads(raw).values():
        for e in entries:
            pct = max(e.get("call_count", 0), e.get("total_cputime", 0), e.get("total_time", 0))
            max_usage_seen = max(max_usage_seen, pct)
            if pct >= USAGE_STOP_PCT or e.get("estimated_time_to_regain_access", 0) > 0:
                raise StopPolitely(
                    f"usage at {pct}% (regain in {e.get('estimated_time_to_regain_access', 0)} min)"
                )


def get(url):
    """GET a full URL. Never prints the URL, because it contains the token."""
    time.sleep(PAUSE_S)
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            check_usage(resp.headers)
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        check_usage(e.headers)
        try:
            err = json.loads(e.read()).get("error", {})
        except ValueError:
            err = {}
        code = err.get("code", e.code)
        if code in (4, 17, 32, 613, 80002):  # Meta's throttling codes: stop, don't retry
            raise StopPolitely(f"rate limited (code {code})")
        raise ApiError(code, err.get("message", str(e)))


def api(path, token, **params):
    params["access_token"] = token
    return get(f"{BASE}/{path}?{urllib.parse.urlencode(params)}")


def parse_insights(resp):
    out = {}
    for item in resp.get("data", []):
        if item.get("values"):
            out[item["name"]] = item["values"][0].get("value")
        elif "total_value" in item:
            out[item["name"]] = item["total_value"].get("value")
    return out


def fetch_insights(media_id, metrics, token, unsupported, errors):
    """Ask for all metrics at once. If Meta rejects the batch, probe each metric once to learn
    which ones are unsupported, then remember that so later posts use one call again."""
    wanted = [m for m in metrics if m not in unsupported]
    if not wanted:
        return {}
    try:
        return parse_insights(api(f"{media_id}/insights", token, metric=",".join(wanted)))
    except ApiError:
        result = {}
        for m in wanted:
            try:
                result.update(parse_insights(api(f"{media_id}/insights", token, metric=m)))
            except ApiError as e:
                unsupported.add(m)
                errors[m] = str(e)
        return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--recent-days", type=int, default=None,
                    help="only fetch insights for posts younger than this; the media list is "
                         "still complete, so new posts are always detected")
    args = ap.parse_args()
    cutoff = None
    if args.recent_days is not None:
        cutoff = datetime.now(timezone.utc).timestamp() - args.recent_days * 86400
    env = load_env(ROOT / ".env")
    token, ig_id = env.get("IG_ACCESS_TOKEN"), env.get("IG_USER_ID")
    if not token or not ig_id:
        sys.exit("IG_ACCESS_TOKEN or IG_USER_ID missing: copy .env.example to .env and fill both in.")

    out = {"pulled_at": datetime.now(timezone.utc).isoformat(), "source": "ig_api_instagram_login",
           "account": None, "media": [], "unsupported_metrics": {}, "stopped_early": None}
    unsupported = {"REELS": set(), "FEED": set()}

    try:
        # A system-user token's "me" is the system user, not your Instagram account,
        # so we address the Instagram account by its ID instead.
        out["account"] = api(ig_id, token, fields="id,username,media_count,followers_count")
        print(f"Account: @{out['account'].get('username')}, {out['account'].get('media_count')} posts, "
              f"{out['account'].get('followers_count')} followers")

        page = api(f"{ig_id}/media", token, fields=MEDIA_FIELDS, limit=50)
        while True:
            for m in page.get("data", []):
                kind = "REELS" if m.get("media_product_type") == "REELS" else "FEED"
                posted = datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00")).timestamp()
                if cutoff is not None and posted < cutoff:
                    # Past day 30 its numbers barely move; skip the call (polite by design).
                    m["insights_skipped"] = True
                    out["media"].append(m)
                    continue
                errors = {}
                m["insights"] = fetch_insights(
                    m["id"], REELS_METRICS if kind == "REELS" else FEED_METRICS,
                    token, unsupported[kind], errors)
                m["insight_errors"] = errors
                out["media"].append(m)
                print(f"  {m.get('timestamp', '')[:10]}  {kind:5}  {(m.get('caption') or '')[:40]!r}")
            next_url = page.get("paging", {}).get("next")
            if not next_url:
                break
            page = get(next_url)
    except StopPolitely as e:
        out["stopped_early"] = str(e)
        print(f"\nStopped politely: {e}. Partial results saved; rerun later.")
    except ApiError as e:
        out["stopped_early"] = str(e)
        print(f"\nAPI error: {e}")

    out["recent_days"] = args.recent_days
    out["unsupported_metrics"] = {k: sorted(v) for k, v in unsupported.items()}
    dest = ROOT / "data" / "raw" / f"ig_pull_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2))

    print(f"\nSaved {len(out['media'])} posts -> {dest.relative_to(ROOT)}")
    print(f"Unsupported metrics: {out['unsupported_metrics']}")
    print(f"Peak rate-limit usage seen: {max_usage_seen}%")
    if out["stopped_early"]:
        sys.exit(1)   # partial data is saved, but the scheduled job should alert you


if __name__ == "__main__":
    main()
