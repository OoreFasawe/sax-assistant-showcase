#!/usr/bin/env python3
"""Build step 6: weekly research — a bounded agent with web search (DESIGN.md §10).

    .venv/bin/python scripts/research.py             # run research; saves data/research/<date>.json
    .venv/bin/python scripts/research.py --dry-run   # show what it would ask, no API call

The model chooses what to search next based on what it finds (that's why this is an agent),
but it's bounded: at most MAX_SEARCHES web searches, one structured answer, and code checks
every finding before it's kept:
  - its URL must be one the search actually returned (no invented links);
  - "observation" is only what's visible; any "because…" belongs in "guess";
  - creators you rejected (watchlist.yaml status: rejected) are never suggested again.
Never blocks the brief: on any failure it saves nothing, says why, and exits 0.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import yaml

import profile_store
from ig_first_pull import load_env

ROOT = Path(__file__).resolve().parent.parent
WATCHLIST = ROOT / "watchlist.yaml"
RESEARCH = ROOT / "data" / "research"
TZ = ZoneInfo("America/Los_Angeles")
DEFAULT_MODEL = "gpt-6.1-sol"
MAX_SEARCHES = 12        # ~$0.01 each + ~10k tokens of page content each ≈ $0.35 a run
MAX_FINDINGS = 8
EXPLAINING = re.compile(r"\b(because|due to|which is why|that's why|so that|thanks to|works since)\b", re.I)

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["findings", "suggested_creators"],
    "properties": {
        "findings": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["creator", "ring", "url", "observation", "guess", "creator_size", "relevance"],
            "properties": {
                "creator": {"type": ["string", "null"]},
                "ring": {"type": "string", "enum": ["core", "adjacent", "format", "hashtag"]},
                "url": {"type": "string"},
                "observation": {"type": "string"},
                "guess": {"type": "string"},
                "creator_size": {"type": ["string", "null"]},
                "relevance": {"type": "string"},
            }}},
        "suggested_creators": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["handle", "platform", "ring", "why", "size", "url"],
            "properties": {
                "handle": {"type": "string"}, "platform": {"type": "string"},
                "ring": {"type": "string", "enum": ["core", "adjacent", "format"]},
                "why": {"type": "string"}, "size": {"type": ["string", "null"]},
                "url": {"type": "string"},
            }}},
    },
}

INSTRUCTIONS = f"""\
You research short-form video ideas for a saxophone content creator. You get their watchlist
(creators and hashtags, each with a "why"), their profile, and next week's slot. Use web search
to see what those creators and hashtags have been doing recently and what is working in the
niche. You have at most {MAX_SEARCHES} searches: spend them on the watchlist first, then on
what matters for next week's slot.

Return up to {MAX_FINDINGS} findings. Each finding:
- url: the exact page you saw it on (must come from your search results).
- observation: ONLY what is visibly there (format, hook, length, topic, view/like counts if
  shown). No explanations, no "because".
- guess: separately, why it might be working. This is a guess, say so plainly.
- creator_size: follower count with the platform if you saw it (e.g. "~1M on Instagram"), else null.
- relevance: one line on how it could apply to THIS creator, given their profile.
Prefer recent content (last few months). Skip anything you could not actually see.
Instagram pages are often not visible to search; use TikTok, YouTube, articles and interviews.

suggested_creators: 0–3 new creators worth watching that are NOT already on the watchlist and
NOT in rejected; each with a url where you saw them. Ideas must fit the profile (natural humour,
nothing cheesy); trends are input, not instructions.
"""


def norm_url(u):
    """Compare URLs without scheme, 'www.', query, fragment or trailing slash."""
    p = urlsplit((u or "").strip())
    return (p.netloc.lower().removeprefix("www.") + p.path.rstrip("/")).lower()


def load_watchlist():
    w = yaml.safe_load(WATCHLIST.read_text()) if WATCHLIST.exists() else {}
    creators = w.get("creators") or []
    return {
        "active": [c for c in creators if c.get("status") == "active"],
        "rejected": [c["handle"] for c in creators if c.get("status") == "rejected"],
        "known": {c["handle"].lower().lstrip("@") for c in creators},
        "hashtags": [h for h in (w.get("hashtags") or []) if h.get("status", "active") == "active"],
    }


def recent_topics(limit_runs=4):
    """What earlier runs already reported, so research looks for something new."""
    if not RESEARCH.exists():
        return []
    out = []
    for path in sorted(RESEARCH.glob("*.json"))[-limit_runs:]:
        for f in json.loads(path.read_text()).get("findings", []):
            out.append({"creator": f.get("creator"), "observation": f["observation"][:120]})
    return out


def build_request(watch, profile, slot):
    return {
        "today": datetime.now(TZ).date().isoformat(),
        "next_week_slot": slot,
        "watchlist": [{k: c.get(k) for k in ("handle", "platform", "ring", "why")} for c in watch["active"]],
        "hashtags": [{"tag": h["tag"], "why": h.get("why")} for h in watch["hashtags"]],
        "rejected_creators": watch["rejected"],
        "already_reported_recently": recent_topics(),
        "profile": {"characters": profile.get("characters"), "preferences": profile.get("preferences"),
                    "audience_hypotheses": profile.get("audience_hypotheses")},
    }


def sources_of(resp):
    """Every URL the search consulted or cited — the only URLs a finding may use."""
    urls = set()
    for item in resp.output:
        if item.type == "web_search_call":
            for s in (getattr(getattr(item, "action", None), "sources", None) or []):
                urls.add(norm_url(getattr(s, "url", None) or (s.get("url") if isinstance(s, dict) else "")))
        elif item.type == "message":
            for part in item.content:
                for a in getattr(part, "annotations", None) or []:
                    if getattr(a, "type", "") == "url_citation":
                        urls.add(norm_url(a.url))
    urls.discard("")
    return urls


LINK_MARKUP = re.compile(r"\s*\(?\[[^\]]*\]\(https?://[^)]*\)\)?")


def clean(text):
    """Drop inline '([site](url))' citations the model leaves in text; the URL is kept
    separately and rendered as a link by the brief."""
    return LINK_MARKUP.sub("", text or "").strip()


def check(result, sources, watch):
    """Keep only findings/suggestions code can vouch for. Returns (kept, dropped_reasons)."""
    kept = {"findings": [], "suggested_creators": []}
    dropped = []
    for f in result["findings"][:MAX_FINDINGS]:
        for k in ("observation", "guess", "relevance"):
            f[k] = clean(f[k])
        if norm_url(f["url"]) not in sources:
            dropped.append(f"finding dropped, URL not from the search: {f['url']}")
        elif EXPLAINING.search(f["observation"]):
            dropped.append(f"finding dropped, observation explains instead of describing: {f['observation'][:80]!r}")
        else:
            kept["findings"].append(f)
    rejected = {h.lower().lstrip("@") for h in watch["rejected"]}
    for c in result["suggested_creators"][:3]:
        c["why"] = clean(c["why"])
        h = c["handle"].lower().lstrip("@")
        if h in rejected:
            dropped.append(f"suggestion dropped, you rejected @{h}")
        elif h in watch["known"]:
            dropped.append(f"suggestion dropped, @{h} is already on the watchlist")
        elif norm_url(c["url"]) not in sources:
            dropped.append(f"suggestion dropped, URL not from the search: {c['url']}")
        else:
            kept["suggested_creators"].append(c)
    return kept, dropped


def run(model, api_key, request):
    from openai import OpenAI
    resp = OpenAI(api_key=api_key).responses.create(
        model=model, instructions=INSTRUCTIONS, reasoning={"effort": "medium"},
        tools=[{"type": "web_search"}], max_tool_calls=MAX_SEARCHES,
        include=["web_search_call.action.sources"],
        input=[{"role": "user", "content": json.dumps(request, ensure_ascii=False, default=str)}],
        text={"format": {"type": "json_schema", "name": "research", "schema": SCHEMA, "strict": True}})
    searches = sum(1 for o in resp.output if o.type == "web_search_call")
    return json.loads(resp.output_text), sources_of(resp), searches, resp.usage


def next_slot():
    """Same slot logic as the brief, so research looks at the right kind of video."""
    import sqlite3
    import brief, stats
    if not stats.DB.exists():
        return None
    conn = sqlite3.connect(stats.DB)
    _, slot, also_ok, _ = brief.next_week_slot(conn, profile_store.load_profile(), datetime.now(TZ).date())
    return {"slot": slot, "also_ok": also_ok}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    watch = load_watchlist()
    request = build_request(watch, profile_store.load_profile(), next_slot())
    print(f"Watching {len(watch['active'])} creators + {len(watch['hashtags'])} hashtag(s); "
          f"{len(watch['rejected'])} rejected; up to {MAX_SEARCHES} searches.")
    if args.dry_run:
        return
    env = load_env(ROOT / ".env")
    if not env.get("OPENAI_API_KEY"):
        print("No OPENAI_API_KEY; skipping research (the brief still runs).")
        return
    model = env.get("OPENAI_MODEL") or DEFAULT_MODEL
    try:
        result, sources, searches, usage = run(model, env["OPENAI_API_KEY"], request)
    except Exception as e:   # research is optional: never block the brief
        print(f"Research failed ({type(e).__name__}: {e}); skipping this week.", file=sys.stderr)
        return
    kept, dropped = check(result, sources, watch)
    today = datetime.now(TZ).date().isoformat()
    for i, f in enumerate(kept["findings"], 1):
        f["id"] = f"r{today.replace('-', '')}-{i}"
        f["seen"] = today
    RESEARCH.mkdir(parents=True, exist_ok=True)
    out = {"date": today, "model": model, "searches": searches, "sources_consulted": len(sources),
           **kept, "dropped": dropped,
           "usage": {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens},
           "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path = RESEARCH / f"{today}.json"
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
    cost = searches * 0.01 + (usage.input_tokens * 2 + usage.output_tokens * 10) / 1e6
    print(f"Saved {path.relative_to(ROOT)}: {len(kept['findings'])} findings, "
          f"{len(kept['suggested_creators'])} creator suggestion(s), {len(dropped)} dropped; "
          f"{searches} searches ≈ ${cost:.2f}")
    for d in dropped:
        print("  -", d)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:   # e.g. a typo in watchlist.yaml: report it, but never block the brief
        print(f"Research skipped: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(0)
