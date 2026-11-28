#!/usr/bin/env python3
"""Generate the fictional sample data this public repo ships with.

Everything in data/ (and profile.yaml) is made up: a fictional saxophonist with 23 posts,
shaped exactly like the real inputs (an Instagram API pull, labels, a hand-filled sheet and a
small legacy table) so every script runs end to end. Fixed random seed, so reruns match.

    python3 tools/make_sample_data.py && python3 scripts/build_db.py && python3 scripts/stats.py
"""
import csv
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
rng = random.Random(7)
PULLED_AT = datetime(2026, 11, 21, 18, 0, tzinfo=timezone.utc)

# (days before the pull, title, format, characters, era, scale) — scale > 1 makes a viral post
POSTS = [
    (198, "Moon River cover", "performance", "", "early", 1),
    (191, "Autumn Leaves cover", "performance", "", "early", 1),
    (184, "Scales at 6am", "other", "", "early", 1),
    (176, "Fly Me to the Moon cover", "performance", "", "early", 1),
    (169, "Take Five cover", "performance", "", "early", 1),
    (160, "Blue Bossa cover", "performance", "", "early", 1),
    (145, "Metronome betrayal", "relatable", "", "current", 1),
    (150, "Wedding gig medley", "performance", "", "current", 1),
    (141, "Loop pedal duet", "performance", "", "current", 1),
    (132, "Every sax player at a jam", "relatable", "", "current", 1),
    (124, "Reeds explained badly", "sketch", "Reginald;Squeaky", "current", 1),
    (115, "Embouchure in 15 seconds", "educational", "", "current", 1),
    (106, "Neighbour complaint", "relatable", "", "current", 1),
    (97, "Street corner set", "performance", "", "current", 1),
    (88, "Breathing trick", "educational", "", "current", 1),
    (79, "Conductor meltdown", "sketch", "Reginald;Squeaky;Vibrato", "current", 15),
    (70, "Sunset rooftop take", "performance", "", "current", 1),
    (61, "Transposing at gunpoint", "relatable", "", "current", 1),
    (48, "Pop hit, but jazz", "performance", "", "current", 1),
    (35, "Wrong key panic", "relatable", "", "current", 12),
    (21, "Plastic vs cane", "sketch", "Squeaky;Vibrato", "current", 1),
    (12, "Christmas set rehearsal", "performance", "", "current", 1),
    (4, "Vibrato lesson gone wrong", "sketch", "Vibrato", "current", 1),
]

# Per format: reach range, saves/1k, shares/1k, skip %, avg-watch share of length, length range
PROFILE = {
    "performance": ((550, 1500), (0.5, 4), (0.5, 8), (40, 70), (0.15, 0.45), (35, 55)),
    "relatable": ((1400, 2600), (1.5, 5), (3, 16), (30, 40), (0.5, 0.95), (10, 18)),
    "sketch": ((1800, 6000), (2.5, 6), (3, 12), (25, 33), (0.55, 0.9), (20, 45)),
    "educational": ((2000, 7000), (6, 8.5), (1.5, 6), (29, 39), (0.5, 0.8), (9, 15)),
    "other": ((250, 400), (0, 1), (0, 1), (60, 70), (0.2, 0.3), (20, 30)),
}
SLOT = {"performance": "performance", "relatable": "funny", "sketch": "funny",
        "educational": "extra", "other": ""}


def u(lo, hi):
    return rng.uniform(lo, hi)


def main():
    media, labels, fill = [], [], []
    for i, (days, title, fmt, chars, era, scale) in enumerate(POSTS, 1):
        mid = f"9000000000000{i:04d}"
        posted = PULLED_AT - timedelta(days=days, hours=u(2, 20))
        (r_lo, r_hi), sv, sh, sk, watch, (l_lo, l_hi) = PROFILE[fmt]
        # Young posts are still climbing; viral posts get a big reach multiplier.
        age_factor = min(1.0, 0.35 + days / 14)
        reach = int(u(r_lo, r_hi) * scale * age_factor)
        length = round(u(l_lo, l_hi))
        avg_watch = length * u(*watch)
        insights = {
            "views": int(reach * u(1.3, 1.7)), "reach": reach,
            "saved": round(reach * u(*sv) / 1000), "shares": round(reach * u(*sh) / 1000),
            "likes": int(reach * u(0.03, 0.07)), "comments": int(reach * u(0.002, 0.008)),
            "ig_reels_avg_watch_time": int(avg_watch * 1000),
            "reels_skip_rate": round(u(*sk) - (8 if scale > 1 else 0), 1),
        }
        insights["total_interactions"] = insights["likes"] + insights["comments"] + insights["saved"] + insights["shares"]
        insights["ig_reels_video_view_total_time"] = int(insights["views"] * avg_watch * 1000)
        media.append({"id": mid, "caption": f"{title}.\n\n#saxophone #sample",
                      "media_type": "VIDEO", "media_product_type": "REELS",
                      "timestamp": posted.strftime("%Y-%m-%dT%H:%M:%S+0000"),
                      "permalink": f"https://www.instagram.com/reel/SAMPLE{i:02d}/",
                      "insights": insights, "insight_errors": {}})
        labels.append({"ig_media_id": mid, "posted_date": posted.date().isoformat(),
                       "short_title": title, "legacy_title": "", "match_confidence": "",
                       "format": fmt, "slot": SLOT[fmt], "tags": "", "characters": chars,
                       "era": era, "notes": "fictional sample post"})
        follows = round(reach * u(0.5, 6) / 1000) if days > 7 else ""
        fill.append({"ig_media_id": mid, "posted_date": posted.date().isoformat(),
                     "short_title": title, "permalink": media[-1]["permalink"], "missing": "",
                     "length_s": length, "hook": "", "ig_follows": follows,
                     "ig_follows_date": "2026-11-21" if follows != "" else "",
                     "effort_hours": round(u(1.5, 7) * 2) / 2, "self_rating": f"{round(u(5, 9) * 2) / 2:g}/10",
                     "seed_comment": "", "on_tiktok": "n", **{k: "" for k in (
                         "tt_posted_date", "tt_views", "tt_likes", "tt_comments", "tt_shares",
                         "tt_saves", "tt_follows", "tt_date", "tt_url")}})

    # Three posts also appear in an older hand-kept table (exercises the legacy import).
    legacy_rows = []
    for idx in (8, 9, 11):
        lab, ins = labels[idx], media[idx]["insights"]
        lab["legacy_title"], lab["match_confidence"] = lab["short_title"], "high"
        legacy_rows.append(f"| {lab['short_title']} | {lab['format']} | {ins['views'] - 40} | "
                           f"{ins['likes']} | {ins['comments']} | 0 | {ins['shares']} | "
                           f"{ins['saved']} | {max(0, (fill[idx]['ig_follows'] or 2) - 1)} | 2026-10-31 |")

    DATA.joinpath("raw").mkdir(parents=True, exist_ok=True)
    pull = {"pulled_at": PULLED_AT.isoformat(), "source": "fictional_sample",
            "account": {"id": "9000", "username": "sample_sax_creator", "media_count": len(media)},
            "media": sorted(media, key=lambda m: m["timestamp"], reverse=True),
            "unsupported_metrics": {"REELS": [], "FEED": []}, "stopped_early": None}
    DATA.joinpath("raw", "ig_pull_20261121T180000Z.json").write_text(json.dumps(pull, indent=2) + "\n")
    for name, rows in (("post_labels.csv", labels), ("fill_in.csv", fill)):
        with DATA.joinpath(name).open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(sorted(rows, key=lambda r: r["posted_date"], reverse=True))
    DATA.joinpath("legacy_ig_table.md").write_text(
        "# Legacy table (fictional sample)\n\n"
        "| Video | Pillar | Views | Likes | Comments | Reposts | Shares | Saves | Follows | Date |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n" + "\n".join(legacy_rows) + "\n")
    print(f"Wrote {len(media)} fictional posts to data/")


if __name__ == "__main__":
    main()
