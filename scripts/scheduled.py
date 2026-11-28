#!/usr/bin/env python3
"""Build step 7: what each GitHub Actions run does (DESIGN.md §3).

    python scripts/scheduled.py tick       # every scheduled run: do whatever is due (below)
    python scripts/scheduled.py poll       # read Telegram replies, now
    python scripts/scheduled.py daily      # IG pull (recent posts) -> build -> ask about new posts, now
    python scripts/scheduled.py checkin    # nudge if nothing new was posted, now
    python scripts/scheduled.py brief      # full pull -> report -> research -> brief -> Telegram, now
    python scripts/scheduled.py alert-test # fails on purpose, to check the Telegram failure alert

Why "tick" catches up instead of running at exact times (learned 2026-11-28): GitHub runs
scheduled workflows best-effort. In this repo it started ~4 of ~97 scheduled runs a day, often
hours late, so the Wed 8pm brief run started at 3:58am Thu and a strict 3-hour window skipped
it. Now every run checks what's due and catches up:
  - poll      every run
  - daily     once per Pacific day
  - checkin   after Tue 11pm PT, until Wed 7pm (pointless once the brief is close)
  - brief     after Wed 8pm PT, until Sun 8pm (a late brief beats no brief)
Done dates are kept in data/schedule_state.json, so nothing runs twice. If the brief is still
missing when its window closes, you get a Telegram alert.
"""
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "schedule_state.json"
TZ = ZoneInfo("America/Los_Angeles")
RECENT_DAYS = 31   # d30 snapshot + a day of slack

# task -> (weekday Mon=0, hour PT, how long after the target a late run may still do it)
TARGETS = {
    "checkin": (1, 23, timedelta(hours=20)),
    "brief": (2, 20, timedelta(days=4)),
}


def run(*args):
    print(f"\n$ {' '.join(args)}", flush=True)
    subprocess.run([sys.executable, *args], cwd=ROOT, check=True)


def last_target(task, now):
    """The most recent target time (e.g. last Wed 8pm PT) at or before `now`."""
    weekday, hour, _ = TARGETS[task]
    back = (now.weekday() - weekday) % 7
    day = (now - timedelta(days=back)).date()
    target = datetime(day.year, day.month, day.day, hour, tzinfo=TZ)
    if target > now:            # it's the target weekday but before the hour
        target -= timedelta(days=7)
    return target


def due(task, now, state):
    """The target date this run should do `task` for, or None (already done, or too late)."""
    target = last_target(task, now)
    if state.get(task) == target.date().isoformat():
        return None
    return target.date() if now - target < TARGETS[task][2] else None


def overdue_brief(now, state):
    """The brief's target date if its catch-up window closed without it running."""
    target = last_target("brief", now)
    done = state.get("brief") == target.date().isoformat()
    return None if done or now - target < TARGETS["brief"][2] else target.date()


STEPS = {
    "poll": [("scripts/telegram_bot.py", "poll")],
    "daily": [("scripts/ig_first_pull.py", "--recent-days", str(RECENT_DAYS)),
              ("scripts/build_db.py",),
              ("scripts/telegram_bot.py", "check-new-posts")],
    "checkin": [("scripts/ig_first_pull.py", "--recent-days", str(RECENT_DAYS)),
                ("scripts/build_db.py",),
                ("scripts/telegram_bot.py", "checkin")],
    "brief": [("scripts/ig_first_pull.py",),        # weekly full refresh of every post
              ("scripts/build_db.py",),
              ("scripts/stats.py",),
              ("scripts/research.py",),             # optional: exits 0 even if it fails
              ("scripts/brief.py",),
              ("scripts/telegram_bot.py", "send-brief")],
}


def save(state):
    STATE.write_text(json.dumps(state, indent=2) + "\n")


def mark_done(task, now, state):
    """Record what a finished task covered: the day for daily, the target date otherwise."""
    if task == "daily":
        state["daily"] = now.date().isoformat()
    elif task in TARGETS:
        target = last_target(task, now)
        upcoming = target + timedelta(days=7)
        # A manual run shortly before the next target (e.g. Wed afternoon) counts for that one,
        # so the scheduled run doesn't send a second brief the same evening.
        if upcoming - now < timedelta(hours=24):
            target = upcoming
        state[task] = target.date().isoformat()
    save(state)


def tick(now, state):
    """Do everything that's due, in order. One failing task doesn't stop the others; the run
    still exits non-zero at the end so the workflow's failure alert fires."""
    todo = ["poll"]
    if state.get("daily") != now.date().isoformat():
        todo.append("daily")
    todo += [t for t in ("checkin", "brief") if due(t, now, state)]
    failed = []
    for task in todo:
        print(f"\n=== {task} ===", flush=True)
        try:
            for step in STEPS[task]:
                run(*step)
        except subprocess.CalledProcessError:
            failed.append(task)
            continue
        if task != "poll":
            mark_done(task, now, state)

    missed = overdue_brief(now, state)
    if missed and state.get("brief_missed_alert") != missed.isoformat():
        run("scripts/telegram_bot.py", "notify",
            f"⚠️ The weekly brief for Wed {missed} never ran (GitHub didn't start a run in time). "
            "Start it from GitHub: Actions → assistant → Run workflow → task: brief.")
        state["brief_missed_alert"] = missed.isoformat()
        save(state)
    print(f"\ntick: ran {todo}" + (f"; FAILED {failed}" if failed else ""))
    if failed:
        sys.exit(1)


def main():
    args = [a for a in sys.argv[1:] if a != "--force"]   # --force kept for old habits; no-op
    tasks = ("tick", "poll", "daily", "checkin", "brief", "alert-test")
    if len(args) != 1 or args[0] not in tasks:
        sys.exit(__doc__)
    task = args[0]
    if task == "alert-test":
        sys.exit("alert-test: failing on purpose so the workflow's failure alert fires.")
    now = datetime.now(TZ)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if task == "tick":
        tick(now, state)
        return
    # A named task runs now, no questions asked (manual runs), and counts as done.
    for step in STEPS[task]:
        run(*step)
    if task != "poll":
        mark_done(task, now, state)
    print(f"\n{task}: done.")


if __name__ == "__main__":
    main()
