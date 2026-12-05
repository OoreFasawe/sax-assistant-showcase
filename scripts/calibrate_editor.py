#!/usr/bin/env python3
"""Test the creative loop's editor on posts the creator already made.

Each Instagram post is rebuilt from what the data records (title, hook, caption, length,
format, characters) and scored blind by the editor: it sees neither the post's metrics nor the
creator's self-rating of THAT post (other posts' ratings stay in its taste context, as they
would in a real brief). The editor's scores are then compared with the creator's self-rating
and with audience rates per 1k reach.

There's no script for past posts, so these reconstructions are thinner than a real treatment
and absolute scores run low. What matters is the ranking: does the editor put the posts the
creator rates highly (or the audience shared) above the ones they don't?

    .venv/bin/python scripts/calibrate_editor.py             # writes reports/editor_calibration_<date>.md
    .venv/bin/python scripts/calibrate_editor.py --limit 5   # quick check
"""
import argparse
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

import brief
import creative
import profile_store
import reply_agent
import stats
from ig_first_pull import load_env

ROOT = Path(__file__).resolve().parent.parent
NOTE = ("This is a reconstruction of a video the creator already posted, rebuilt from their "
        "notes; there is no full script. Judge only what is described, the same way for every "
        "video. Quote evidence from these fields.")


def spearman(xs, ys):
    """Rank correlation with average ranks for ties; None if fewer than 3 pairs."""
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    if len(pairs) < 3:
        return None, len(pairs)

    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r

    rx, ry = ranks([p[0] for p in pairs]), ranks([p[1] for p in pairs])
    n = len(pairs)
    mx, my = sum(rx) / n, sum(ry) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    sx = sum((a - mx) ** 2 for a in rx) ** 0.5
    sy = sum((b - my) ** 2 for b in ry) ** 0.5
    return (None if not sx or not sy else round(cov / (sx * sy), 2)), n


def rating(v):
    """Self-ratings are stored as '8/10', '7.5' etc."""
    if v in (None, ""):
        return None
    try:
        return float(str(v).split("/")[0])
    except ValueError:
        return None


def reconstruct(post, caption):
    chars = ", ".join(post["characters"]) or "none"
    return {"logline": f"{post['title']} ({post['format']}; characters: {chars})",
            "format": post["format"], "length_s": post["length_s"],
            "hook": post["hook"] or "", "hook_alternatives": [], "opening": "", "beats": [],
            "turn": "", "ending": "", "on_screen_text": "", "post_caption": caption or "",
            "shoot_notes": ""}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--limit", type=int, help="only the N most recent posts")
    ap.add_argument("--model", help="override OPENAI_MODEL")
    args = ap.parse_args()

    conn = sqlite3.connect(stats.DB)
    conn.row_factory = sqlite3.Row
    facts = brief.build_facts(conn)
    media_of = dict(conn.execute("SELECT video_id, platform_media_id FROM platform_posts "
                                 "WHERE platform = 'ig'").fetchall())
    captions = {m["id"]: m.get("caption") for m in reply_agent.latest_media()}
    posts = [p for p in facts["posts"] if p["platform"] == "ig" and p["format"] != "unclassified"]
    posts.sort(key=lambda p: p["posted"], reverse=True)
    posts = posts[:args.limit] if args.limit else posts

    env = load_env(ROOT / ".env")
    if not env.get("OPENAI_API_KEY"):
        sys.exit("OPENAI_API_KEY missing from .env")
    model = args.model or env.get("OPENAI_MODEL") or brief.DEFAULT_MODEL
    from openai import OpenAI
    usage = [0, 0]
    ask = creative.make_asker(OpenAI(api_key=env["OPENAI_API_KEY"]), model, usage)
    profile = profile_store.load_profile()
    ideas = brief.recent_ideas(exclude_brief=None)

    rows = []
    for p in posts:
        # Hide this post from the taste context so its own self-rating can't leak into its score.
        others = {"posts": [q for q in facts["posts"] if q["id"] != p["id"]]}
        context = {"profile": profile, "taste": creative.taste_context(others, ideas)}
        t = reconstruct(p, captions.get(media_of.get(p["id"])))
        try:
            review = ask("editor", {**context, "note": NOTE, "treatment": t}, t)
        except Exception as e:   # noqa: BLE001 — one bad post shouldn't sink the run
            print(f"{p['title']}: {e}", file=sys.stderr)
            continue
        sc = {s["dimension"]: s["score"] for s in review["scores"]}
        m = p["metrics"]
        rows.append({"post": p, "scores": sc, "review": review,
                     "mean": sum(sc.values()) / len(sc), "self": rating(p["self_rating_of_10"]),
                     "shares_1k": m["shares_per_1k_reach"], "follows_1k": m["follows_per_1k_reach"],
                     "saves_1k": m["saves_per_1k_reach"]})
        print(f"{p['title'][:40]:40} " + " ".join(f"{d[:4]} {sc[d]}" for d in creative.DIMENSIONS)
              + f" | self {rows[-1]['self']}", file=sys.stderr)

    out = ROOT / "reports" / f"editor_calibration_{date.today().isoformat()}.md"
    out.write_text(render(rows, model, usage))
    pin, pout = brief.PRICES.get(model, (0, 0))
    print(f"Saved {out.relative_to(ROOT)}; {len(rows)} posts; "
          f"≈ ${(usage[0] * pin + usage[1] * pout) / 1e6:.2f}")


def render(rows, model, usage):
    means = [r["mean"] for r in rows]
    L = [f"# Editor calibration — {date.today():%b %d, %Y}", "",
         f"The creative loop's editor ({model}) scored {len(rows)} of your posts blind (no "
         "metrics, not your own rating of that post), from reconstructions of your notes. "
         "Scores run low because there's no full script; the question is whether the "
         "*ranking* agrees with you and with your audience.", "",
         "## Does the editor agree?", "",
         "Rank correlation (Spearman, −1 to 1; ~0 means no relation). Small samples: directional only.", "",
         "| Editor score vs. | ρ | posts |", "|---|---|---|"]
    for label, key in [("your self-rating", "self"), ("shares / 1k reach", "shares_1k"),
                       ("follows / 1k reach", "follows_1k"), ("saves / 1k reach", "saves_1k")]:
        rho, n = spearman(means, [r[key] for r in rows])
        L.append(f"| {label} | {'—' if rho is None else rho} | {n} |")
    for d in creative.DIMENSIONS:
        rho, n = spearman([r["scores"][d] for r in rows], [r["self"] for r in rows])
        L.append(f"| {d} only vs. self-rating | {'—' if rho is None else rho} | {n} |")
    L += ["", "## Post by post", "",
          "| Post | You | Editor (clarity · voice · payoff · feasibility) | Shares/1k | Follows/1k |",
          "|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: -r["mean"]):
        sc = " · ".join(str(r["scores"][d]) for d in creative.DIMENSIONS)
        L.append(f"| {r['post']['title']} | {r['self'] if r['self'] is not None else '—'} | {sc} "
                 f"| {r['shares_1k'] if r['shares_1k'] is not None else '—'} "
                 f"| {r['follows_1k'] if r['follows_1k'] is not None else '—'} |")
    L += ["", "## The editor's reasons", ""]
    for r in sorted(rows, key=lambda r: -r["mean"]):
        L += [f"**{r['post']['title']}** — {r['review']['summary']}", ""]
        L += [f"- {s['dimension']} {s['score']}: {s['reason']}" for s in r["review"]["scores"]]
        L.append("")
    L += ["---", f"_`scripts/calibrate_editor.py`; {usage[0]:,} in / {usage[1]:,} out tokens._", ""]
    return "\n".join(L)


if __name__ == "__main__":
    main()
