"""Build step 5 (part 2): turn a free-form Telegram message into checked, structured updates.

The model only *proposes* actions in a fixed JSON shape; code validates each one and decides
what happens (DESIGN.md §9):
  - data you report (post labels, length, follows, hook, TikTok numbers, idea status) is
    applied straight away — it's yours, and it lands in plain CSV/JSONL files you can fix;
  - profile changes (characters, preferences, schedule, educational test) wait for your "yes".
"""
import csv
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import profile_store

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
LABELS = DATA / "post_labels.csv"
FILL = DATA / "fill_in.csv"
IDEAS = DATA / "ideas.jsonl"
RAW = DATA / "raw"
TZ = ZoneInfo("America/Los_Angeles")
MODEL_EFFORT = "low"   # short messages; interpretation, not analysis

FORMATS = ["performance", "sketch", "relatable", "educational", "other"]
SLOT_FOR_FORMAT = {"performance": "performance", "sketch": "funny", "relatable": "funny",
                   "educational": "extra", "other": ""}
LABEL_FIELDS = {"short_title", "format", "slot", "tags", "characters", "era", "notes"}
FILL_FIELDS = {"length_s", "hook", "ig_follows", "ig_follows_date", "effort_hours",
               "self_rating", "seed_comment", "on_tiktok"}
TT_FIELDS = {"tt_posted_date", "tt_views", "tt_likes", "tt_comments", "tt_shares", "tt_saves",
             "tt_follows", "tt_date", "tt_url"}
NUMERIC = {"length_s", "ig_follows", "effort_hours", "tt_views", "tt_likes", "tt_comments",
           "tt_shares", "tt_saves", "tt_follows"}
DATES = {"ig_follows_date", "tt_posted_date", "tt_date"}

ACTION_TYPES = ["post_details", "tiktok", "idea_status", "profile"]

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["actions", "reply"],
    "properties": {
        "actions": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["type", "ig_media_id", "idea_number", "status", "op", "fields"],
            "properties": {
                "type": {"type": "string", "enum": ACTION_TYPES},
                "ig_media_id": {"type": ["string", "null"]},
                "idea_number": {"type": ["integer", "null"]},
                "status": {"type": ["string", "null"], "enum": ["made", "rejected", "parked", None]},
                "op": {"type": ["string", "null"], "enum": [*profile_store.OPS, None]},
                # Name/value pairs instead of a free-form object: strict structured output
                # needs fixed keys, and code checks every name against the allowed sets.
                "fields": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["name", "value"],
                    "properties": {"name": {"type": "string"}, "value": {"type": "string"}}}},
            }}},
        "reply": {"type": "string"},
    },
}

INSTRUCTIONS = f"""\
You read one Telegram message from a saxophone content creator to their assistant bot and
turn it into structured updates. You get context JSON (today's date, their posts, the latest
brief's ideas, their profile) and the message.

Action types (use only what the message actually says; never invent values):
- post_details: facts about one Instagram post. ig_media_id from context.posts. fields from:
  {sorted(LABEL_FIELDS | FILL_FIELDS)}.
  format is one of {FORMATS}. tags and characters are ';'-separated. self_rating is out of 10
  (e.g. "7.5/10"). Dates are YYYY-MM-DD; "today" = context.today. If follows are given without
  a date, set ig_follows_date to today. on_tiktok is y or n.
  For an unlabelled post, save partial details. Only supply a title or format if given.
- tiktok: TikTok numbers for one post (identified by its Instagram ig_media_id). fields from:
  {sorted(TT_FIELDS)}. Numbers like "12k" are fine. If no date is given, tt_date = today.
- idea_status: idea_number (1 = main, 2–3 = backups of the latest brief), status made /
  rejected / parked, and a reason field if they gave one (fields: [{{"name":"reason",...}}]).
- profile: op from {list(profile_store.OPS)} with fields:
  {json.dumps({k: sorted(v) for k, v in profile_store.OPS.items()})}.
  aliases and also_ok are ';'-separated. Only for lasting statements about themselves, their
  characters, schedule or the educational test — not one-off reactions.

Unused keys in an action are null (fields: [] when none). If the message is just chat or is
too unclear, return no actions and ask ONE short question in reply.
reply: 1–3 short, friendly sentences saying what you understood. Do NOT say anything was
saved, logged or recorded — code checks your actions and lists what was actually saved.
For a number given as a range ("1.5-2 hrs"), pass the range as written; code handles it.
"""


# ---------------------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------------------

def read_csv(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows):
    # Union of keys in first-seen order: a newly added column (e.g. video_id) may exist on
    # only some rows, and DictWriter rejects keys missing from the header.
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def latest_media():
    pulls = sorted(RAW.glob("ig_pull_*.json"))
    media = {}
    for pull in pulls:
        for post in json.loads(pull.read_text()).get("media", []):
            media[post["id"]] = post
    return list(media.values())


def unlabelled_posts():
    labelled = {r["ig_media_id"] for r in read_csv(LABELS)}
    return [m for m in latest_media() if m["id"] not in labelled]


def latest_ideas():
    if not IDEAS.exists():
        return []
    rows = [json.loads(l) for l in IDEAS.read_text().splitlines() if l.strip()]
    props = [r for r in rows if r.get("type") != "status"]
    mains = [r for r in props if r["kind"] == "main"]
    if not mains:
        return []
    order = {"main": 1, "backup1": 2, "backup2": 3}
    return sorted((r for r in props if r["brief"] == mains[-1]["brief"]), key=lambda r: order[r["kind"]])


def context():
    fill = {r["ig_media_id"]: r for r in read_csv(FILL)}
    labels = read_csv(LABELS)
    posts = [{"ig_media_id": m["id"], "posted": m["timestamp"][:10], "labelled": False,
              "caption_start": (m.get("caption") or "").split("\n")[0][:120]}
             for m in unlabelled_posts()]
    for r in sorted(labels, key=lambda r: r["posted_date"], reverse=True):
        posts.append({"ig_media_id": r["ig_media_id"], "posted": r["posted_date"],
                      "labelled": True, "title": r["short_title"], "format": r["format"],
                      "missing": (fill.get(r["ig_media_id"]) or {}).get("missing", "")})
    prof = profile_store.load_profile()
    return {
        "today": datetime.now(TZ).date().isoformat(),
        "posts": posts,
        "latest_brief_ideas": [{"number": i, "pitch": r["pitch"][:160], "format": r["format"]}
                               for i, r in enumerate(latest_ideas(), 1)],
        "profile": {"characters": prof.get("characters", {}).get("roster", []),
                    "schedule": prof.get("schedule"), "educational_test": prof.get("educational_test")},
    }


# ---------------------------------------------------------------------------------------
# Model call + validation
# ---------------------------------------------------------------------------------------

def interpret(message, api_key, model):
    from openai import OpenAI
    ctx = context()
    resp = OpenAI(api_key=api_key).responses.create(
        model=model, instructions=INSTRUCTIONS, reasoning={"effort": MODEL_EFFORT},
        input=[{"role": "user", "content": json.dumps({"context": ctx, "message": message},
                                                       ensure_ascii=False, default=str)}],
        text={"format": {"type": "json_schema", "name": "reply_actions", "schema": SCHEMA,
                         "strict": True}})
    return json.loads(resp.output_text), ctx


def _parse_date(v):
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(v.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    return None


RANGE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:-|–|—|to)\s*(\d+(?:\.\d+)?)\s*$")


def _number(v):
    """'12', '1,588', '12k' pass through; a range '1.5-2' becomes its midpoint '1.75'.
    Returns None if it isn't a number. Units people naturally add ('2hrs', '12 sec') are
    ignored; every numeric field has one fixed unit anyway."""
    v = re.sub(r"\s*(h|hr|hrs|hour|hours|s|sec|secs|seconds|follows|followers|views)\.?\s*$", "", v.strip(), flags=re.I)
    m = RANGE.match(v)
    if m:
        return f"{(float(m.group(1)) + float(m.group(2))) / 2:g}"
    return v if re.fullmatch(r"\d[\d,]*(\.\d+)?\s*[kKmM]?", v) else None


def check(action, ctx):
    """Return (cleaned_action, problems) — or (None, problems) when the whole action is unusable
    (unknown post, wrong type). A bad *field* only drops that field: one typo in effort hours
    shouldn't throw away a post's title, format and follows."""
    action, problems = _check(action, ctx)
    return action, problems


def _check(action, ctx):
    t = action["type"]
    fields = {f["name"]: f["value"].strip() for f in action["fields"]}
    known_posts = {p["ig_media_id"] for p in ctx["posts"]} | {m["id"] for m in latest_media()}
    if t in ("post_details", "tiktok"):
        if action["ig_media_id"] not in known_posts:
            return None, [f"unknown post {action['ig_media_id']!r}"]
        allowed = (LABEL_FIELDS | FILL_FIELDS) if t == "post_details" else TT_FIELDS
        problems = []

        def drop(k, why):
            problems.append(f"{k}: {why}")
            fields.pop(k, None)

        for k in sorted(set(fields) - allowed):
            drop(k, f"not a field for {t}")
        if "format" in fields and fields["format"] not in FORMATS:
            drop("format", f"must be one of {', '.join(FORMATS)} (got {fields['format']!r})")
        for k in sorted(NUMERIC & set(fields)):
            n = _number(fields[k])
            if n is None:
                drop(k, f"isn't a number ({fields[k]!r})")
            else:
                if n != fields[k]:
                    problems.append(f"{k}: {fields[k]!r} saved as {n} (midpoint)")
                fields[k] = n
        for k in sorted(DATES & set(fields)):
            d = _parse_date(fields[k])
            if d:
                fields[k] = d
            else:
                drop(k, f"isn't a date ({fields[k]!r})")
        if "on_tiktok" in fields and fields["on_tiktok"].lower() not in ("y", "n"):
            drop("on_tiktok", "must be y or n")
        if not fields:
            return None, problems or ["nothing usable in this update"]
        return {**action, "fields": fields}, problems
    elif t == "idea_status":
        n = action["idea_number"]
        if not n or not 1 <= n <= len(ctx["latest_brief_ideas"]):
            return None, [f"no idea number {n} in the latest brief"]
        if action["status"] not in ("made", "rejected", "parked"):
            return None, ["status must be made, rejected or parked"]
        if set(fields) - {"reason"}:
            return None, ["idea_status only takes a reason"]
    elif t == "profile":
        op = action["op"]
        if op not in profile_store.OPS:
            return None, [f"unknown profile change {op!r}"]
        bad = set(fields) - profile_store.OPS[op]
        if bad:
            return None, [f"fields not allowed for {op}: {sorted(bad)}"]
        for k in profile_store.LIST_FIELDS & set(fields):
            fields[k] = [x.strip() for x in fields[k].split(";") if x.strip()]
        if op == "schedule_override" and not {"week_of", "slot"} <= set(fields):
            return None, ["a schedule change needs week_of and slot"]
        if op in ("add_preference", "add_audience_hypothesis", "character"):
            need = "name" if op == "character" else "statement"
            if not fields.get(need):
                return None, [f"{op} needs {need}"]
        if "posts_done" in fields:
            if not fields["posts_done"].isdigit():
                return None, ["posts_done must be a whole number"]
            fields["posts_done"] = int(fields["posts_done"])
    return {**action, "fields": fields}, []


# ---------------------------------------------------------------------------------------
# Applying (data now; profile only after "yes")
# ---------------------------------------------------------------------------------------

def rebuild():
    """Rebuild posts.db (and fill_in.csv rows for newly labelled posts). Output is kept quiet;
    warnings still reach the log via stderr."""
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build_db.py")], check=True,
                   stdout=subprocess.DEVNULL)


def apply_post_and_tiktok(actions):
    """Labels first (a new post needs a label row before build_db gives it a fill_in row),
    then fill-in fields, then one rebuild. Returns human-readable lines."""
    done = []
    labels = read_csv(LABELS)
    by_id = {r["ig_media_id"]: r for r in labels}
    media = {m["id"]: m for m in latest_media()}
    new_label = False
    for a in actions:
        lf = {k: v for k, v in a["fields"].items() if k in LABEL_FIELDS}
        if not lf:
            continue
        row = by_id.get(a["ig_media_id"])
        if row is None:
            m = media[a["ig_media_id"]]
            row = {k: "" for k in labels[0]}
            caption = (m.get("caption") or "").strip().splitlines()
            row.update(ig_media_id=m["id"], video_id=f"ig-{m['id']}",
                       posted_date=m["timestamp"][:10], era="current",
                       format="unclassified", short_title=caption[0][:120] if caption else m["id"])
            labels.insert(0, row)
            by_id[m["id"]] = row
            new_label = True
        row.update(lf)
        if "format" in lf and "slot" not in lf:
            row["slot"] = SLOT_FOR_FORMAT[lf["format"]]
        done.append(f"labelled {row['short_title'] or row['ig_media_id']}: "
                    + ", ".join(f"{k}={v}" for k, v in lf.items()))
    if done:
        write_csv(LABELS, labels)
    if new_label:
        rebuild()   # creates the fill_in.csv row for the new post

    fill = read_csv(FILL)
    fill_by_id = {r["ig_media_id"]: r for r in fill}
    changed = False
    for a in actions:
        ff = {k: v for k, v in a["fields"].items() if k in FILL_FIELDS | TT_FIELDS}
        if not ff:
            continue
        row = fill_by_id.get(a["ig_media_id"])
        if row is None:
            done.append(f"couldn't store {sorted(ff)}: post {a['ig_media_id']} has no label yet")
            continue
        if a["type"] == "tiktok":
            ff.setdefault("on_tiktok", "y")
        row.update(ff)
        changed = True
        done.append(f"{row['short_title']}: " + ", ".join(f"{k}={v}" for k, v in ff.items()))
    if changed:
        write_csv(FILL, fill)
    if done:
        rebuild()
    return done


def apply_idea_status(actions, ideas):
    done = []
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with IDEAS.open("a") as f:
        for a in actions:
            idea = ideas[a["idea_number"] - 1]
            reason = a["fields"].get("reason") or None
            f.write(json.dumps({"type": "status", "brief": idea["brief"], "kind": idea["kind"],
                                "status": a["status"], "reason": reason, "at": now},
                               ensure_ascii=False) + "\n")
            done.append(f"idea {a['idea_number']} → {a['status']}" + (f" ({reason})" if reason else ""))
    return done


def describe_profile(a):
    f = a["fields"]
    return f"{a['op'].replace('_', ' ')}: " + "; ".join(
        f"{k}={', '.join(v) if isinstance(v, list) else v}" for k, v in f.items())


def handle_message(message, api_key, model):
    """Interpret, check, apply data updates. Returns (reply_text, pending_profile_actions)."""
    result, ctx = interpret(message, api_key, model)
    ok, dropped = [], []
    for a in result["actions"]:
        clean, problems = check(a, ctx)
        if clean:
            ok.append(clean)
        dropped += problems
    done = apply_post_and_tiktok([a for a in ok if a["type"] in ("post_details", "tiktok")])
    done += apply_idea_status([a for a in ok if a["type"] == "idea_status"], latest_ideas())
    pending = [a for a in ok if a["type"] == "profile"]

    lines = [result["reply"]]
    if done:
        lines.append("Saved:\n" + "\n".join(f"• {d}" for d in done))
    if pending:
        lines.append("Profile change(s) waiting for you — reply yes to save, no to drop:\n"
                     + "\n".join(f"• {describe_profile(a)}" for a in pending))
    if dropped:
        lines.append("Heads up:\n" + "\n".join(f"• {d}" for d in dropped))
    if not done and not pending:
        lines.append("Nothing was saved.")
    return "\n\n".join(lines), pending
