#!/usr/bin/env python3
"""Build step 3: stats + baselines -> "state of the page" report (DESIGN.md §7).

Reads data/posts.db (run scripts/build_db.py first), prints a Markdown report and writes it
to reports/state_of_page.md. No LLM is involved: every number here is computed in code so it
can be hand-checked against the DB.

    python3 scripts/stats.py

Rules applied (DESIGN.md §7):
  1. Only like-for-like snapshot kinds are compared: IG lifetime and legacy are kept apart.
  2. Rates per 1k reach, not raw counts.
  3. Baselines are medians per format x platform x era.
  4. n < MIN_N in a cell -> "insufficient data", no comparison.
  5. Values > OUTLIER_X x the cell median are excluded from that baseline and listed separately.
  6. Platforms are never pooled (only IG has data so far; TikTok cells appear once entered).
"""
import json
import sqlite3
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "posts.db"
OUT = ROOT / "reports" / "state_of_page.md"
RAW = ROOT / "data" / "raw"

MIN_N = 5
OUTLIER_X = 3.0
YOUNG_HOURS = 7 * 24  # lifetime numbers of posts younger than this are still climbing

# (key, label, higher_is_better). Order = column order in the report.
METRICS = [
    ("reach", "reach", True),
    ("saves_1k", "saves/1k reach", True),
    ("shares_1k", "shares/1k reach", True),
    ("follows_1k", "follows/1k reach", True),
    ("avg_watch_s", "avg watch (s)", True),
    ("completion", "completion", True),
    ("skip_rate", "skip rate %", False),
]
# Reach is a count, shown for context only (DESIGN.md: views/reach are context, not a goal).
# It still gets a baseline so the outlier rule can flag viral posts.


def per_1k(count, base):
    if count is None or not base:
        return None
    return 1000.0 * count / base


def baseline(values):
    """Median of a cell with the outlier rule applied.

    Returns (median_or_None, included, outliers, status). Outliers are judged against the
    median of *all* values; when that median is 0 the rule is skipped, because 3 x 0 would
    flag every non-zero value.
    """
    vals = [v for v in values if v is not None]
    if not vals:
        return None, [], [], "no data"
    raw_med = statistics.median(vals)
    if raw_med > 0:
        outliers = [v for v in vals if v > OUTLIER_X * raw_med]
        kept = [v for v in vals if v <= OUTLIER_X * raw_med]
    else:
        outliers, kept = [], vals
    if len(kept) < MIN_N:
        return None, kept, outliers, f"insufficient data (n={len(kept)})"
    return statistics.median(kept), kept, outliers, "ok"


def load_lifetime(conn):
    """One row per platform post, merging its lifetime snapshots.

    API lifetime gives reach/saves/etc.; follows come from a separate manual lifetime snapshot
    (the API doesn't return follows for Reels). Both are kind=lifetime, so pairing them keeps
    rule 1, but they may be collected on different days — the follows date is kept for display.
    """
    rows = conn.execute("""
        SELECT v.id, v.concept, v.format, v.era, v.length_s, p.id AS pp_id, p.platform,
               p.posted_at, s.source, s.collected_at, s.age_hours, s.reach, s.views, s.saves,
               s.shares, s.follows, s.avg_watch_s, s.skip_rate
        FROM platform_posts p
        JOIN videos v ON v.id = p.video_id
        LEFT JOIN snapshots s ON p.id = s.platform_post_id
            AND s.kind IN ('lifetime', 'd2', 'd7', 'd30')
        WHERE p.platform = 'ig' OR s.id IS NOT NULL
        ORDER BY p.posted_at, s.collected_at
    """).fetchall()
    # Ordered by collection time so that, with several API pulls, the newest one wins below.
    # d2/d7/d30 readings are cumulative to that day too, so they count as "latest reading";
    # fixed-age comparisons (d7 vs d7) get their own section once enough posts have them.
    posts = {}
    for r in rows:
        post = posts.setdefault(r["pp_id"], {
            "id": r["id"], "concept": r["concept"], "format": r["format"], "era": r["era"],
            "platform": r["platform"], "posted_at": r["posted_at"], "length_s": r["length_s"],
            "follows": None, "follows_date": None,
        })
        if r["source"] == "manual" and r["follows"] is not None and r["reach"] is None:
            # Follows-only manual entry.
            post["follows"], post["follows_date"] = r["follows"], r["collected_at"]
            continue
        for k in ("reach", "views", "saves", "shares", "avg_watch_s", "skip_rate", "age_hours"):
            post[k] = r[k]
        if r["follows"] is not None:
            post["follows"], post["follows_date"] = r["follows"], r["collected_at"]
    for post in posts.values():
        reach = post.get("reach")
        post["saves_1k"] = per_1k(post.get("saves"), reach)
        post["shares_1k"] = per_1k(post.get("shares"), reach)
        post["follows_1k"] = per_1k(post["follows"], reach)
        # Completion can exceed 1 when people loop the video; not capped on purpose.
        watch, length = post.get("avg_watch_s"), post["length_s"]
        post["completion"] = watch / length if watch is not None and length else None
    return list(posts.values())


def load_legacy(conn):
    """Legacy rows have views and follows but no reach, so follows are rated per 1k *views*
    from the same row. Mixing legacy follows with lifetime reach would break rule 1."""
    rows = conn.execute("""
        SELECT v.id, v.concept, p.posted_at, v.format, v.era, s.collected_at, s.views, s.follows, s.saves, s.shares,
               s.rounded
        FROM snapshots s
        JOIN platform_posts p ON p.id = s.platform_post_id
        JOIN videos v ON v.id = p.video_id
        WHERE s.kind = 'legacy'
        ORDER BY p.posted_at
    """).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["follows_1k_views"] = per_1k(r["follows"], r["views"])
        out.append(d)
    return out


def short_date(posted_at):
    """'2026-07-15T…' -> 'Jul 15'. Everything is 2026 so far, so the year is noise."""
    if not posted_at:
        return "?"
    d = datetime.fromisoformat(posted_at[:10])
    return f"{d:%b} {d.day}"


def name(p):
    """How a post is referred to in prose: its short title plus date, e.g.
    'Requested: I'll Never Love Again, Jul 15'. A comma, not brackets, because many titles
    already end in brackets ('Air synth (Creep)'). Video ids stay in the DB for traceability."""
    return f"{p['concept']}, {short_date(p['posted_at'])}"


def fmt(v, key=""):
    if v is None:
        return "—"
    if key == "reach":
        return f"{v:,.0f}"
    if key == "completion":
        return f"{v:.0%}"
    return f"{v:.1f}"


def ratio(v, med, higher_is_better):
    """'1.8×' style comparison of a post to its cell median; arrows show good/bad direction."""
    if v is None or med is None or med == 0:
        return ""
    r = v / med
    good = r >= 1 if higher_is_better else r <= 1
    return f" ({r:.1f}×{'↑' if good else '↓'})" if abs(r - 1) >= 0.25 else f" ({r:.1f}×)"


def cells(posts):
    groups = {}
    for p in posts:
        groups.setdefault((p["platform"], p["format"], p["era"]), []).append(p)
    return groups


def follower_history(raw_dir=None):
    """[(pulled_at, followers_count)] from every Instagram pull, oldest first. Each pull already
    records the account's follower count, so this needs no extra API calls."""
    out = []
    for path in sorted((raw_dir or RAW).glob("ig_pull_*.json")):
        d = json.loads(path.read_text())
        count = (d.get("account") or {}).get("followers_count")
        if count is not None:
            out.append((datetime.fromisoformat(d["pulled_at"]), int(count)))
    return out


def follower_change(days, history=None, now=None):
    """Followers now and the change over the last `days` days, as a dict or None.

    Compares the newest reading with the newest one at least `days` old. If history is
    shorter than that, compares with the oldest reading and says so (exact_window=False)."""
    history = history if history is not None else follower_history()
    if len(history) < 2:
        return None
    now_at, now_count = history[-1]
    cutoff = (now or now_at) - timedelta(days=days)
    older = [h for h in history if h[0] <= cutoff]
    since_at, since_count = older[-1] if older else history[0]
    return {"now": now_count, "change": now_count - since_count, "since": since_at,
            "exact_window": bool(older), "days": days}


SPARK = "▁▂▃▄▅▆▇█"


def weekly_gains(history, weeks=12, tolerance=timedelta(hours=36)):
    """Follower gain per week, oldest first, for up to `weeks` complete weeks ending now.

    A week only counts if there's a reading within `tolerance` of both its ends, so gaps
    (before the daily job existed, or failed runs) end the series instead of being guessed."""
    if not history:
        return []

    def reading_at(t):
        before = [h for h in history if h[0] <= t]
        if not before or t - before[-1][0] > tolerance:
            return None
        return before[-1][1]

    end = history[-1][0]
    gains = []
    for k in range(weeks):
        e = end - timedelta(days=7 * k)
        after, start = reading_at(e), reading_at(e - timedelta(days=7))
        if after is None or start is None:
            break
        gains.append(after - start)
    return gains[::-1]


def sparkline(values):
    """▁▂▃▅▇-style bars scaled between the smallest and largest value; '' for < 2 values."""
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    if hi == lo:
        return SPARK[3] * len(values)
    return "".join(SPARK[round((v - lo) / (hi - lo) * (len(SPARK) - 1))] for v in values)


def follower_line(days=7, history=None, spark=False):
    """'500 (+21 in the last 7 days)' — or an honest fallback when history is short.
    With spark=True, adds weekly gains as a sparkline once there are 2+ complete weeks."""
    history = history if history is not None else follower_history()
    c = follower_change(days, history)
    if c is None:
        return "not enough history yet"
    window = (f"in the last {days} days" if c["exact_window"]
              else f"since {c['since']:%b} {c['since'].day} (first reading)")
    line = f"{c['now']:,} ({c['change']:+,} {window})"
    gains = weekly_gains(history) if spark else []
    if len(gains) >= 2:
        line += f" · {sparkline(gains)} weekly gains, last {len(gains)} weeks ({', '.join(f'{g:+}' for g in gains)})"
    return line


def compute(conn):
    """All numbers behind the report, in one place so the report and the brief writer
    (scripts/brief.py) can never disagree."""
    life = load_lifetime(conn)
    groups = cells(life)
    medians, cell_status, outliers = {}, {}, []
    for key_cell, ps in sorted(groups.items()):
        for key, label, _ in METRICS:
            med, kept, outs, status = baseline([p.get(key) for p in ps])
            medians[(key_cell, key)] = med
            cell_status[(key_cell, key)] = (status, len(kept))
            for p in ps:
                if p.get(key) is not None and p.get(key) in outs:
                    outliers.append((key_cell, p, key, label))
    young = [p for p in life if p.get("age_hours") is not None and p["age_hours"] < YOUNG_HOURS]
    return {"life": life, "legacy": load_legacy(conn), "groups": groups, "medians": medians,
            "cell_status": cell_status, "outliers": outliers, "young": young}


def report(conn):
    now = datetime.now(timezone.utc)
    c = compute(conn)
    life, legacy, groups = c["life"], c["legacy"], c["groups"]
    medians, outlier_notes, young = c["medians"], c["outliers"], c["young"]

    L = []
    L.append("# State of the page")
    L.append("")
    L.append(f"Generated {now:%Y-%m-%d %H:%M} UTC from `data/posts.db` by `scripts/stats.py`. "
             "No LLM involved — hand-check before trusting.")
    L.append("")

    # --- Coverage -------------------------------------------------------------------
    L.append("## 1. Data coverage")
    L.append("")
    L.append("| Platform | Format | Era | Posts (lifetime) | with follows | with length |")
    L.append("|---|---|---|---|---|---|")
    for (plat, form, era), ps in sorted(groups.items()):
        L.append(f"| {plat} | {form} | {era} | {len(ps)} | "
                 f"{sum(p['follows'] is not None for p in ps)} | "
                 f"{sum(p['length_s'] is not None for p in ps)} |")
    L.append("")
    if young:
        L.append("Still climbing (lifetime pulled < 7 days after posting, so counts are low "
                 "and rates may shift): " + ", ".join(name(p) for p in young) + ".")
        L.append("")
    L.append("Lifetime ages range from "
             f"{min(p['age_hours'] for p in life if p.get('age_hours')) / 24:.0f} to "
             f"{max(p['age_hours'] for p in life if p.get('age_hours')) / 24:.0f} days, "
             "so raw counts favour older posts; rates per 1k reach are the fairer comparison. "
             "There are no d7/d30 snapshots yet — those start with the daily job (step 7).")
    L.append("")

    # --- Baselines ------------------------------------------------------------------
    L.append("## 2. Baselines (IG lifetime, medians)")
    L.append("")
    L.append(f"A cell needs n ≥ {MIN_N} after removing outliers (> {OUTLIER_X:.0f}× the cell "
             "median) before it gets a baseline.")
    L.append("")
    head = "| Platform | Format | Era | " + " | ".join(lbl for _, lbl, _ in METRICS) + " |"
    L.append(head)
    L.append("|" + "---|" * (3 + len(METRICS)))
    for key_cell in sorted(groups):
        row = list(key_cell)
        for key, label, _ in METRICS:
            status, n = c["cell_status"][(key_cell, key)]
            if status == "ok":
                row.append(f"{fmt(medians[(key_cell, key)], key)} (n={n})")
            else:
                row.append(status if status != "no data" else "—")
        L.append("| " + " | ".join(row) + " |")
    L.append("")

    # --- Per post -------------------------------------------------------------------
    L.append("## 3. Every post vs. its cell baseline")
    L.append("")
    L.append("`(1.8×↑)` = 1.8 times the cell median, in the good direction. No ratio means the "
             "cell has no baseline or the post is within ±25%.")
    L.append("")
    L.append("| Posted | Post | Format | Era | " + " | ".join(l for _, l, _ in METRICS) + " |")
    L.append("|" + "---|" * (4 + len(METRICS)))
    for p in life:
        cell = (p["platform"], p["format"], p["era"])
        vals = [f"{fmt(p.get(k), k)}{ratio(p.get(k), medians.get((cell, k)), hib)}"
                for k, _, hib in METRICS]
        flag = " ⏳" if p in young else ""
        L.append(f"| {short_date(p['posted_at'])} | {p['concept']}{flag} | {p['format']} | "
                 f"{p['era']} | " + " | ".join(vals) + " |")
    L.append("")

    # --- Outliers -------------------------------------------------------------------
    L.append("## 4. Outliers (excluded from baselines)")
    L.append("")
    if outlier_notes:
        for cell, p, key, label in outlier_notes:
            vals = [x for x in (q.get(key) for q in groups[cell]) if x is not None]
            L.append(f"- {name(p)} — {label} {fmt(p[key], key)} vs. cell median "
                     f"{fmt(statistics.median(vals), key)} (all {len(vals)} posts, "
                     f"{p['format']}/{p['era']}).")
    else:
        L.append("None.")
    L.append("")
    L.append("Outliers are judged per metric, so a viral post can be excluded from the reach "
             "baseline but still count towards saves/1k if its rate was ordinary.")
    L.append("")

    # --- Legacy follows -------------------------------------------------------------
    L.append("## Followers")
    L.append("")
    L.append(f"- Last 7 days: {follower_line(7, spark=True)}")
    L.append(f"- Last 30 days: {follower_line(30)}")
    L.append("- Account-level count from each Instagram pull; which post brought them isn't known "
             "(per-post follows are still entered by hand).")
    L.append("")

    L.append("## 5. Follows from the legacy table")
    L.append("")
    L.append("The API doesn't return follows for Reels, and the legacy table has no reach, so "
             "these are **follows per 1k views from the same legacy row** — not comparable with "
             "the per-reach rates above. Medians use the same n and outlier rules.")
    L.append("")
    L.append("| Format | Era | follows/1k views | posts |")
    L.append("|---|---|---|---|")
    lg = {}
    for r in legacy:
        lg.setdefault((r["format"], r["era"]), []).append(r)
    for (form, era), rs in sorted(lg.items()):
        med, kept, outs, status = baseline([r["follows_1k_views"] for r in rs])
        cell = f"{fmt(med)} (n={len(kept)})" if status == "ok" else status
        detail = "; ".join(f"{name(r)}: {fmt(r['follows_1k_views'])}" for r in rs
                           if r["follows_1k_views"] is not None)
        if outs:
            cell += f"; outliers: {', '.join(fmt(o) for o in outs)}"
        L.append(f"| {form} | {era} | {cell} | {detail or '—'} |")
    L.append("")

    # --- What would improve this -----------------------------------------------------
    L.append("## 6. What would make this report stronger")
    L.append("")
    no_len = sum(p["length_s"] is None for p in life)
    no_fol = sum(p["follows"] is None for p in life)
    L.append(f"- Video length for {no_len} posts → completion rate (watch time alone can't be "
             "compared across lengths).")
    L.append(f"- IG follows for {no_fol} posts → follows/1k reach baselines (section 5 is a "
             "stand-in).")
    L.append("- Sketch (1 post) and educational (2 posts) can't have baselines until n ≥ 5.")
    L.append("- TikTok numbers → a separate TikTok column; platforms are never pooled.")
    L.append("")
    return "\n".join(L)


def main():
    if not DB.exists():
        sys.exit(f"{DB} not found — run scripts/build_db.py first.")
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    text = report(conn)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(text)
    print(text)
    print(f"\n(written to {OUT.relative_to(ROOT)})", file=sys.stderr)


if __name__ == "__main__":
    main()
