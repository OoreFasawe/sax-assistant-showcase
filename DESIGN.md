# Sax Content Assistant — Design (v1)

Status: **approved 2026-11-07**; implemented and running since Nov 2026 (see README.md). Decisions are dated inline.
This is the design of the private version I use for my own content; this public clone ships the same code with fictional data, and sections about my real strategy and characters (§2, §12) are made generic.
Owner: you (single user). This doc is the source of truth; update it when decisions change.

---

## 1. Purpose and principles

A weekly assistant that reviews post performance, researches the niche, and recommends one concrete experiment for the next video — in your voice, respecting your rhythm and time.

Principles:
1. **Identity is the guardrail, growth is the target.** Ideas must be something you'd make.
2. **Evidence before advice.** Every claim is labelled *observed / interpretation / speculation / experiment*. Code computes numbers; the LLM never invents them.
3. **Judge each video by its purpose**, not raw views.
4. **The rhythm protects format diversity.** The next slot type is fixed by the schedule; the system chooses *within* it.
5. **Useful with missing data.** Degrade to fewer, more hedged claims — never fail silently.
6. **You can inspect and correct everything it believes about you.**

## 2. Formats and purposes

Each format has a job, and is judged by the signals that fit that job, never by raw views.
(Example set-up; the real creator's strategy is private.)

| Format | Slot | Purpose | Primary signals |
|---|---|---|---|
| Performance | performance | Identity; deepen existing followers | saves/1k reach, completion, self-rating |
| Character sketch | funny | Identity and discovery | shares/1k reach, follows/1k reach |
| Relatable funny | funny | Discovery | shares/1k reach, completion, skip rate |
| Educational | extra (test) | *Hypothesis:* attracts learners | saves/1k reach, follows/1k reach |

Notes:
- Self-rating is context, not a filter.
- Views are recorded as context only.

## 3. Rhythm and schedule

- Alternate weekly: **performance week ↔ funny week**.
- Your process: ideate Wed/Thu → shoot Sat/Sun → edit same day as shoot → post on a later day than editing.
- Production budget: **4–8 h per video** total (ideas, outfits, scenario, shoot, edit, cover, hashtags).

System schedule (timezone: **Pacific, `America/Los_Angeles`** — PST/PDT; if the scheduler only accepts UTC, convert in code so DST changes don't shift the brief):
| When | What |
|---|---|
| **Tue ~11pm** | Check: has a new post appeared since the last brief? (IG API detects automatically.) If not → Telegram check-in ("did you post / running behind?"). |
| **Wed ~8pm** | Weekly brief delivered. |
| Daily (light) | Snapshot job: collect d2 / d7 / d30 metrics for posts reaching those ages; poll Telegram replies (replies are held by Telegram for 24h, so poll at least every few hours). |

### Educational test (initial design)
- **Occasional extra post**, not replacing a slot.
- 4 posts, every other week, over ~8 weeks; each ≤ ~60 min effort, batched into the regular shoot session.
- Judged after the window on saves/1k and follows/1k reach vs. your own baselines. Never on a single post.

## 4. Scope

| v1 | Later |
|---|---|
| Instagram API (Instagram Login): media list + insights, d2/d7/d30 snapshots + one-time lifetime backfill | TikTok API (Display API or API for Business — eligibility to verify) |
| Import of existing IG manual table | Scrapers / aggregators (pluggable research source) |
| Manual entry: all TikTok numbers, IG follows per post, creative notes | Watching videos / retention-curve analysis |
| Stats + honesty rules in code | Dashboard |
| LLM brief writer with labelled, cited claims | |
| Web-search research + watchlist file | |
| Telegram brief + replies (polling) | |

## 5. Architecture (hybrid)

```
            ┌──────────── scheduled (GitHub Actions) ──────────────┐
 IG API ──┐ │                                                      │
 Manual ──┼─▶ 1. Collect ─▶ 2. Stats (code) ─▶ 3. Research ─▶ 4. Brief writer ─▶ Telegram
 Legacy ──┘ │   snapshots     baselines,        (bounded       (LLM, structured   + full brief
            │   + notes       rates, outliers   agent: web     labelled claims,     .md in repo
            │                                   search +       citation check)
            │                                   watchlist)
            └───────────────────────────▲──────────────────────────┘
                                        │ read/write
                          ┌─────────────┴──────────────┐
                          │ Git repo (private)          │
                          │  posts.db   profile.yaml    │
                          │  watchlist.yaml  briefs/    │
                          └─────────────▲──────────────┘
                                        │
 You ─reply─▶ Telegram ─(polled)─▶ Reply handler: command parser (code)
                                   → free-form → reply agent → proposed updates
                                     (confirms before changing STATED beliefs)
```

Where an agent is used, and why:
- **Research** — choosing what to search next depends on what was found.
- **Free-form replies** — turning natural language into structured updates.

Everything else is ordinary code: fetching, stats, slot logic, scheduling, sending.

LLM provider: **OpenAI API** (Responses API for the brief writer with structured output; OpenAI Agents SDK for the two bounded agents — research and reply handling). Note: API billing is **separate from a ChatGPT subscription**; it needs its own pay-as-you-go billing on the API platform. Model (decided 2026-11-14 against current pricing): **gpt-6.1-sol**, reasoning effort medium, ≈ $0.05 per brief; override with `OPENAI_MODEL` in `.env`. Earlier note: model choice was made at build step 4; the code keeps the provider behind one small interface so it can be swapped.

## 6. Data model

```
Video            one per idea shot (packaging is the same on both platforms)
  id, format, slot, concept, characters[], hook (first ~3s), length_s, song, era
  cover, caption, hashtags[], seed_comment
  effort_hours, self_rating (1–10, halves ok), notes, experiment_id?

PlatformPost     one per video per platform
  video_id, platform (ig | tiktok), platform_media_id, posted_at

Snapshot         many per PlatformPost
  collected_at, age_hours, kind (d2 | d7 | d30 | lifetime | legacy)
  source (api | manual | legacy_table)
  views, reach, avg_watch_s, skip_rate, completion, shares, saves,
  comments, likes, follows            -- every field nullable; NULL ≠ 0

Idea             every suggestion ever made
  week, slot, pitch, status (proposed | made | rejected | parked), reason

Experiment       see §8

Belief           (lives in profile.yaml for readability)
  statement, category (goal | humour | character | dislike | constraint)
  source (stated | inferred), evidence[], confidence, last_confirmed
```

Rules:
- Legacy IG table values import as `kind=legacy` with whatever collection date is known; they are never mixed with `d7`/`d30`/`lifetime`.
- Early posts are tagged with an `era`, not dropped — baselines use the current era; dropping weak early posts would inflate them.
- Backfill gaps (new columns, TikTok history) are filled by you after migration; the system lists exactly what's missing.

Reports (decided 2026-11-14): `scripts/stats.py` overwrites one file, `reports/state_of_page.md`, committed to git so its history is the archive; regenerated before each weekly brief.

Storage (decided 2026-11-14): the text files in `data/` (raw API pulls, `post_labels.csv`, `legacy_ig_table.md`, `fill_in.csv`) are the source of truth and live in git. `data/posts.db` is derived: `scripts/build_db.py` deletes and rebuilds it every run (schema in `schema.sql`), so it is git-ignored and a bad import can't corrupt anything. Ideas, experiments and beliefs written by the bot (steps 4–5) will follow the same rule: append to a text file, rebuild the DB.

### Legacy import (`data/legacy_ig_table.md`)
- Instagram only, 17 posts. `Date` is a snapshot date, not publish date → publish dates and consistent lifetime insights come from the IG API; table rows are matched to API media by title/caption and you confirm ambiguous matches.
- `Pillar` (mixed tags) → one **primary format** + **tags** (e.g. humor, cinematic, familiar-song, tech, bts). Proposed mapping is reviewed with you in build step 2.
- Table values kept as `kind=legacy`; still valuable for **follows per post** (not available for Reels via API) and saves where the API lacks history.
- Rounded strings ("267k") imported with a `rounded` flag.

## 7. Analysis rules

1. Compare only like-for-like snapshot kinds (d7 vs d7; lifetime/legacy separately).
2. Rates per 1k reach over raw counts.
3. Baselines = **medians** per format × platform × era.
4. **n < 5** in a cell → "insufficient data", no baseline comparison.
5. Outliers (> ~3× median) excluded from baselines and discussed separately. No minimum count for flagging (decided 2026-11-14): at one post a week every signal counts, even small ones like 3 follows.
6. Never pool platforms. Same video on both platforms → paired platform comparison.
7. Every brief claim carries a label; *observed* claims must cite post IDs or URLs; a code validator rejects uncited observed claims and retries.
8. Correlation language only (“coincided with”, “associated with”) unless it was a designed experiment — and even then, one post is directional, not proof.

Expected early state: IG lifetime + legacy baselines exist on day one; d7 baselines need ~5 new posts per format (≈2–3 months for each funny sub-type). Until then early reads lean on rates per reach — *assumption: rates stabilise faster than counts; flagged as unproven*.

## 8. Experiment template

```
Idea:            concrete video pitch
Slot / format:   …                   Est. effort: …h
Hypothesis:      …
Variable:        the one thing changed
Keep the same:   format, length band, hook style, posting day, seed-comment style, …
Evidence:        [observed] … (post ids)   [speculation] …
Alternatives:    other explanations; sample size caveat
Success metric:  rate metric vs. own median, per platform
Review:          d7 early read, d30 verdict
What we learn:   what each outcome would (and would not) tell us
```

Cheap standing experiment candidates: seed comment as question vs. punchline (comments/1k reach); hook variants; single vs. two-character sketches.

## 9. Weekly brief and replies

Telegram summary (full brief saved as `briefs/YYYY-MM-DD.md` and linked):

```
🎷 Week of … · Next: FUNNY slot (sketch week)
LAST POST: … · early read (Xd old)
 • [observed] …
 • [caution] …
MAIN EXPERIMENT ▸ …
BACKUPS ▸ 2 alternates (incl. 1 low-effort)
EDU TEST ▸ week n of 4
Reply: "made 1" · "reject 2: too cheesy" · "tt 1 views 12k shares 80…"
```

Reply handling:
- Short commands → parsed by code.
- Free-form → reply agent → proposed structured updates.
- Changing or deleting a **stated** belief requires your confirmation; inferred beliefs may be added (and shown in the next brief).
- Rejected ideas are stored with your reason; "no time" ≠ "bad idea".

## 10. Research

Niche rings:
| Ring | Examples | Used for |
|---|---|---|
| Core | sax creators | topics, freshness vs. saturation |
| Adjacent | musician comedy, music education | transferable concepts |
| Format | character-sketch comedians (any topic) | structure, pacing, character play |

- v1 sources: LLM web search (capped per run) + `watchlist.yaml` (creators and hashtags, each with a one-line "why").
- Built 2026-11-28 (`scripts/research.py`): OpenAI `web_search`, max 12 searches/run (~$0.01 each + page tokens). Code keeps a finding only if its URL is among the search's returned sources; `status: rejected` creators are never re-suggested; research failures never block the brief.
- Each finding stores: URL, date seen, **visible observation**, **separate guess** about why it worked, creator size if known.
- Brief flags size/selection bias ("this creator is ~50× your size").
- Research source is a pluggable interface so an aggregator can be added later (see §11 on terms risk). *Status 2026-11-28: v1 has one source (web search) inside `research.py`; adding a second source means feeding its results to the same agent and the same URL/number checks.*
- Trends are creative input; ideas must pass the profile (humour, characters, dislikes).

### External data sources (evaluated 2026-11-28)

Web search can't see most Instagram pages, so findings about Reels often lack view counts, and
hashtags like #musicianhumor can't be measured. Options, in order of preference:

| Source | What it adds | Cost | Risk |
|---|---|---|---|
| Meta **Business Discovery** (Facebook-Login variant of the IG API) | Other Business/Creator accounts' follower counts and recent posts' like/comment counts | Free | Terms-compliant; needs switching login type (§11) |
| Meta **Hashtag Search** | Top/recent media for a hashtag (30 hashtags / 7 days) | Free | Needs App Review + business verification |
| **Virlo** (third-party short-form analytics, API + MCP) | Reels/TikTok views for creators and hashtags; trend digests | Pay-as-you-go from a $10 deposit; ~$0.01–0.05 per lookup, $0.25 per digest (pricing sources disagree; confirm on its developer docs) | Data is almost certainly scraped by the vendor (Meta-terms grey area, low for personal use); vendor dependence; unknown quality for a niche this small |

**Decision:** run a few weeks of web-search-only research first, as the baseline. If findings
are thin on Instagram, trial Virlo with a $10 deposit as a second source (`VIRLO_API_KEY`):
its results go to the same agent and the same checks, so numbers and URLs must still come from
what the source returned. If Virlo fails or is removed, research falls back to web search.


## 11. API usage: polite and within terms

> **Update 2026-11-07 (verified by step 1):** new Meta apps can't use Instagram Login; the dashboard offers only **Unified login** (recommended) or Facebook login (legacy). v1 uses **Unified login**: host `graph.facebook.com`, a **system-user access token that never expires**, a Business portfolio (free) instead of a Facebook Page, custom login configuration with only `instagram_basic` + `instagram_manage_insights`, app in Development mode with your account as Instagram Tester. The first pull returned all 25 posts and every requested metric (views, reach, saved, shares, likes, comments, total_interactions, ig_reels_avg_watch_time, ig_reels_video_view_total_time, reels_skip_rate) at 1% peak rate-limit usage. The table below is kept for context.

**Which Instagram API.** Meta's Instagram Platform has two Graph-API-style variants:
| | Instagram API with **Instagram Login** (v1 choice) | Instagram API with **Facebook Login** |
|---|---|---|
| Host | `graph.instagram.com` | `graph.facebook.com` |
| Needs a linked Facebook Page | No | Yes |
| Own media + insights | Yes | Yes (+ `total_views` incl. ads/Facebook) |
| Business Discovery (other pro accounts' public counts) / hashtag search | No | Yes (hashtag search needs App Review + business verification) |
v1 uses Instagram Login (fewer moving parts). Facebook Login is the **terms-compliant upgrade path for niche research** later: Business Discovery can read other Business/Creator accounts' public follower counts and recent posts' like/comment counts — a sanctioned alternative to scrapers.

**Instagram (Instagram Login, read-only).**
- Rate limit (Meta, Business Use Case): *calls within 24h = 4800 × impressions* of your account, per app+user. Our expected usage is tens of calls per day at most — orders of magnitude below.
- Read the `X-Business-Use-Case-Usage` header every call; if usage gets high or error `80002` appears, **stop** and wait `estimated_time_to_regain_access` (Meta: continued calls delay recovery).
- Spread calls (snapshot job runs once daily, not bursty); request only needed fields/metrics; don't re-pull posts after their d30 snapshot except an occasional lifetime refresh.
- No publishing, commenting, or messaging — read-only scopes only (`instagram_business_basic`, `instagram_business_manage_insights`).
- Terms: Meta's Terms prohibit automated collection *without permission*; using the official API with your own authorised token is the permitted path. That's also why scrapers stay out of v1.
- Data handling: private repo; tokens in GitHub Actions secrets, never committed.

**TikTok (later).** Default limits 600 req/min per endpoint (sliding window; 429 on excess). We'd use a handful per week; same back-off rules.

**Telegram.** ≤ 1 message/sec per chat; we send a few messages a week.

**LLM / web search.** Cap web searches per run (e.g. 20); web fetch only URLs surfaced by search or the watchlist; per-run token budget; monthly spend alert.

## 12. Personalisation: profile.yaml

`profile.yaml` describes the creator: recurring characters, stated preferences, audience
hypotheses, schedule overrides and the educational-test status. Changes made through Telegram are
appended to `data/profile_updates.jsonl` and merged at load time, so the hand-written file is never
rewritten (`scripts/profile_store.py`).

- **Preferences** are true because the creator says so ("stated"); changing one needs their "yes".
- **Audience hypotheses** are only as true as the data shows; each tracks supporting and
  contradicting posts.
- **Characters** are loose canon: the brief may suggest callbacks but never enforces continuity.
  A rename matches on any known name or alias, so it can't create a duplicate.

The real creator's profile is private. This repository ships a fictional one (see `profile.yaml`).

## 13. Cost and failure handling

Estimated monthly: **~$5–15** (LLM brief well under $1–2/week at mid-tier OpenAI pricing; web search $10/1k calls + search content tokens — one tool call can trigger several billed searches, so cap and log them; replies a few $; Telegram free; GitHub Actions likely free — verify). Ceiling: $50 target, $100 hard. Set a monthly budget limit on the OpenAI API project.

Failure handling:
| Failure | Behaviour |
|---|---|
| IG API down / token expired | Brief still sent, "metrics unavailable" section; Telegram alert to re-auth |
| No new post detected | Tue 11pm check-in; brief notes the gap |
| Missing metrics | Fewer claims, explicit "can't conclude" section |
| LLM call fails | Send stats-only fallback brief generated by code |
| Validator keeps rejecting claims | Ship brief with offending claims removed + a note |
| Every run | Writes a run log to the repo |

### Cloud path
v1 already runs in the cloud: GitHub Actions jobs run with your laptop closed, and each run commits updated data back to this repo. What it lacks is *instant* replies (Telegram replies are polled every few hours).
| Stage | Runs on | Reply latency | Est. cost |
|---|---|---|---|
| v1 | GitHub Actions cron on `ubuntu-slim`: every run is a catch-up tick (poll; daily; Tue check-in; Wed brief) — GitHub starts only a few scheduled runs a day (observed 2026-11-28) | hours | ~$5.90/mo of the $12 free compute; budget cap $8 (decided 2026-11-21) |
| Optional upgrade (not planned; add if reply latency bothers you) | + small serverless webhook for Telegram (e.g. Cloud Run / Lambda / Workers) | seconds | likely free tier — verify |
| Optional | always-on small VPS running the bot + scheduler | seconds | ~$5/mo + upkeep |
The agent logic doesn't change between stages — only where it's triggered from.

API budget: OpenAI project limit set to **$20/month** (2026-11-07).

## 14. Build order

1. Meta app + Instagram Login; first read of all media + lifetime insights.
2. Import existing IG table; define formats, eras, characters together; generate a "missing data" checklist (incl. TikTok backfill) for you.
3. Stats + baselines → printed "state of the page" report. **Hand-check before any LLM is involved.**
4. Brief writer with labelled claims + citation validator.
5. Telegram send, Tue 11pm check-in, reply polling.
6. Web-search research + watchlist.
7. Scheduling on GitHub Actions (token stored as an Actions secret; no refresh needed).

### To verify at build time
- ✅ Development-mode app reads your own insights without App Review (confirmed by the step-1 pull, 2026-11-07).
- ✅ Token: system-user token never expires → **no refresh job**. Because it's permanent, it lives only in `.env` and GitHub Actions secrets; rotate/revoke in Meta business settings if ever exposed.
- GitHub Actions free-tier minutes for a private repo.
- (Later) TikTok API for Business eligibility for your account type.

### Decided 2026-11-07
- Timezone: Pacific (`America/Los_Angeles`).
- LLM provider: OpenAI API (separate API billing required).
- Legacy IG table received → `data/legacy_ig_table.md`.

## 15. Sources (verified 2026-11-07)

- Meta — Instagram media insights: https://developers.facebook.com/documentation/instagram-platform/reference/instagram-media/insights
- Meta — Graph API rate limiting: https://developers.facebook.com/docs/graph-api/overview/rate-limiting
- Meta — Hashtag search: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-facebook-login/hashtag-search.md
- Meta — Terms of Service: https://www.facebook.com/terms
- TikTok — API v2 rate limits: https://developers.tiktok.com/docs/en/tiktok-api-v2-rate-limit
- TikTok — API for Business, post data: https://business-api.tiktok.com/portal/docs/get-post-data-of-a-tiktok-account/v1.3
- Telegram — Bot API: https://core.telegram.org/bots/api · Bots FAQ: https://core.telegram.org/bots/faq
- OpenAI — API pricing (incl. web search tool): https://developers.openai.com/api/docs/pricing
- OpenAI — ChatGPT vs API billing: https://help.openai.com/en/articles/9039756-managing-billing-settings-on-chatgpt-web-and-platform
