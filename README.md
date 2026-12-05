# Sax Content Assistant

A personal assistant for a saxophone content creator. Every week it reviews how recent Instagram videos performed, compares them with the creator's own baselines, and sends a short brief on Telegram. The brief proposes **one concrete experiment for the next video**, plus two backups. The creator replies in plain language ("made 1", "the new one is relatable, 12s, 16 follows"), and the assistant updates its records.

It's built around one rule: **code computes every number; the LLM only interprets, and code checks what it says.**

> **This is a generic public clone of a private repository.** I'm the repo owner and a saxophone content creator, and I use the private version every week for my own Instagram content. It has the same code, but runs on my real metrics, my profile and characters, and my messages to the bot, which is why it stays private. Changes are made there first and copied here.
>
> Everything in `data/`, `profile.yaml`, `watchlist.yaml`, `briefs/` and `reports/` in this repo is **sample data** (the creator is fictional; the watchlist names a few real public creators only so research has something to find) made by [`tools/make_sample_data.py`](tools/make_sample_data.py), so you can run the whole pipeline yourself. See [Try it](#try-it-with-the-sample-data).

---

## What a week looks like

| When (Pacific) | What happens |
|---|---|
| Wed, before the brief | **Research:** capped web search over the creator watchlist (`watchlist.yaml`) and hashtags; findings keep what was *seen* separate from the *guess* about why it worked, and only links the search really returned are kept. |
| Daily, ~9–10am | Pulls Instagram insights. Readings taken 2, 7 and 30 days after posting are saved as fixed-age snapshots. The bot asks about any new post it doesn't recognise yet. |
| Tue, ~11pm | If nothing has been posted since the last brief, a gentle check-in: "did you post, or running behind?" |
| **Wed, ~8pm** | **Weekly brief on Telegram:** a read on the last post, the state of the page, one experiment (hypothesis, the one variable changed, success metric, review dates) and two backup ideas, one of them low-effort. |
| Every run (scheduled every 15 min; GitHub actually starts a few a day) | Reads the creator's replies and acts on them, then catches up on anything due. |
| On any failure | A ⚠️ Telegram message linking to the error log. A skipped brief is reported too. |

GitHub starts scheduled runs best-effort, often hours late, so every run does whatever is due and catches up on anything missed. A late brief still goes out, and if it hasn't by Sunday, the creator gets an alert.

Video slots follow the creator's rhythm (a performance week, then a funny week, plus occasional educational posts). The assistant chooses *within* the slot; it doesn't change the rhythm.

## How it works

```mermaid
flowchart LR
    IG[Instagram API] --> Pull[ig_first_pull.py]
    You[Creator on Telegram] -->|replies| Bot[telegram_bot.py]
    Pull --> Raw[(data/raw/*.json)]
    Bot -->|commands| Files[(data/*.csv, *.jsonl)]
    Bot -->|free-form text| Agent[reply_agent.py<br/>LLM proposes → code checks]
    Agent --> Files
    Raw --> Build[build_db.py]
    Files --> Build
    Build --> DB[(posts.db<br/>rebuilt every run)]
    DB --> Stats[stats.py<br/>medians, outliers]
    Stats --> Report[reports/state_of_page.md]
    Stats --> Brief[brief.py<br/>LLM writes → validator checks]
    Profile[profile.yaml<br/>+ confirmed updates] --> Brief
    Brief --> Briefs[briefs/date.md]
    Briefs --> Bot
```

**Text files are the source of truth; the database is derived.** Raw API pulls, labels, the fill-in sheet, ideas and profile changes are plain files in git. `posts.db` (SQLite) is deleted and rebuilt from them on every run, so a bad import can't corrupt anything, and every number can be traced to a file.

### Where the LLM is used, and how it's kept honest

| | LLM's job | Code's job |
|---|---|---|
| **Weekly brief** (`brief.py`) | Read the computed stats and profile; write the brief in a fixed JSON structure | Reject the brief if an *observed* claim cites no post, any number isn't in the data (within display rounding), the wording implies cause ("led to", "drove"), the idea doesn't fit the slot or the 4–8h budget, and more. Problems go back to the model, up to 2 retries; nothing is saved until it passes. |
| **Creative loop** (`creative.py`) | Three roles per pitch: a *director* develops three different takes on one audience observation and names the moment a viewer would send to a friend; a *writer* turns the chosen take into a hook (+2 alternatives), opening, second-by-second beats, turn and ending; an *editor* reads only the result and scores clarity, voice, payoff and feasibility 1–10 | Each editor score must quote the treatment word for word. A pitch reaches the brief only at ≥ 9 on all four; execution notes go back to the writer, premise notes to the director; after 2 failed revisions it's shelved (an empty slot beats a weak idea). `calibrate_editor.py` checks the editor's ranking against the creator's own ratings of past posts. |
| **Free-form replies** (`reply_agent.py`) | Turn a message into proposed updates (post details, TikTok numbers, idea status, profile changes) | Check each field: does the post exist, is the field allowed, does the number or date parse. Bad fields are dropped and reported; data updates are applied; **profile changes wait for the creator's "yes"**. |
| Everything else | — | Fetching, statistics, scheduling, sending: plain code. |

Every claim in a brief carries a label: **observed** (a fact in the data, with a citation), **interpretation**, **speculation** or **caution**. Analysis rules live in [DESIGN.md §7](DESIGN.md): compare rates per 1k reach rather than raw counts, use medians per format, require at least 5 posts before a baseline, keep outliers separate, never pool platforms, and use correlation language only.

## Tech

- **Python 3.12+**, mostly the standard library. Dependencies: `openai`, `PyYAML`; `pytest` for tests.
- **Instagram Graph API** (read-only scopes), politely rate-limited: it stops instead of retrying when Meta signals throttling.
- **OpenAI Responses API** with strict JSON-schema output. Model: `gpt-6.1-sol` (configurable).
- **Telegram Bot API** via polling, so no server is needed.
- **GitHub Actions** on the 1-vCPU `ubuntu-slim` runner. A Pacific-time gate handles daylight saving, since GitHub cron is UTC-only.

**Running cost:** well under GitHub's free $12/month of Actions compute (budget cap $8; the schedule is set for at most ~$5.90), plus about $0.05 per weekly brief and well under a cent per free-form reply on OpenAI.

## Repository layout

```
scripts/
  ig_first_pull.py   Instagram pull (all posts, or --recent-days N for the daily job)
  build_db.py        rebuilds posts.db from data/; tags d2/d7/d30 snapshots; writes the fill-in sheet
  stats.py           baselines + "state of the page" report (no LLM)
  research.py        weekly web research over the watchlist (capped, URL-checked)
  brief.py           weekly brief writer + validator
  creative.py        director → writer → editor loop that gates each pitch
  calibrate_editor.py  scores past posts blind to check the editor against the creator's taste
  telegram_bot.py    send brief, check-in, poll replies, commands, alerts
  reply_agent.py     free-form message → checked updates
  profile_store.py   profile.yaml + confirmed changes, merged at load time
  scheduled.py       what each scheduled run does; Pacific-time gate
data/
  raw/               every Instagram pull, as returned by the API
  research/          each week's research findings (seen / guess / link / size)
  post_labels.csv    format / slot / characters per post
  fill_in.csv        hand-entered data: length, follows, hook, TikTok numbers…
  ideas.jsonl        every idea ever suggested, plus made/rejected/parked
  profile_updates.jsonl, inbox.jsonl, *_state.json   bot-written logs and state
briefs/              each weekly brief: .md (full), .json (raw), .summary.txt (Telegram)
reports/             state_of_page.md, regenerated before each brief
watchlist.yaml       creators and hashtags research watches (sample here)
profile.yaml         who the creator is: characters, preferences, schedule (hand-edited)
tools/               make_sample_data.py: the fictional data this showcase ships with
schema.sql           posts.db schema
tests/               pytest suite
DESIGN.md            the design and decisions (source of truth)
STATUS.md            build progress and handoff notes
```

## Try it with the sample data

No API keys needed until the last step:
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python tools/make_sample_data.py      # fictional creator, 23 posts
.venv/bin/python scripts/build_db.py            # rebuilds data/posts.db
.venv/bin/python scripts/stats.py               # -> reports/state_of_page.md
.venv/bin/python -m pytest -q                   # the test suite
OPENAI_API_KEY=sk-... .venv/bin/python scripts/research.py   # optional: web research (~$0.15)
OPENAI_API_KEY=sk-... .venv/bin/python scripts/brief.py      # optional: a real brief (~$0.05)
```
A brief generated from the sample data is already in [`briefs/`](briefs/).

## Running it for real

### First-time setup
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env        # fill in the keys; .env is git-ignored
.venv/bin/python scripts/ig_first_pull.py
.venv/bin/python scripts/build_db.py
.venv/bin/python scripts/telegram_bot.py setup   # after messaging your bot once
```
For the schedule, add the same keys as GitHub repo secrets (`gh secret set -f .env`) and uncomment the `schedule:` block in `.github/workflows/assistant.yml`. In this showcase it's off, since there are no secrets. Keep a real instance's repository **private**: the bot commits the creator's metrics and messages.

### Day to day
- **Always `git pull` first.** The scheduled bot commits data to `main` every few hours.
- Run any job by hand: GitHub → Actions → **assistant** → Run workflow → choose `poll`, `daily`, `checkin`, `brief` or `alert-test`. Tick *force* to ignore the time window.
  Locally: `.venv/bin/python scripts/scheduled.py brief --force`.
- Read the numbers without an LLM: `.venv/bin/python scripts/stats.py` → `reports/state_of_page.md`.

### Talking to the bot

| You send | It does |
|---|---|
| `made 1` · `reject 2: too cheesy` · `park 3: no time` | Updates that idea's status (1 = main, 2–3 = backups). Later briefs see it, reason included. |
| `posted` · `behind` · `skip` | Answers the Tuesday check-in. |
| "the new key one is relatable, 12s, 16 follows, effort 1.5–2h" | Labels the post and fills in its data (ranges become midpoints). |
| "tt for practice room: 12k views, 300 shares" | Records TikTok numbers. |
| "Vibrato is called Vibratissimo now" | Proposes a profile change. Reply `yes` to save it, `no` to drop it. |
| `help` | Lists commands. |

## Testing

```bash
.venv/bin/python -m pytest -q
```
There are 127 tests, running in under a second, with no network calls; file writes go to temporary folders. They cover the brief validator, the reply-agent checks (including a saved model output), the research checks, the profile log, the Telegram commands, the schedule gate across daylight-saving changes, snapshot tagging, and the statistics rules. They run on every code push via `.github/workflows/tests.yml`.

## Status and roadmap

| | |
|---|---|
| ✅ | Instagram pull · labels and legacy import · stats report · brief writer · Telegram (commands + reply agent) · research + watchlist · scheduling · tests |
| Next | A second research source for Instagram/TikTok numbers (e.g. Virlo or Meta Business Discovery), see [DESIGN.md §10](DESIGN.md) |
| Later | TikTok API (TikTok numbers are entered by hand for now) · watching videos / retention curves · dashboard |

## Data and privacy

In a real instance, `data/` holds the creator's own post metrics and messages to the bot, so that repository must be private; this showcase contains only fictional data. API tokens live only in a git-ignored `.env` and in GitHub Actions secrets. The Instagram token never expires, so it should be revoked in Meta Business Settings if it's ever exposed. All Instagram access is read-only through the official API; no scraping.

---

*Design rationale, decisions and their dates: [DESIGN.md](DESIGN.md). Build log and next steps: [STATUS.md](STATUS.md).*
