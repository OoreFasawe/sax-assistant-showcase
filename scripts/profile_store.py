"""profile.yaml + the bot's confirmed changes to it.

You edit profile.yaml by hand (it keeps your comments). Changes made through Telegram are
appended to data/profile_updates.jsonl instead and merged in at load time (DESIGN.md §6:
"append to a text file, rebuild"), so the bot never rewrites your file and every change it
made is listed, with when you confirmed it.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PROFILE = ROOT / "profile.yaml"
UPDATES = ROOT / "data" / "profile_updates.jsonl"

# op -> fields it takes. Kept small on purpose; anything else is a hand edit.
OPS = {
    "add_preference": {"statement", "category"},
    "add_audience_hypothesis": {"statement"},
    "character": {"name", "reed", "personality", "aliases", "status"},
    "schedule_override": {"week_of", "slot", "also_ok"},
    "educational_test": {"status", "started_week", "posts_done"},
}
LIST_FIELDS = {"aliases", "also_ok"}


def _norm(name):
    return (name or "").strip().lower()


def apply_op(profile, op, f):
    if op == "add_preference":
        profile.setdefault("preferences", []).append(
            {"statement": f["statement"], "category": f.get("category") or "other", "source": "stated"})
    elif op == "add_audience_hypothesis":
        profile.setdefault("audience_hypotheses", []).append(
            {"statement": f["statement"], "source": "stated", "evidence": []})
    elif op == "character":
        # Upsert: match on ANY name the change mentions (new name or aliases) against any
        # existing name or alias, so "Vibrato is now Vibratissimo (aliases: Vibrato)" renames
        # the existing character instead of creating a second one.
        roster = profile.setdefault("characters", {}).setdefault("roster", [])
        mentioned = {_norm(f["name"])} | {_norm(a) for a in f.get("aliases") or []}
        match = next((c for c in roster
                      if ({_norm(c.get("name"))} | {_norm(a) for a in c.get("aliases") or []}) & mentioned),
                     None)
        if match is None:
            match = {"name": f["name"]}
            roster.append(match)
        elif _norm(match.get("name")) != _norm(f["name"]):
            # Renamed: the old name becomes an alias.
            old = match.get("name")
            match["name"] = f["name"]
            if old:
                match["aliases"] = sorted(set(match.get("aliases") or []) | {old})
        for k, v in f.items():
            if k == "aliases":
                merged = set(match.get("aliases") or []) | set(v)
                match["aliases"] = sorted(a for a in merged if _norm(a) != _norm(match["name"]))
            elif k != "name" and v not in (None, ""):
                match[k] = v
    elif op == "schedule_override":
        ovs = profile.setdefault("schedule", {}).setdefault("overrides", [])
        ovs[:] = [o for o in ovs if str(o.get("week_of")) != str(f["week_of"])]
        ovs.append({"week_of": f["week_of"], "slot": f["slot"], "also_ok": f.get("also_ok") or [],
                    "source": "stated"})
    elif op == "educational_test":
        et = profile.setdefault("educational_test", {})
        et.update({k: v for k, v in f.items() if v not in (None, "")})
    else:
        raise ValueError(f"unknown profile op {op!r}")


def load_profile():
    profile = yaml.safe_load(PROFILE.read_text())
    if UPDATES.exists():
        for line in UPDATES.read_text().splitlines():
            if line.strip():
                u = json.loads(line)
                apply_op(profile, u["op"], u["fields"])
    return profile


def record(op, fields, message):
    """Append one confirmed change. `message` is what you wrote, kept for traceability."""
    apply_op(load_profile(), op, fields)   # fail before writing if it doesn't apply
    with UPDATES.open("a") as fh:
        fh.write(json.dumps({"op": op, "fields": fields, "from_message": message,
                             "confirmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                            ensure_ascii=False) + "\n")
