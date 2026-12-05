"""Build step 2b: rebuild data/posts.db from the text sources in data/, and refresh the fill-in sheet.

Usage (from the repo root):
    python3 scripts/build_db.py

Sources (all in git; the database is derived from them and is safe to delete):
    data/raw/ig_pull_*.json   API pulls        -> snapshots (source=api)
    data/post_labels.csv      your labels      -> videos + IG platform_posts
    data/legacy_ig_table.md   old manual table -> snapshots (kind=legacy)
    data/fill_in.csv          your manual entries (length, follows, TikTok numbers, ...)

Then rewrites data/fill_in.csv: keeps everything you typed, adds rows for new posts,
and recomputes the `missing` column so you can see what is still blank.

Standard library only.
"""

import csv
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB_PATH = DATA / "posts.db"
FILL_IN = DATA / "fill_in.csv"

# Columns of the fill-in sheet, in order. The first four are context (regenerated every run);
# `missing` is regenerated too; everything else is yours and is never overwritten.
CONTEXT_COLS = ["ig_media_id", "posted_date", "short_title", "permalink"]
ENTRY_COLS = [
    "length_s", "hook", "ig_follows", "ig_follows_date",
    "effort_hours", "self_rating", "seed_comment",
    "on_tiktok", "tt_posted_date", "tt_views", "tt_likes", "tt_comments",
    "tt_shares", "tt_saves", "tt_follows", "tt_date", "tt_url",
]
FILL_IN_COLS = CONTEXT_COLS + ["missing"] + ENTRY_COLS
TT_METRICS = ["views", "likes", "comments", "shares", "saves", "follows"]

# What counts as "missing" for the fill-in summary, in priority order (see STATUS.md homework).
# TikTok numbers are only "missing" if you've said the post is on TikTok; blank on_tiktok asks the question.
PRIORITY_FIELDS = ["length_s", "ig_follows", "on_tiktok", "hook", "effort_hours", "self_rating", "seed_comment"]

issues = []  # problems worth showing you, collected instead of crashing on the first one


def warn(msg):
    issues.append(msg)


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


def norm(text):
    # Legacy titles have stray double spaces and curly quotes; compare loosely.
    return re.sub(r"\s+", " ", (text or "").replace("’", "'")).strip().lower()


def parse_number(raw, where):
    """Parse '1588', '1,588', '267k', '1.8k'. Blank -> None (unknown, not zero).
    Returns (value, was_rounded)."""
    s = (raw or "").strip().replace(",", "")
    # "-" / "n/a" mean "doesn't apply" (e.g. a carousel has no length): blank, not an error.
    if not s or s.lower() in ("-", "n/a", "na"):
        return None, False
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kKmM]?)", s)
    if not m:
        warn(f"{where}: couldn't read number {raw!r}; left blank")
        return None, False
    value = float(m.group(1)) * {"": 1, "k": 1e3, "m": 1e6}[m.group(2).lower()]
    return value, bool(m.group(2))


def parse_date(raw, where):
    """Accept 2026-10-31 or 10/31/2026. Returns an ISO date string or None."""
    s = (raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    warn(f"{where}: couldn't read date {raw!r} (use YYYY-MM-DD); left blank")
    return None


def age_hours(posted_at, collected_at):
    if not posted_at or not collected_at:
        return None
    def to_dt(s):
        # Bare dates count as midnight UTC: good enough for day-scale ages, and flagged as approximate
        # by being a bare date in the source.
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return round((to_dt(collected_at) - to_dt(posted_at)).total_seconds() / 3600, 1)


def to_int(v):
    return None if v is None else int(round(v))


# ---------- readers ----------

def read_labels():
    with open(DATA / "post_labels.csv", newline="") as f:
        return list(csv.DictReader(f))


def read_pulls():
    """All API pulls, oldest first. Each pull's media are keyed by IG media id."""
    pulls = []
    for path in sorted((DATA / "raw").glob("ig_pull_*.json")):
        d = json.loads(path.read_text())
        pulls.append((path, d))
        if d.get("stopped_early"):
            warn(f"{path.name} stopped early ({d['stopped_early']}); its data is partial")
    return pulls


def read_legacy():
    """Parse the markdown table in legacy_ig_table.md into dicts keyed by header."""
    rows, header = [], None
    for line in (DATA / "legacy_ig_table.md").read_text().splitlines():
        if not line.startswith("|"):
            if header:
                break  # the table has ended
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = cells
        elif set("".join(cells)) <= set("- :"):
            continue  # the |---|---| separator line
        else:
            rows.append(dict(zip(header, cells)))
    return rows


def read_fill_in():
    if not FILL_IN.exists():
        return {}
    with open(FILL_IN, newline="") as f:
        return {r["ig_media_id"]: r for r in csv.DictReader(f) if r.get("ig_media_id")}


# ---------- build ----------

def build(conn, labels, pulls, legacy, fill):
    conn.executescript((ROOT / "schema.sql").read_text())

    latest_media = {}  # newest API record per media id (captions, permalinks)
    for _, d in pulls:
        for m in d.get("media", []):
            latest_media[m["id"]] = m

    labels = list(labels)
    labelled = {r["ig_media_id"] for r in labels}
    for mid, m in latest_media.items():
        if mid in labelled:
            continue
        caption = (m.get("caption") or "").strip().splitlines()
        labels.append(dict(ig_media_id=mid, posted_date=m["timestamp"][:10],
                           short_title=caption[0][:120] if caption else f"Instagram post {mid}",
                           format="unclassified", slot="", era="current", tags="", characters="",
                           notes="", legacy_title="", match_confidence=""))

    ig_post_ids = {}   # ig media id -> platform_posts.id
    video_ids = {}     # ig media id -> videos.id
    legacy_by_title = {norm(r["Video"]): r for r in legacy}
    used_legacy = set()

    for row in labels:
        mid = row["ig_media_id"]
        api = latest_media.get(mid)
        if api is None:
            warn(f"labelled post {mid} ({row['short_title']}) isn't in any API pull")
        manual = fill.get(mid, {})
        where = f"fill_in.csv {row['posted_date']} {row['short_title']}"

        video_id = f"{row['posted_date']}-{slugify(row['short_title'])}"
        if mid not in labelled or row.get("video_id"):
            video_id = row.get("video_id") or f"ig-{mid}"
        video_ids[mid] = video_id
        caption = (api or {}).get("caption")
        length, _ = parse_number(manual.get("length_s"), where + " length_s")
        effort, _ = parse_number(manual.get("effort_hours"), where + " effort_hours")
        # Ratings are out of 10 (halves allowed); accept "7.5/10" as well as "7.5".
        raw_rating = re.sub(r"\s*/\s*10\s*$", "", (manual.get("self_rating") or "").strip())
        rating, _ = parse_number(raw_rating, where + " self_rating")
        if rating is not None and not 1 <= rating <= 10:
            warn(f"{where}: self_rating must be 1–10, got {rating:g}; left blank")
            rating = None

        conn.execute(
            "INSERT INTO videos (id, concept, format, slot, era, tags, characters, hook, length_s, "
            "caption, hashtags, seed_comment, effort_hours, self_rating, notes) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (video_id, row["short_title"], row["format"], row["slot"] or None, row["era"],
             json.dumps([t for t in row["tags"].split(";") if t]),
             json.dumps([c for c in row["characters"].split(";") if c]),
             (manual.get("hook") or "").strip() or None, length, caption,
             json.dumps(re.findall(r"#(\w+)", caption or "")),
             (manual.get("seed_comment") or "").strip() or None, effort, rating,
             row["notes"] or None))

        posted_at = (api or {}).get("timestamp", row["posted_date"]).replace("+0000", "+00:00")
        cur = conn.execute(
            "INSERT INTO platform_posts (video_id, platform, platform_media_id, posted_at, permalink, "
            "media_product_type, legacy_title, match_confidence) VALUES (?,?,?,?,?,?,?,?)",
            (video_id, "ig", mid, posted_at, (api or {}).get("permalink"),
             (api or {}).get("media_product_type"), row["legacy_title"] or None,
             row["match_confidence"] or None))
        ig_post_ids[mid] = cur.lastrowid

        # Legacy table row for this post, if matched.
        if row["legacy_title"]:
            leg = legacy_by_title.get(norm(row["legacy_title"]))
            if leg is None:
                warn(f"legacy title {row['legacy_title']!r} not found in legacy_ig_table.md")
            else:
                used_legacy.add(norm(row["legacy_title"]))
                insert_legacy(conn, cur.lastrowid, posted_at, leg)

        # Manual IG follows (the API doesn't return follows for Reels).
        follows, _ = parse_number(manual.get("ig_follows"), where + " ig_follows")
        if follows is not None:
            date = parse_date(manual.get("ig_follows_date"), where + " ig_follows_date")
            if date is None:
                warn(f"{where}: ig_follows has no ig_follows_date, so its age is unknown")
            insert_snapshot(conn, cur.lastrowid, posted_at, date, "lifetime", "manual",
                            "data/fill_in.csv", follows=to_int(follows))

        insert_tiktok(conn, video_id, manual, where)

    for title in legacy_by_title:
        if title not in used_legacy:
            warn(f"legacy row {title!r} isn't matched to any post")

    insert_api_snapshots(conn, pulls, ig_post_ids)
    return labels


def insert_api_snapshots(conn, pulls, ig_post_ids):
    # API snapshots: one per post per pull. The daily job pulls once a day, so each post's
    # pull that lands in a 24h window after day 2 / 7 / 30 becomes that fixed-age snapshot
    # (DESIGN.md §7 rule 1: compare d7 with d7). Everything else is a "lifetime" read.
    # Pulls are oldest first, so the first pull in a window wins; a later one in the same
    # window (e.g. the weekly full pull) stays "lifetime".
    taken = set()
    for path, d in pulls:
        for m in d.get("media", []):
            pp = ig_post_ids.get(m["id"])
            if pp is None or m.get("insights_skipped") or not m.get("insights"):
                continue   # older posts the daily pull skipped: no reading, not a zero reading
            i = m["insights"]
            posted = m["timestamp"].replace("+0000", "+00:00")
            kind = fixed_age_kind(age_hours(posted, d["pulled_at"]))
            if kind and (pp, kind) in taken:
                kind = None
            if kind:
                taken.add((pp, kind))
            watch_ms = i.get("ig_reels_avg_watch_time")
            insert_snapshot(
                conn, pp, posted, d["pulled_at"], kind or "lifetime", "api",
                f"data/raw/{path.name}",
                views=i.get("views"), reach=i.get("reach"),
                avg_watch_s=None if watch_ms is None else watch_ms / 1000,
                skip_rate=i.get("reels_skip_rate"), shares=i.get("shares"), saves=i.get("saved"),
                comments=i.get("comments"), likes=i.get("likes"),
                total_interactions=i.get("total_interactions"))



FIXED_AGES = {"d2": 48, "d7": 168, "d30": 720}   # hours after posting


def fixed_age_kind(age):
    """'d7' if this reading was taken 7–8 days after posting, etc.; None otherwise."""
    if age is None:
        return None
    return next((k for k, h in FIXED_AGES.items() if h <= age < h + 24), None)


def insert_snapshot(conn, pp_id, posted_at, collected_at, kind, source, source_file, rounded=False, **metrics):
    cols = ["platform_post_id", "collected_at", "age_hours", "kind", "source", "source_file", "rounded"]
    vals = [pp_id, collected_at, age_hours(posted_at, collected_at), kind, source, source_file, int(rounded)]
    for k, v in metrics.items():
        cols.append(k)
        vals.append(v)
    conn.execute(f"INSERT INTO snapshots ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)


def insert_legacy(conn, pp_id, posted_at, leg):
    where = f"legacy row {leg['Video']!r}"
    values, any_rounded = {}, False
    for col, field in [("Views", "views"), ("Likes", "likes"), ("Comments", "comments"),
                       ("Reposts", "reposts"), ("Shares", "shares"), ("Saves", "saves"),
                       ("Follows", "follows")]:
        v, rounded = parse_number(leg.get(col), f"{where} {col}")
        values[field] = to_int(v)
        any_rounded |= rounded
    # The table's Date is when you collected the numbers, not when the post went up.
    collected = parse_date(leg.get("Date"), f"{where} Date")
    insert_snapshot(conn, pp_id, posted_at, collected, "legacy", "legacy_table",
                    "data/legacy_ig_table.md", rounded=any_rounded, **values)


def insert_tiktok(conn, video_id, manual, where):
    numbers = {}
    for k in TT_METRICS:
        v, _ = parse_number(manual.get(f"tt_{k}"), f"{where} tt_{k}")
        numbers[k] = to_int(v)
    on_tt = (manual.get("on_tiktok") or "").strip().lower()
    if on_tt not in ("y", "yes") and not any(v is not None for v in numbers.values()):
        return
    posted = parse_date(manual.get("tt_posted_date"), where + " tt_posted_date")
    cur = conn.execute(
        "INSERT INTO platform_posts (video_id, platform, posted_at, permalink) VALUES (?,?,?,?)",
        (video_id, "tiktok", posted, (manual.get("tt_url") or "").strip() or None))
    if any(v is not None for v in numbers.values()):
        date = parse_date(manual.get("tt_date"), where + " tt_date")
        if date is None:
            warn(f"{where}: TikTok numbers have no tt_date, so their age is unknown")
        insert_snapshot(conn, cur.lastrowid, posted, date, "lifetime", "manual", "data/fill_in.csv",
                        views=numbers["views"], likes=numbers["likes"], comments=numbers["comments"],
                        shares=numbers["shares"], saves=numbers["saves"], follows=numbers["follows"])


# ---------- fill-in sheet ----------

def known_follows(conn, mid):
    """True if any snapshot (legacy or manual) already has follows for this IG post."""
    return conn.execute(
        "SELECT 1 FROM snapshots s JOIN platform_posts p ON p.id = s.platform_post_id "
        "WHERE p.platform_media_id = ? AND s.follows IS NOT NULL", (mid,)).fetchone() is not None


def write_fill_in(conn, labels, fill):
    rows, missing_counts = [], {f: 0 for f in ["format"] + PRIORITY_FIELDS + ["tiktok_numbers"]}
    permalinks = dict(conn.execute(
        "SELECT platform_media_id, permalink FROM platform_posts WHERE platform = 'ig'").fetchall())

    for label in sorted(labels, key=lambda r: r["posted_date"], reverse=True):
        mid = label["ig_media_id"]
        old = fill.get(mid, {})
        row = {c: (old.get(c) or "") for c in ENTRY_COLS}
        row.update(ig_media_id=mid, posted_date=label["posted_date"],
                   short_title=label["short_title"], permalink=permalinks.get(mid) or "")

        # A post nobody has described yet still gets a row; its format stays open until you say.
        missing = ["format"] if label["format"] == "unclassified" else []
        for field in PRIORITY_FIELDS:
            if field == "ig_follows":
                if not row["ig_follows"].strip() and not known_follows(conn, mid):
                    missing.append(field)
            elif field in ("length_s",) and label["format"] == "other" and "carousel" in label["tags"]:
                continue  # a photo carousel has no length
            elif not row[field].strip():
                missing.append(field)
        if row["on_tiktok"].strip().lower() in ("y", "yes") and not row["tt_views"].strip():
            missing.append("tiktok_numbers")
        for m in missing:
            missing_counts[m] += 1
        row["missing"] = " ".join(missing)
        rows.append(row)

    with open(FILL_IN, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FILL_IN_COLS)
        w.writeheader()
        w.writerows(rows)
    return missing_counts


def main():
    labels = read_labels()
    pulls = read_pulls()
    if not pulls:
        sys.exit("No data/raw/ig_pull_*.json found; run scripts/ig_first_pull.py first.")
    legacy = read_legacy()
    fill = read_fill_in()

    # Rebuild from scratch every time: the text files are the truth, so there's nothing to migrate
    # and no way for a half-finished import to leave the database in a mixed state.
    tmp = DB_PATH.with_suffix(".db.tmp")
    tmp.unlink(missing_ok=True)
    conn = sqlite3.connect(tmp)
    try:
        labels = build(conn, labels, pulls, legacy, fill)
        conn.commit()
        missing = write_fill_in(conn, labels, fill)
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("videos", "platform_posts", "snapshots")}
        by_kind = conn.execute(
            "SELECT kind, source, COUNT(*) FROM snapshots GROUP BY kind, source ORDER BY kind").fetchall()
    finally:
        conn.close()
    tmp.replace(DB_PATH)  # swap in only after a complete build

    print(f"Built {DB_PATH.relative_to(ROOT)}: " + ", ".join(f"{v} {k}" for k, v in counts.items()))
    print("Snapshots: " + ", ".join(f"{n} {k}/{s}" for k, s, n in by_kind))
    print(f"\nFill-in sheet: {FILL_IN.relative_to(ROOT)} ({len(labels)} posts). Still missing:")
    for field, n in missing.items():
        if n:
            print(f"  {field:15} {n} posts")
    if issues:
        print(f"\n{len(issues)} thing(s) to check:")
        for msg in issues:
            print(f"  - {msg}")


if __name__ == "__main__":
    main()
