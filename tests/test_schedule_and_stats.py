"""Schedule gate (DST, late starts, once a week), snapshot tagging, and the stats rules."""
import json
from datetime import datetime, timezone

import pytest

import build_db
import scheduled
import stats


def pt(utc):
    return datetime.fromisoformat(utc).replace(tzinfo=timezone.utc).astimezone(scheduled.TZ)


# --- scheduled: catch-up tick ------------------------------------------------------------

@pytest.mark.parametrize("task, utc, due", [
    # Brief: Wed 8pm PT, catch up until Sun 8pm
    ("brief", "2026-07-02T03:05", "2026-07-01"),   # summer: Wed 8:05pm PDT
    ("brief", "2026-12-03T03:05", None),           # winter: Wed 7:05pm PST, not yet
    ("brief", "2026-12-03T04:05", "2026-12-02"),   # winter: Wed 8:05pm PST
    ("brief", "2026-11-26T11:58", "2026-11-25"),   # THE BUG: GitHub started it 8h late -> now runs
    ("brief", "2026-11-29T03:30", "2026-11-25"),   # Sat evening: still catches up
    ("brief", "2026-11-30T04:30", None),           # Sun 8:30pm: window closed (alert instead)
    # Check-in: Tue 11pm PT, catch up until Wed 7pm
    ("checkin", "2026-12-02T07:05", "2026-12-01"),  # Tue 11:05pm PST
    ("checkin", "2026-12-02T20:00", "2026-12-01"),  # Wed noon: late but useful
    ("checkin", "2026-12-03T04:00", None),          # Wed 8pm: brief time, too late
])
def test_due(task, utc, due):
    got = scheduled.due(task, pt(utc), {})
    assert (got.isoformat() if got else None) == due


def test_done_tasks_are_not_repeated():
    assert scheduled.due("brief", pt("2026-11-26T11:58"), {"brief": "2026-11-25"}) is None


@pytest.fixture
def ran(tmp_path, monkeypatch):
    """Record which scripts tick() would run, without running them."""
    calls = []
    monkeypatch.setattr(scheduled, "STATE", tmp_path / "schedule_state.json")
    monkeypatch.setattr(scheduled, "run", lambda *args: calls.append(args))
    return calls


def scripts(calls):
    return [c[0].split("/")[-1] + (" " + c[1] if len(c) > 1 and not c[1].startswith("-") else "")
            for c in calls]


def test_late_run_catches_up_daily_and_brief(ran):
    # Last week's real timeline: first run after Wed 8pm started Thu 3:58am PT.
    state = {"brief": "2026-11-18", "daily": "2026-11-25"}
    scheduled.tick(pt("2026-11-26T11:58"), state)
    s = scripts(ran)
    assert s[0] == "telegram_bot.py poll"
    assert "telegram_bot.py check-new-posts" in s          # daily caught up
    assert s[-1] == "telegram_bot.py send-brief"            # brief caught up
    assert state["brief"] == "2026-11-25" and state["daily"] == "2026-11-26"


def test_second_run_same_day_only_polls(ran):
    state = {"brief": "2026-11-25", "daily": "2026-11-26", "checkin": "2026-11-24"}
    scheduled.tick(pt("2026-11-26T20:00"), state)
    assert scripts(ran) == ["telegram_bot.py poll"]


def test_brief_never_ran_alerts_once(ran):
    state = {"brief": "2026-11-18", "daily": "2026-11-29"}
    scheduled.tick(pt("2026-11-30T05:00"), state)           # Sun 9pm PT: window closed
    scheduled.tick(pt("2026-11-30T06:00"), state)
    alerts = [c for c in ran if c[:2] == ("scripts/telegram_bot.py", "notify")]
    assert len(alerts) == 1 and "2026-11-25" in alerts[0][2]


def test_one_failing_task_does_not_stop_the_others(tmp_path, monkeypatch):
    import subprocess
    calls = []
    def fake_run(*args):
        calls.append(args)
        if args[0] == "scripts/ig_first_pull.py":
            raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr(scheduled, "STATE", tmp_path / "s.json")
    monkeypatch.setattr(scheduled, "run", fake_run)
    with pytest.raises(SystemExit):                          # non-zero exit -> failure alert
        scheduled.tick(pt("2026-11-26T11:58"), {"brief": "2026-11-18"})
    assert ("scripts/telegram_bot.py", "poll") in calls      # poll still ran first


@pytest.mark.parametrize("utc, recorded", [
    ("2026-11-27T17:46", "2026-11-25"),   # Fri manual run covers the missed Wed
    ("2026-12-02T22:00", "2026-12-02"),   # Wed 2pm manual run counts for that evening
])
def test_manual_brief_records_the_right_week(ran, utc, recorded):
    state = {}
    scheduled.mark_done("brief", pt(utc), state)
    assert state["brief"] == recorded


# --- build_db --------------------------------------------------------------------------

@pytest.mark.parametrize("hours, kind", [
    (47.9, None), (48, "d2"), (71.9, "d2"), (72, None),
    (168, "d7"), (191.9, "d7"), (720, "d30"), (744, None), (None, None),
])
def test_fixed_age_kind(hours, kind):
    assert build_db.fixed_age_kind(hours) == kind


@pytest.mark.parametrize("raw, value, rounded", [
    ("1588", 1588, False), ("1,588", 1588, False), ("267k", 267000, True),
    ("1.8k", 1800, True), ("", None, False), ("-", None, False), ("n/a", None, False),
])
def test_parse_number(raw, value, rounded):
    assert build_db.parse_number(raw, "test") == (value, rounded)


@pytest.mark.parametrize("raw, iso", [("2026-10-31", "2026-10-31"), ("10/31/2026", "2026-10-31"),
                                      ("", None), ("Oct 31", None)])
def test_parse_date(raw, iso):
    assert build_db.parse_date(raw, "test") == iso


def api_snapshots(pulls):
    """Run build_db's real API-snapshot step on an in-memory DB with one post."""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.executescript((build_db.ROOT / "schema.sql").read_text())
    conn.execute("INSERT INTO videos (id, concept, format, era) VALUES ('v', 'V', 'relatable', 'current')")
    conn.execute("INSERT INTO platform_posts (id, video_id, platform) VALUES (1, 'v', 'ig')")
    build_db.insert_api_snapshots(conn, pulls, {"m1": 1})
    return conn.execute("SELECT kind, reach FROM snapshots ORDER BY collected_at").fetchall()


def pull(pulled_at, **media):
    return (build_db.Path(f"ig_pull_{pulled_at}.json"),
            {"pulled_at": pulled_at, "media": [{"id": "m1", "timestamp": "2026-11-01T00:00:00+0000", **media}]})


def test_skipped_posts_get_no_snapshot():
    # The daily pull skips old posts' insights; that must not become an all-NULL reading.
    assert api_snapshots([pull("2026-11-21T00:00:00+00:00", insights_skipped=True)]) == []


def test_daily_pulls_become_fixed_age_snapshots_once():
    rows = api_snapshots([
        pull("2026-11-03T06:00:00+00:00", insights={"reach": 100}),   # 54h  -> d2
        pull("2026-11-03T18:00:00+00:00", insights={"reach": 120}),   # 66h  -> still d2 window: lifetime
        pull("2026-11-08T06:00:00+00:00", insights={"reach": 300}),   # 174h -> d7
        pull("2026-11-20T06:00:00+00:00", insights={"reach": 500}),   # day 19 -> lifetime
    ])
    assert rows == [("d2", 100), ("lifetime", 120), ("d7", 300), ("lifetime", 500)]


# --- stats -----------------------------------------------------------------------------

def test_baseline_needs_five():
    med, kept, outs, status = stats.baseline([1, 2, 3, 4])
    assert med is None and status.startswith("insufficient data (n=4)")


def test_baseline_excludes_outliers():
    med, kept, outs, status = stats.baseline([1, 2, 2, 3, 3, 30])
    assert outs == [30] and med == 2 and status == "ok"


def test_baseline_zero_median_skips_outlier_rule():
    # 3 × 0 = 0 would flag every non-zero value; the rule is skipped instead.
    med, kept, outs, _ = stats.baseline([0, 0, 0, 1, 2])
    assert outs == [] and len(kept) == 5


def test_baseline_ignores_unknowns():
    assert stats.baseline([None, None])[3] == "no data"


def test_per_1k_unknown_is_not_zero():
    assert stats.per_1k(None, 1000) is None and stats.per_1k(5, 0) is None
    assert stats.per_1k(3, 2000) == 1.5


@pytest.mark.parametrize("v, med, hib, shown", [
    (2.0, 1.0, True, " (2.0×↑)"), (0.5, 1.0, True, " (0.5×↓)"),
    (0.5, 1.0, False, " (0.5×↑)"),   # lower skip rate is good
    (1.1, 1.0, True, " (1.1×)"), (1.0, None, True, ""),
])
def test_ratio(v, med, hib, shown):
    assert stats.ratio(v, med, hib) == shown


# --- followers --------------------------------------------------------------------------

def _h(*pairs):
    return [(datetime.fromisoformat(t).replace(tzinfo=timezone.utc), n) for t, n in pairs]


def test_follower_change_over_seven_days():
    h = _h(("2026-11-20T18:00", 470), ("2026-11-21T18:00", 479), ("2026-11-28T18:35", 500))
    c = stats.follower_change(7, h)
    assert (c["now"], c["change"], c["exact_window"]) == (500, 21, True)
    assert stats.follower_line(7, h) == "500 (+21 in the last 7 days)"


def test_short_history_says_since_first_reading():
    h = _h(("2026-11-07T20:39", 438), ("2026-11-28T18:35", 500))
    assert stats.follower_line(30, h) == "500 (+62 since Nov 7 (first reading))"


def test_losses_and_no_history():
    assert stats.follower_line(7, _h(("2026-11-20T00:00", 510), ("2026-11-28T00:00", 500))) == "500 (-10 in the last 7 days)"
    assert stats.follower_line(7, _h(("2026-11-28T00:00", 500))) == "not enough history yet"


def test_follower_history_reads_pulls(tmp_path):
    for name, at, n in [("ig_pull_20261121T180000Z.json", "2026-11-21T18:00:00+00:00", 479),
                        ("ig_pull_20261128T180000Z.json", "2026-11-28T18:00:00+00:00", 500),
                        ("ig_pull_20261129T180000Z.json", "2026-11-29T18:00:00+00:00", None)]:
        (tmp_path / name).write_text(json.dumps({"pulled_at": at, "account": {"followers_count": n}}))
    assert [n for _, n in stats.follower_history(tmp_path)] == [479, 500]


def _daily(start, counts):
    t0 = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
    from datetime import timedelta as td
    return [(t0 + td(days=i), n) for i, n in enumerate(counts)]


def test_weekly_gains_from_daily_readings():
    # 22 daily readings: +1/day for a week, then +3/day, then +2/day
    counts = [400 + i for i in range(8)] + [407 + 3 * i for i in range(1, 8)] + [428 + 2 * i for i in range(1, 8)]
    assert stats.weekly_gains(_daily("2026-11-07T18:00", counts)) == [7, 21, 14]


def test_weekly_gains_stop_at_gaps():
    h = _daily("2026-11-21T18:00", [479 + i for i in range(8)])            # one full daily week
    h = [(h[0][0].replace(day=7), 438)] + h                                 # plus an isolated early reading
    assert stats.weekly_gains(h) == [7]                                     # the gap isn't guessed


@pytest.mark.parametrize("values, bars", [
    ([7, 21, 14], "▁█▅"), ([5, 5], "▄▄"), ([3], ""), ([-10, 0, 10], "▁▅█")])
def test_sparkline(values, bars):
    assert stats.sparkline(values) == bars


def test_follower_line_with_sparkline():
    counts = [400 + i for i in range(8)] + [407 + 3 * i for i in range(1, 8)]
    line = stats.follower_line(7, _daily("2026-11-07T18:00", counts), spark=True)
    assert line == "428 (+21 in the last 7 days) · ▁█ weekly gains, last 2 weeks (+7, +21)"
