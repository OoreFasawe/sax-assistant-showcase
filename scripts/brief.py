#!/usr/bin/env python3
"""Build step 4: weekly brief writer (DESIGN.md §7–9).

Code computes every number (scripts/stats.py); the LLM only arranges and interprets them.
The model must return a fixed JSON structure; a validator then checks it and sends the
problems back for a fix (at most MAX_RETRIES times) before anything is saved.

    .venv/bin/python scripts/brief.py              # write briefs/<date>.md (+ .json, .summary.txt)
    .venv/bin/python scripts/brief.py --dry-run    # build the request, don't call the API
    .venv/bin/python scripts/brief.py --validate briefs/<date>.json   # re-check a saved brief

Needs OPENAI_API_KEY in .env (OPENAI_MODEL optional, default below).
"""
import argparse
import json
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import creative
import profile_store

import stats
from ig_first_pull import load_env

ROOT = Path(__file__).resolve().parent.parent
BRIEFS = ROOT / "briefs"
IDEAS = ROOT / "data" / "ideas.jsonl"
PROFILE = ROOT / "profile.yaml"
TZ = ZoneInfo("America/Los_Angeles")

DEFAULT_MODEL = "gpt-6.1-sol"   # chosen 2026-11-14 against current pricing (DESIGN.md §5)
REASONING_EFFORT = "medium"
MAX_RETRIES = 2
# USD per 1M tokens (input, output), for the cost line only. Verified 2026-11-14.
PRICES = {"gpt-6.1-sol": (2.00, 10.00), "gpt-6-astra": (10.00, 50.00),
          "gpt-6.1-terra": (1.00, 5.00), "gpt-6-luna": (0.10, 0.50)}

FORMATS_BY_SLOT = {"performance": {"performance"}, "funny": {"sketch", "relatable"},
                   "educational": {"educational"}}
LABELS = ["observed", "interpretation", "speculation", "caution"]
# Rule 8: correlation language only. Checked in claims about data, not in experiment design.
CAUSAL = re.compile(r"\b(caused|causes|because of|led to|leads to|drove|drives|resulted in|"
                    r"due to|made (it|them) (go|perform))\b", re.I)
FREE_INTS = 10   # whole numbers up to this are allowed anywhere ("2 of 5 posts", "week 1 of 4")


# ---------------------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------------------

def r1(v):
    return None if v is None else round(v, 1)


def build_facts(conn):
    """Everything the model may cite, keyed by video id. Rounded the way the report shows it."""
    c = stats.compute(conn)
    extra = {r["id"]: dict(r) for r in conn.execute(
        "SELECT id, slot, tags, characters, hook, length_s, seed_comment, effort_hours, "
        "self_rating FROM videos")}
    posts = []
    for p in c["life"]:
        cell = (p["platform"], p["format"], p["era"])
        v = extra[p["id"]]
        metrics = {
            "reach": p.get("reach"), "views": p.get("views"), "saves": p.get("saves"),
            "shares": p.get("shares"), "follows": p["follows"],
            "saves_per_1k_reach": r1(p["saves_1k"]), "shares_per_1k_reach": r1(p["shares_1k"]),
            "follows_per_1k_reach": r1(p["follows_1k"]), "avg_watch_s": r1(p.get("avg_watch_s")),
            "skip_rate_pct": r1(p.get("skip_rate")),
            "completion_pct": None if p["completion"] is None else round(100 * p["completion"]),
        }
        # Post ÷ its cell median, only where the cell has a baseline (n >= MIN_N).
        vs = {}
        for key, _, _ in stats.METRICS:
            med = c["medians"].get((cell, key))
            if med and p.get(key) is not None:
                vs[key] = round(p[key] / med, 1)
        posts.append({
            "id": p["id"], "title": p["concept"], "posted": (p["posted_at"] or "")[:10],
            "platform": p["platform"], "format": p["format"], "slot": v["slot"], "era": p["era"],
            "age_days": None if p.get("age_hours") is None else round(p["age_hours"] / 24),
            "still_climbing": p in c["young"],
            "length_s": v["length_s"], "hook": v["hook"],
            "characters": json.loads(v["characters"]), "tags": json.loads(v["tags"]),
            "seed_comment": v["seed_comment"], "effort_hours": v["effort_hours"],
            "self_rating_of_10": v["self_rating"],
            "metrics": metrics, "vs_cell_median": vs,
            "outlier_in": [k for cl, q, k, _ in c["outliers"] if q is p],
        })
    baselines = []
    for (cell, key), (status, n) in sorted(c["cell_status"].items()):
        med = c["medians"][(cell, key)]
        if key == "completion" and med is not None:
            med = med * 100
        baselines.append({"platform": cell[0], "format": cell[1], "era": cell[2], "metric": key,
                          "median": r1(med), "n": n, "status": status})
    return {
        "rules": {"min_n_for_baseline": stats.MIN_N, "outlier_multiple": stats.OUTLIER_X,
                  "snapshot_kind": "IG lifetime (ages differ; compare rates, not counts)",
                  "note": "No d7/d30 snapshots exist yet; the system will collect them "
                          "automatically (don't ask the creator to). Follows are entered by hand.",
                  "unclassified": "format 'unclassified' means the creator hasn't labelled the post "
                                  "yet. Don't guess its format or compare it to a format baseline."},
        "posts": posts, "baselines": baselines, "latest_ig_post_id": latest_ig_post_id(conn),
    }


def latest_ig_post_id(conn):
    """The newest Instagram post, labelled or not: the brief must cover it even if the creator
    never answered the Telegram question about it."""
    row = conn.execute("SELECT video_id FROM platform_posts WHERE platform = 'ig' "
                       "ORDER BY posted_at DESC, platform_media_id DESC LIMIT 1").fetchone()
    return row[0] if row else None


def next_week_slot(conn, profile, today):
    """Monday of next week, and the slot for it: a profile override wins, otherwise alternate
    from the slot of the most recent post (DESIGN.md §3)."""
    week_of = today + timedelta(days=7 - today.weekday())
    for o in profile.get("schedule", {}).get("overrides", []) or []:
        if str(o.get("week_of")) == week_of.isoformat():
            return week_of, o["slot"], o.get("also_ok", []), "set by you in profile.yaml"
    rhythm = profile["schedule"]["rhythm"]
    row = conn.execute(
        "SELECT v.slot FROM videos v JOIN platform_posts p ON p.video_id = v.id "
        f"WHERE v.slot IN ({','.join('?' * len(rhythm))}) ORDER BY p.posted_at DESC LIMIT 1",
        rhythm).fetchone()
    last = row[0] if row else rhythm[-1]
    nxt = rhythm[(rhythm.index(last) + 1) % len(rhythm)]
    return week_of, nxt, [], f"alternates from the last post's slot ({last})"


def recent_ideas(exclude_brief, limit=30):
    """Past suggestions with their latest status (made / rejected / parked, from your Telegram
    replies), minus any from a brief we're about to regenerate."""
    if not IDEAS.exists():
        return []
    lines = [json.loads(l) for l in IDEAS.read_text().splitlines() if l.strip()]
    ideas = [dict(l) for l in lines if l.get("type") != "status"]
    by_key = {(i["brief"], i["kind"]): i for i in ideas}
    for st in (l for l in lines if l.get("type") == "status"):   # file order = time order
        idea = by_key.get((st["brief"], st["kind"]))
        if idea:
            idea["status"], idea["reason"] = st["status"], st.get("reason")
    # Treatments stay in the log for calibration but are too long to resend every week.
    return [{k: v for k, v in i.items() if k != "treatment"}
            for i in ideas if i["brief"] != exclude_brief][-limit:]


RESEARCH_DIR = ROOT / "data" / "research"
RESEARCH_MAX_AGE_DAYS = 8


def load_research(today):
    """The newest research run from the last week, or None (research is optional)."""
    if not RESEARCH_DIR.exists():
        return None
    for path in sorted(RESEARCH_DIR.glob("*.json"), reverse=True):
        run = json.loads(path.read_text())
        if (today - date.fromisoformat(run["date"])).days <= RESEARCH_MAX_AGE_DAYS:
            return run
        return None
    return None


# ---------------------------------------------------------------------------------------
# What we ask for
# ---------------------------------------------------------------------------------------

def _claim():
    return {"type": "object", "additionalProperties": False,
            "required": ["label", "text", "cites"],
            "properties": {"label": {"type": "string", "enum": LABELS},
                           "text": {"type": "string"},
                           "cites": {"type": "array", "items": {"type": "string"}}}}


SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["headline", "last_post", "page", "main_experiment", "backups", "edu_test",
                 "questions_for_you", "from_research"],
    "properties": {
        "headline": {"type": "string"},
        "last_post": {"type": "object", "additionalProperties": False,
                      "required": ["post_id", "read"],
                      "properties": {"post_id": {"type": "string"},
                                     "read": {"type": "array", "items": _claim()}}},
        "page": {"type": "array", "items": _claim()},
        "main_experiment": {
            "type": "object", "additionalProperties": False,
            "required": ["idea", "format", "est_effort_hours", "hypothesis", "variable",
                         "keep_same", "evidence", "alternatives", "success_metric", "review",
                         "what_we_learn"],
            "properties": {
                "idea": {"type": "string"}, "format": {"type": "string"},
                "est_effort_hours": {"type": "number"}, "hypothesis": {"type": "string"},
                "variable": {"type": "string"},
                "keep_same": {"type": "array", "items": {"type": "string"}},
                "evidence": {"type": "array", "items": _claim()},
                "alternatives": {"type": "string"}, "success_metric": {"type": "string"},
                "review": {"type": "string"}, "what_we_learn": {"type": "string"}}},
        "backups": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["idea", "format", "est_effort_hours", "low_effort", "why"],
            "properties": {"idea": {"type": "string"}, "format": {"type": "string"},
                           "est_effort_hours": {"type": "number"},
                           "low_effort": {"type": "boolean"}, "why": {"type": "string"}}}},
        "edu_test": {"type": "string"},
        "questions_for_you": {"type": "array", "items": {"type": "string"}},
        # Research (step 6): the model only says how a finding applies; code renders what was
        # seen, the guess, the link and the size, straight from data/research/<date>.json.
        "from_research": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["finding_id", "application"],
            "properties": {"finding_id": {"type": "string"}, "application": {"type": "string"}}}},
    },
}

INSTRUCTIONS = """\
You write a weekly brief for a saxophone creator who posts short videos (performances,
character sketches, relatable funny clips, occasional educational posts). You get their stats,
profile and past ideas as JSON. Write in plain, friendly English, like a sharp collaborator.

Hard rules (a validator rejects the brief if you break them):
1. Every claim has a label: observed (a fact in the data), interpretation (your reading of
   facts), speculation (a guess), caution (a data limit the reader must know).
2. observed claims must cite at least one post id from posts[].id in "cites". Cite every post
   whose numbers you mention, in any claim.
3. Use ONLY numbers that appear in the data, rounded as given. Never compute new numbers
   (no new averages, differences or percentages). Small counts like "2 of 5 posts" are fine.
4. Correlation language only ("coincided with", "associated with"); never "caused", "led to",
   "drove", "because of", "due to". One post is directional, never proof.
5. Compare rates per 1k reach, not raw counts; lifetime ages differ. A cell with
   status "insufficient data" has no baseline: do not compare against it.
6. Posts with still_climbing=true are early reads; say so.
7. In text, refer to posts by title (e.g. "Mouthpiece myths"), never by id.
8. Labels go ONLY in a claim's "label" field. Never start any text (claims, ideas, experiment
   fields, backups, edu_test, headline) with "Observed:", "Speculation:", "Caution:" etc.

Content:
- headline: one line for the week.
- last_post: post_id must be stats.latest_ig_post_id. Give an early read (3–5 claims). If its
  format is 'unclassified' or metrics are missing, say what is known and leave the
  interpretation open; never read silence about a post as a judgement of it.
- page: 3–6 claims about the state of the page that matter for next week's choice.
- main_experiment: ONE concrete video for the given slot, in their voice. Its format must be
  one of the allowed formats for the slot. Fill every field of the experiment template:
  hypothesis, the one variable changed, what stays the same, evidence (labelled claims),
  alternative explanations + sample-size caveat, success metric (a rate vs. their own median),
  review ("d7 early read, d30 verdict"), what each outcome would and would not tell us.
  Effort must fit their 4–8 h per video budget.
- backups: exactly 2 alternates for the same week; at least one low_effort (<= 3 h).
- Ideas must pass the profile: natural humour, nothing generic or cheesy, under 50s, use the
  characters as loose canon. Don't repeat ideas in idea_history unless building on one.
- edu_test: one line on the educational test status from the profile.
- questions_for_you: 0–3 short questions whose answers would improve next week's brief.
- from_research: 0–3 picks from stats.research (by id) that are most useful for next week,
  each with "application": how it could apply to THIS creator, in their voice and profile.
  Research is about OTHER creators: never use it as evidence about this creator's own page,
  and use only numbers that appear in that finding. If the finding's creator is far bigger,
  say so. If stats.research is empty, return [].
"""


def build_request(facts, profile, week_of, slot, also_ok, slot_reason, ideas):
    allowed = sorted(set().union(*(FORMATS_BY_SLOT[s] for s in [slot, *also_ok])))
    payload = {
        "next_week": {"week_of": week_of.isoformat(), "slot": slot, "also_ok": also_ok,
                      "allowed_formats": allowed, "why_this_slot": slot_reason},
        "profile": profile, "stats": facts, "idea_history": ideas,
    }
    return payload, allowed


# ---------------------------------------------------------------------------------------
# Validation (code, not the model, decides whether a brief is acceptable)
# ---------------------------------------------------------------------------------------

MONTH_DAY = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d{1,2}\b")
NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*([kK])?")


def numbers_in(text):
    """Numbers as written in a claim, with the rounding tolerance their precision implies.
    Dates ('Nov 12', '2026-11-12'), 'd7'-style tokens and '/1k' are not data values."""
    text = MONTH_DAY.sub(" ", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", text)
    text = re.sub(r"\b(?:per |/)1k\b", " ", text)
    out = []
    for m in NUMBER.finditer(text):
        raw = m.group(1).replace(",", "")
        if raw.endswith("."):
            raw = raw[:-1]
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        mult = 1000 if m.group(2) else 1
        out.append((m.group(0).strip(), float(raw) * mult, 0.5 * 10 ** -decimals * mult))
    return out


def allowed_numbers(facts, cited):
    """Values a claim citing these posts may mention: the posts' own numbers, every cell
    baseline (comparing across formats is legitimate, and baselines are real data), and a
    few rule constants. A post's numbers only count if that post is cited."""
    posts = {p["id"]: p for p in facts["posts"]}
    vals = [stats.MIN_N, stats.OUTLIER_X, 1000]
    for pid in cited:
        p = posts.get(pid)
        if not p:
            continue
        vals += [x for x in p["metrics"].values() if isinstance(x, (int, float))]
        vals += list(p["vs_cell_median"].values())
        vals += [x for x in (p["age_days"], p["length_s"], p["effort_hours"],
                             p["self_rating_of_10"]) if x is not None]
    for b in facts["baselines"]:
        if b["median"] is not None:
            vals += [b["median"], b["n"]]
    return vals


def check_claim(claim, where, facts, ids, errors):
    if claim["label"] == "observed" and not claim["cites"]:
        errors.append(f"{where}: observed claim cites no post: {claim['text']!r}")
    bad = [c for c in claim["cites"] if c not in ids]
    if bad:
        errors.append(f"{where}: unknown post id(s) {bad}; use ids from stats.posts[].id")
    if CAUSAL.search(claim["text"]):
        errors.append(f"{where}: causal wording {CAUSAL.search(claim['text']).group(0)!r} — "
                      "use correlation language (coincided with / associated with)")
    for m in re.finditer(r"\b\d{4}-\d{2}-\d{2}-[a-z0-9-]+\b", claim["text"]):
        errors.append(f"{where}: post id {m.group(0)!r} in text; use the post title instead")
    allowed = allowed_numbers(facts, claim["cites"])
    for shown, value, tol in numbers_in(claim["text"]):
        if value.is_integer() and value <= FREE_INTS:
            continue
        if not any(abs(value - a) <= tol + 1e-9 for a in allowed):
            errors.append(f"{where}: number {shown!r} isn't in the data for the cited posts or "
                          f"their baselines: {claim['text']!r}. Cite the post it comes from, or "
                          "use the value exactly as given.")


LABEL_PREFIX = re.compile(r"^\s*(observed|interpretation|speculation|caution|experiment)\s*:", re.I)


def label_prefixes(node, path, errors):
    """Labels belong in claim.label only; a 'Speculation:' prefix in free text is noise."""
    if isinstance(node, dict):
        for k, v in node.items():
            label_prefixes(v, f"{path}.{k}" if path else k, errors)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            label_prefixes(v, f"{path}[{i}]", errors)
    elif isinstance(node, str) and LABEL_PREFIX.match(node):
        errors.append(f"{path}: starts with a label prefix ({LABEL_PREFIX.match(node).group(0)!r}); "
                      "remove it — labels go only in a claim's label field")


def validate(brief, facts, allowed_formats):
    """Return a list of problems; empty means the brief is accepted."""
    errors = []
    label_prefixes(brief, "", errors)
    ids = {p["id"] for p in facts["posts"]}
    if brief["last_post"]["post_id"] not in ids:
        errors.append(f"last_post.post_id {brief['last_post']['post_id']!r} is not a post id")
    elif facts.get("latest_ig_post_id") and brief["last_post"]["post_id"] != facts["latest_ig_post_id"]:
        errors.append(f"last_post must cover the latest Instagram post {facts['latest_ig_post_id']}")
    groups = [("last_post", brief["last_post"]["read"]), ("page", brief["page"]),
              ("main_experiment.evidence", brief["main_experiment"]["evidence"])]
    for name, claims in groups:
        for i, cl in enumerate(claims):
            check_claim(cl, f"{name}[{i}]", facts, ids, errors)
    if brief["main_experiment"]["format"] not in allowed_formats:
        errors.append(f"main_experiment.format {brief['main_experiment']['format']!r} not "
                      f"allowed for this week; use one of {allowed_formats}")
    if len(brief["backups"]) != 2:
        errors.append(f"need exactly 2 backups, got {len(brief['backups'])}")
    if not any(b["low_effort"] and b["est_effort_hours"] <= 3 for b in brief["backups"]):
        errors.append("at least one backup must be low_effort with est_effort_hours <= 3")
    for b in brief["backups"]:
        if b["format"] not in allowed_formats:
            errors.append(f"backup format {b['format']!r} not allowed; use {allowed_formats}")
    if not 0 < brief["main_experiment"]["est_effort_hours"] <= 8:
        errors.append("main_experiment.est_effort_hours must fit the 4–8 h budget (max 8)")
    check_research(brief.get("from_research", []), facts.get("research", []), errors)
    return errors


def check_research(picks, findings, errors):
    """Each pick must name a real finding and use only that finding's numbers."""
    by_id = {f["id"]: f for f in findings}
    if len(picks) > 3:
        errors.append(f"from_research has {len(picks)} items; at most 3")
    for i, pick in enumerate(picks):
        f = by_id.get(pick["finding_id"])
        if f is None:
            errors.append(f"from_research[{i}]: {pick['finding_id']!r} is not a finding id in stats.research")
            continue
        source_text = " ".join(str(f.get(k) or "") for k in ("observation", "guess", "relevance", "creator_size"))
        allowed = [v for _, v, _ in numbers_in(source_text)]
        for shown, value, tol in numbers_in(pick["application"]):
            if value.is_integer() and value <= FREE_INTS:
                continue
            if not any(abs(value - a) <= tol + 1e-9 for a in allowed):
                errors.append(f"from_research[{i}]: number {shown!r} isn't in finding {f['id']}")


# ---------------------------------------------------------------------------------------
# Model call
# ---------------------------------------------------------------------------------------

def call_model(payload, facts, allowed_formats, model, api_key):
    from openai import OpenAI  # imported here so --dry-run/--validate work without a key

    client = OpenAI(api_key=api_key)
    messages = [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    usage = [0, 0]
    for attempt in range(MAX_RETRIES + 1):
        resp = client.responses.create(
            model=model, instructions=INSTRUCTIONS, input=messages,
            reasoning={"effort": REASONING_EFFORT},
            text={"format": {"type": "json_schema", "name": "weekly_brief",
                             "schema": SCHEMA, "strict": True}})
        usage[0] += resp.usage.input_tokens
        usage[1] += resp.usage.output_tokens
        brief = json.loads(resp.output_text)
        errors = validate(brief, facts, allowed_formats)
        print(f"attempt {attempt + 1}: {len(errors)} problem(s)", file=sys.stderr)
        if not errors:
            return brief, usage, attempt + 1
        for e in errors:
            print("  -", e, file=sys.stderr)
        messages += [{"role": "assistant", "content": resp.output_text},
                     {"role": "user", "content": "The validator rejected this brief. Fix "
                      "exactly these problems and return the whole brief again:\n- "
                      + "\n- ".join(errors)}]
    sys.exit(f"Brief still invalid after {MAX_RETRIES + 1} attempts; nothing saved.")


def run_creative(brief, facts, profile, ideas, slot, allowed, model, api_key, usage):
    """Each analyst pitch goes through creative.develop. A failure in one pitch's loop (API
    error, a role that can't produce valid output) leaves that pitch marked 'unreviewed'
    rather than blocking the whole brief."""
    from openai import OpenAI

    from concurrent.futures import ThreadPoolExecutor

    client = OpenAI(api_key=api_key)
    context = {"profile": profile, "taste": creative.taste_context(facts, ideas)}
    seeds = creative.seeds_from_brief(brief, slot, allowed)
    counters = [[0, 0] for _ in seeds]   # one per thread, summed after, so no shared counter

    def one(i):
        seed = seeds[i]
        try:
            return creative.develop(seed, context, creative.make_asker(client, model, counters[i]),
                                    log=lambda m: print(m, file=sys.stderr, flush=True))
        except Exception as e:   # noqa: BLE001 — any failure degrades to the raw pitch
            print(f"  {seed['kind']} not reviewed: {e}", file=sys.stderr)
            return {"status": "unreviewed", "error": str(e)[:200]}

    # The three pitches are independent; developing them in parallel keeps the brief job
    # well inside the workflow's time limit.
    with ThreadPoolExecutor(max_workers=len(seeds)) as pool:
        results = list(pool.map(one, range(len(seeds))))
    for c in counters:
        usage[0] += c[0]
        usage[1] += c[1]
    return {seed["kind"]: r for seed, r in zip(seeds, results)}


# ---------------------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------------------

def render_research(picks, research):
    """'From research' section. What was seen, the guess, the link and the size come straight
    from the research file; only the 'for you' line was written by the brief model."""
    if not research:
        return ["## From research", "", "_No research this week (it didn't run or found nothing usable)._", ""]
    by_id = {f["id"]: f for f in research.get("findings", [])}
    L = ["## From research", "",
         f"_Other creators, found by web search on {research['date']}. Ideas to adapt, not "
         "evidence about your page. Bigger accounts play by different rules._", ""]
    for pick in picks:
        f = by_id.get(pick["finding_id"])
        if not f:
            continue
        who = f"@{f['creator']}" if f.get("creator") else "#" + f.get("ring", "")
        size = f" · {f['creator_size']}" if f.get("creator_size") else ""
        L += [f"- **{who}**{size} · [source]({f['url']})",
              f"  - Seen: {f['observation']}",
              f"  - Guess: {f['guess']}",
              f"  - **For you:** {pick['application']}"]
    if not picks:
        L.append("_Nothing in this week's research was a strong fit._")
    sugg = research.get("suggested_creators") or []
    if sugg:
        L += ["", "**Creators you might add to the watchlist:**"]
        L += [f"- @{c['handle']} ({c['platform']}, {c['ring']}{', ' + c['size'] if c.get('size') else ''}) — "
              f"{c['why']} · [seen here]({c['url']})" for c in sugg]
    return L + [""]


def scoreline(review):
    by = {s["dimension"]: s["score"] for s in review["scores"]}
    return " · ".join(f"{d} {by[d]}" for d in creative.DIMENSIONS)


def render_pitch(result, analyst_pitch, heading_level="###"):
    """One pitch after the creative loop: the treatment and the editor's scorecard. A shelved
    pitch is shown in full too, marked below the bar: until the editor is calibrated to the
    creator's taste (BACKLOG A11), they judge whether it was too harsh."""
    if result is None:
        return [f"**{analyst_pitch}**", ""]
    if result["status"] == "unreviewed":
        return [f"**{analyst_pitch}**", "",
                f"_Not reviewed by the editor ({result['error']}); this is the analyst's raw pitch._", ""]
    t, take, review = result["treatment"], result["take"], result["review"]
    rounds = len(result["rounds"])
    L = []
    if result["status"] == "shelved":
        L += [f"> ⚠️ **Below the bar.** No version reached {creative.PASS_SCORE}/10 on every "
              f"dimension after {rounds - 1} revision(s) ({scoreline(review)}). Shown so you can "
              "judge whether the editor was too harsh.", ""]
    verdict = ("passed" if result["status"] == "passed" else "below the bar") + f" after {rounds} read(s)"
    L += [f"**{t['logline']}**", "",
          f"_Built on:_ {result['direction']['observation']}", "",
          f"_The moment to send a friend:_ {take['share_moment']}", "",
          f"{heading_level} Treatment ({t['format']}, {t['length_s']}s, ~{t['est_effort_hours']:g} h)", "",
          f"**Hook:** {t['hook']}", "",
          "_Other hooks to try:_ " + " · ".join(f"“{h}”" for h in t["hook_alternatives"]), "",
          f"**Opening:** {t['opening']}", "",
          "| s | See | Hear |", "|---|---|---|",
          *[f"| {b['at_s']} | {b['see']} | {b['hear']} |" for b in t["beats"]], "",
          f"**Turn:** {t['turn']}", "", f"**Ending:** {t['ending']}", ""]
    if t["on_screen_text"]:
        L += [f"**On screen:** {t['on_screen_text']}", ""]
    L += [f"**Caption:** {t['post_caption']}", "", f"**Shoot notes:** {t['shoot_notes']}", "",
          f"{heading_level} Editor's scorecard ({verdict})", "",
          "| Dimension | Score | On the page | Why | To raise / protect |", "|---|---|---|---|---|",
          *[f"| {s['dimension']} | {s['score']}/10 | “{s['evidence']}” | {s['reason']} | {s['to_raise']} |"
            for s in review["scores"]], ""]
    return L


def render(brief, facts, week_of, slot, also_ok, slot_reason, model, today, research=None):
    names = {p["id"]: f"{p['title']}, {stats.short_date(p['posted'])}" for p in facts["posts"]}

    def claim(cl):
        src = f" — _{'; '.join(names.get(c, c) for c in cl['cites'])}_" if cl["cites"] else ""
        return f"- **[{cl['label']}]** {cl['text']}{src}"

    me, lp = brief["main_experiment"], brief["last_post"]
    cr = brief.get("creative") or {}
    slot_txt = slot.upper() + (f" (or {', '.join(also_ok)})" if also_ok else "")
    L = [f"# Weekly brief — week of {week_of:%b} {week_of.day}", "",
         f"_{brief['headline']}_", "",
         f"**Followers:** {stats.follower_line(7, spark=True)}", "",
         f"**Next slot:** {slot_txt} — {slot_reason}.", "",
         f"## Last post: {names.get(lp['post_id'], lp['post_id'])}", "",
         *[claim(c) for c in lp["read"]], "",
         "## State of the page", "", *[claim(c) for c in brief["page"]], "",
         "## Main experiment", "",
         *render_pitch(cr.get("main"), me["idea"]),
         "### What it tests", "",
         "| | |", "|---|---|",
         f"| Format | {me['format']} |", f"| Est. effort | {me['est_effort_hours']:g} h |",
         f"| Hypothesis | {me['hypothesis']} |", f"| Variable | {me['variable']} |",
         f"| Keep the same | {'; '.join(me['keep_same'])} |",
         f"| Alternatives | {me['alternatives']} |",
         f"| Success metric | {me['success_metric']} |", f"| Review | {me['review']} |",
         f"| What we learn | {me['what_we_learn']} |", "",
         "**Evidence**", "", *[claim(c) for c in me["evidence"]], "",
         "## Backups", ""]
    for i, b in enumerate(brief["backups"], 1):
        tag = " · low effort" if b["low_effort"] else ""
        result = cr.get(f"backup{i}")
        if result is None:   # brief made without the creative loop (--no-creative, old briefs)
            L.append(f"{i}. **{b['idea']}** ({b['format']}, ~{b['est_effort_hours']:g} h{tag}) — {b['why']}")
            continue
        L += [f"### Backup {i}{tag}", "", *render_pitch(result, b["idea"], "####")]
    L += ["", f"**Educational test:** {brief['edu_test']}", ""]
    L += render_research(brief.get("from_research", []), research)
    if brief["questions_for_you"]:
        L += ["## Questions for you", "", *[f"- {q}" for q in brief["questions_for_you"]], ""]
    L += ["---", f"_Generated {today.isoformat()} by `scripts/brief.py` ({model}). Numbers come "
          "from `scripts/stats.py`; every claim passed the citation and number check._", ""]
    return "\n".join(L)


def summary_pitch(result, analyst_pitch, full=False):
    """Telegram text for one pitch. The main one gets its opening/turn/ending so the vision
    is visible without opening the full brief."""
    if result is None:
        return analyst_pitch
    if result["status"] == "unreviewed":
        return f"{analyst_pitch} (not reviewed by the editor)"
    t = result["treatment"]
    # Shelved pitches are still shown (until A11 calibrates the editor), clearly flagged.
    flag = "⚠️ BELOW THE BAR · " if result["status"] == "shelved" else ""
    out = f"{flag}{t['logline']}\n   🪝 Hook: {t['hook']}\n   ✉️ {result['take']['share_moment']}"
    if full:
        out += ("\n   Other hooks: " + " · ".join(t["hook_alternatives"])
                + f"\n   Opening: {t['opening']}\n   Turn: {t['turn']}\n   Ending: {t['ending']}")
    return out + f"\n   Editor: {scoreline(result['review'])}"


def render_summary(brief, facts, week_of, slot, also_ok, research=None):
    """Short Telegram version (DESIGN.md §9); step 5 sends it."""
    titles = {p["id"]: p["title"] for p in facts["posts"]}
    lp = brief["last_post"]
    post = next(p for p in facts["posts"] if p["id"] == lp["post_id"])
    lines = [f"🎷 Week of {week_of:%b} {week_of.day} · Next: {slot.upper()} slot"
             + (f" (or {', '.join(also_ok)})" if also_ok else ""),
             f"FOLLOWERS ▸ {stats.follower_line(7, spark=True)}",
             f"LAST POST: {titles[lp['post_id']]} · "
             + ("early read" if post["still_climbing"] else "read") + (f" ({post['age_days']}d old)" if post["age_days"] is not None else "")]
    lines += [f" • [{c['label']}] {c['text']}" for c in lp["read"][:3]]
    # Numbered 1 = main, 2–3 = backups: the same numbers the Telegram reply commands use.
    cr = brief.get("creative") or {}
    lines.append("\n1 ▸ MAIN EXPERIMENT: " + summary_pitch(cr.get("main"), brief["main_experiment"]["idea"], full=True))
    for i, b in enumerate(brief["backups"], 2):
        lines.append(f"\n{i} ▸ BACKUP" + (" (low effort)" if b["low_effort"] else "") + ": "
                     + summary_pitch(cr.get(f"backup{i - 1}"), b["idea"]))
    lines.append(f"\nEDU TEST ▸ {brief['edu_test']}")
    picks = brief.get("from_research", [])
    if research and picks:
        by_id = {f["id"]: f for f in research.get("findings", [])}
        f = by_id.get(picks[0]["finding_id"])
        if f:
            who = f"@{f['creator']}" if f.get("creator") else "research"
            more = f" (+{len(picks) - 1} more in the full brief)" if len(picks) > 1 else ""
            lines.append(f"\nFROM RESEARCH ▸ {who}: {picks[0]['application']}{more}")
    lines.append('\nReply: "made 1" · "reject 2: too cheesy" · "park 3" · "help"')
    return "\n".join(lines)


def log_ideas(brief, week_of, slot, brief_path):
    """Every suggestion is kept (DESIGN.md §6 Idea) so later briefs don't repeat themselves.
    Replies in step 5 update status by appending, never by editing old lines. The one
    exception: rerunning the same day's brief replaces that brief's own 'proposed' rows,
    which nobody has reacted to yet."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if IDEAS.exists():
        keep = [l for l in IDEAS.read_text().splitlines()
                if l.strip() and json.loads(l).get("brief") != brief_path]
        IDEAS.write_text("".join(k + "\n" for k in keep))
    rows = [{"week_of": week_of.isoformat(), "slot": slot, "kind": "main",
             "pitch": brief["main_experiment"]["idea"], "format": brief["main_experiment"]["format"]}]
    rows += [{"week_of": week_of.isoformat(), "slot": slot, "kind": f"backup{i}",
              "pitch": b["idea"], "format": b["format"]} for i, b in enumerate(brief["backups"], 1)]
    cr = brief.get("creative") or {}
    with IDEAS.open("a") as f:
        for r in rows:
            r = {**r, "status": "proposed"}
            result = cr.get(r["kind"])
            if result and result["status"] != "unreviewed":
                # Keep the editor's scores next to the idea: comparing them later with your
                # made/reject replies (and audience numbers) is how the editor gets calibrated.
                t = result["treatment"]
                r.update(pitch=t["logline"], format=t["format"], treatment=t,
                         editor_scores={s["dimension"]: s["score"] for s in result["review"]["scores"]},
                         editor_rounds=len(result["rounds"]))
                if result["status"] == "shelved":
                    r["status"] = "shelved"
            f.write(json.dumps({**r, "brief": brief_path, "created_at": now},
                               ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="build the request; no API call")
    ap.add_argument("--validate", metavar="JSON", help="check a saved brief JSON and exit")
    ap.add_argument("--model", help="override OPENAI_MODEL for this run")
    ap.add_argument("--no-creative", action="store_true",
                    help="skip the director/writer/editor loop (analyst pitches only)")
    args = ap.parse_args()

    if not stats.DB.exists():
        sys.exit("data/posts.db not found — run scripts/build_db.py first.")
    conn = sqlite3.connect(stats.DB)
    conn.row_factory = sqlite3.Row
    profile = profile_store.load_profile()   # profile.yaml + changes confirmed via Telegram
    today = datetime.now(TZ).date()
    facts = build_facts(conn)
    research = load_research(today)
    # Only what the model needs; suggestions are rendered by code, not chosen by the model.
    facts["research"] = [{k: f.get(k) for k in ("id", "creator", "ring", "creator_size",
                                                 "observation", "guess", "relevance")}
                         for f in (research or {}).get("findings", [])]
    week_of, slot, also_ok, reason = next_week_slot(conn, profile, today)
    brief_rel = f"briefs/{today.isoformat()}.md"
    payload, allowed = build_request(facts, profile, week_of, slot, also_ok, reason,
                                     recent_ideas(exclude_brief=brief_rel))

    if args.validate:
        errors = validate(json.loads(Path(args.validate).read_text()), facts, allowed)
        print("\n".join(f"- {e}" for e in errors) or "valid")
        sys.exit(1 if errors else 0)

    text = json.dumps(payload, ensure_ascii=False, default=str)
    print(f"Week of {week_of} · slot {slot} (also ok: {also_ok or '—'}) · {reason}")
    print(f"Request: {len(facts['posts'])} posts, {len(payload['idea_history'])} past ideas, "
          f"{len(facts['research'])} research findings, "
          f"~{len(text) // 4:,} tokens of data")
    if args.dry_run:
        return

    env = load_env(ROOT / ".env")
    key = env.get("OPENAI_API_KEY")
    if not key:
        sys.exit("OPENAI_API_KEY missing from .env")
    model = args.model or env.get("OPENAI_MODEL") or DEFAULT_MODEL
    brief, (tin, tout), attempts = call_model(
        json.loads(text), facts, allowed, model, key)
    if not args.no_creative:
        usage = [0, 0]
        brief["creative"] = run_creative(brief, facts, profile, payload["idea_history"],
                                         slot, allowed, model, key, usage)
        tin, tout = tin + usage[0], tout + usage[1]

    BRIEFS.mkdir(exist_ok=True)
    stem = BRIEFS / today.isoformat()
    stem.with_suffix(".json").write_text(json.dumps(brief, indent=2, ensure_ascii=False))
    stem.with_suffix(".md").write_text(render(brief, facts, week_of, slot, also_ok, reason, model, today, research))
    Path(f"{stem}.summary.txt").write_text(render_summary(brief, facts, week_of, slot, also_ok, research))
    log_ideas(brief, week_of, slot, str(stem.with_suffix(".md").relative_to(ROOT)))

    pin, pout = PRICES.get(model, (0, 0))
    print(f"Saved {stem.relative_to(ROOT)}.md (+ .json, .summary.txt) after {attempts} attempt(s); "
          f"{tin:,} in / {tout:,} out tokens ≈ ${(tin * pin + tout * pout) / 1e6:.3f}")
    print()
    print(Path(f"{stem}.summary.txt").read_text())


if __name__ == "__main__":
    main()
