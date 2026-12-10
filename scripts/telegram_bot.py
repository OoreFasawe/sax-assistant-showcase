#!/usr/bin/env python3
"""Build step 5 (part 1): Telegram — send the brief, Tuesday check-in, reply commands.

    python3 scripts/telegram_bot.py setup         # once, after you've sent your bot a message
    python3 scripts/telegram_bot.py send-brief    # latest brief (or pass briefs/<date>.md)
    python3 scripts/telegram_bot.py checkin       # Tue ~11pm: nudge only if nothing new was posted
    python3 scripts/telegram_bot.py poll          # read your replies and act on them
    python3 scripts/telegram_bot.py check-new-posts   # ask about posts that have no label yet
    python3 scripts/telegram_bot.py notify "text"     # send a one-off message (failure alerts)

Reads TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID from .env. Commands are standard library only;
free-form replies and check-new-posts use the reply agent, so run with .venv/bin/python.
Polling (not a webhook) is deliberate (DESIGN.md §13): Telegram holds unread updates for 24h,
so polling every few hours from GitHub Actions is enough and needs no server.
"""
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from ig_first_pull import load_env

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"
IDEAS = ROOT / "data" / "ideas.jsonl"
INBOX = ROOT / "data" / "inbox.jsonl"          # check-in answers + free-form replies
STATE = ROOT / "data" / "telegram_state.json"  # last update id seen, last brief sent
RAW = ROOT / "data" / "raw"

HELP = (
    "Commands (numbers refer to the latest brief: 1 = main idea, 2 and 3 = backups):\n"
    "  made 1 · reject 2: too cheesy · park 3: no time\n"
    "  posted · behind · skip  (answers to the Tuesday check-in)\n"
    "Or just write normally, e.g. \"the new key one is relatable, 15s, 40 follows\" or\n"
    "\"tt for practice room: 12k views, 300 shares\". Profile changes wait for your yes."
)
STATUS_WORDS = {"made": "made", "reject": "rejected", "rejected": "rejected",
                "park": "parked", "parked": "parked"}


class TelegramError(Exception):
    pass


# ---------------------------------------------------------------------------------------
# Bot API (https://core.telegram.org/bots/api)
# ---------------------------------------------------------------------------------------

# GitHub's runners occasionally can't reach Telegram for a moment ("Network is unreachable",
# read timeouts: Dec 5 and Dec 9 2026). Only read-only calls are retried: retrying a send
# after a timeout could deliver the same message twice.
RETRY_DELAYS = (5, 20)
POLL_OUTAGE_ALERT_HOURS = 6   # unread messages wait 24h, so a shorter outage loses nothing


def api(token, method, params=None, file_field=None, file_path=None, retries=False):
    delays = RETRY_DELAYS if retries else ()
    for delay in delays:
        try:
            return _api_once(token, method, params, file_field, file_path)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if isinstance(e, urllib.error.HTTPError):
                raise
            print(f"{method}: network error ({e}); retrying in {delay}s", file=sys.stderr)
            time.sleep(delay)
    return _api_once(token, method, params, file_field, file_path)


def _api_once(token, method, params=None, file_field=None, file_path=None):
    url = f"https://api.telegram.org/bot{token}/{method}"
    if file_path:
        # Multipart by hand so we stay dependency-free; only sendDocument needs it.
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in (params or {}).items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        p = Path(file_path)
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
                     f'filename="{p.name}"\r\nContent-Type: text/markdown\r\n\r\n'.encode())
        parts.append(p.read_bytes() + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(url, data=b"".join(parts),
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    else:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(params or {}).encode())
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.load(resp)
    except urllib.error.HTTPError as e:
        body = json.load(e)
    if not body.get("ok"):
        # Never echo the URL: it contains the token.
        raise TelegramError(f"{method}: {body.get('error_code')} {body.get('description')}")
    return body["result"]


def send(token, chat_id, text):
    # Plain text on purpose: Markdown mode rejects messages with unescaped _ * [ characters,
    # which captions and idea pitches are full of.
    for i in range(0, len(text), 4000):   # Telegram's limit is 4096 chars per message
        api(token, "sendMessage", {"chat_id": chat_id, "text": text[i:i + 4000],
                                   "disable_web_page_preview": "true"})


# ---------------------------------------------------------------------------------------
# Local state
# ---------------------------------------------------------------------------------------

def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {"offset": 0}


def save_state(state):
    STATE.write_text(json.dumps(state, indent=2) + "\n")


def append_jsonl(path, row):
    with path.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def latest_brief_ideas():
    """The most recent brief's ideas, numbered 1 = main, 2–3 = backups (same as the summary)."""
    if not IDEAS.exists():
        return None, []
    rows = [json.loads(l) for l in IDEAS.read_text().splitlines() if l.strip()]
    proposals = [r for r in rows if r.get("type") != "status"]
    mains = [r for r in proposals if r["kind"] == "main"]
    if not mains:
        return None, []
    brief = mains[-1]["brief"]
    order = {"main": 1, "backup1": 2, "backup2": 3}
    ideas = sorted((r for r in proposals if r["brief"] == brief), key=lambda r: order[r["kind"]])
    return brief, ideas


def config(need_chat=True):
    env = load_env(ENV)
    token = env.get("TELEGRAM_BOT_TOKEN")
    if not token:
        sys.exit("TELEGRAM_BOT_TOKEN missing from .env — create a bot with @BotFather first.")
    chat = env.get("TELEGRAM_CHAT_ID")
    if need_chat and not chat:
        sys.exit("TELEGRAM_CHAT_ID missing from .env — run: python3 scripts/telegram_bot.py setup")
    return token, chat


# ---------------------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------------------

def cmd_setup():
    token, existing = config(need_chat=False)
    me = api(token, "getMe")
    updates = api(token, "getUpdates", {"timeout": 0})
    chats = {}
    for u in updates:
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") == "private":
            chats[chat["id"]] = chat.get("username") or chat.get("first_name")
    if not chats:
        sys.exit(f"No messages yet. Open Telegram, send @{me['username']} any message, then rerun.")
    if len(chats) > 1:
        listing = ", ".join(f"{cid} ({who})" for cid, who in chats.items())
        sys.exit(f"Several people have messaged the bot: {listing}. Add the right one to .env as "
                 "TELEGRAM_CHAT_ID=<id> yourself.")
    chat_id, who = next(iter(chats.items()))
    if existing and str(existing) != str(chat_id):
        sys.exit(f".env already has TELEGRAM_CHAT_ID={existing}, but the message came from "
                 f"{chat_id}. Fix .env by hand.")
    if not existing:
        with ENV.open("a") as f:
            f.write(f"\nTELEGRAM_CHAT_ID={chat_id}\n")
    # Skip the setup message(s) so `poll` starts from here.
    state = load_state()
    state["offset"] = max(u["update_id"] for u in updates) + 1
    save_state(state)
    send(token, chat_id, f"🎷 Connected. I'm @{me['username']}; I'll send the weekly brief here.\n\n{HELP}")
    print(f"Connected to {who} (chat {chat_id}); saved TELEGRAM_CHAT_ID to .env and sent a test message.")


def cmd_send_brief(path=None):
    token, chat = config()
    if path is None:
        brief, _ = latest_brief_ideas()
        if not brief:
            sys.exit("No brief found in data/ideas.jsonl — run scripts/brief.py first.")
        path = brief
    md = ROOT / path
    summary = Path(str(md).removesuffix(".md") + ".summary.txt")
    if not md.exists() or not summary.exists():
        sys.exit(f"{md.relative_to(ROOT)} or its .summary.txt is missing.")
    send(token, chat, summary.read_text())
    api(token, "sendDocument", {"chat_id": chat, "caption": "Full brief"}, "document", md)
    state = load_state()
    state["last_brief_sent"] = {"brief": str(md.relative_to(ROOT)), "at": now_iso()}
    save_state(state)
    print(f"Sent {md.relative_to(ROOT)} (summary + file).")


def latest_post_time():
    pulls = sorted(RAW.glob("ig_pull_*.json"))
    if not pulls:
        return None, None
    media = json.loads(pulls[-1].read_text()).get("media", [])
    if not media:
        return None, pulls[-1]
    newest = max(m["timestamp"] for m in media)
    return datetime.fromisoformat(newest.replace("+0000", "+00:00")), pulls[-1]


def cmd_checkin():
    """DESIGN.md §3: Tue ~11pm, nudge only if no new post appeared since the last brief.
    Uses the newest IG pull, so run scripts/ig_first_pull.py first (step 7 chains them)."""
    token, chat = config()
    _, ideas = latest_brief_ideas()
    if not ideas:
        sys.exit("No brief yet, so nothing to check against.")
    brief_at = datetime.fromisoformat(ideas[0]["created_at"])
    post_at, pull = latest_post_time()
    if post_at and post_at > brief_at:
        print(f"New post at {post_at:%Y-%m-%d %H:%M} UTC is after the brief; no check-in needed.")
        return
    send(token, chat, "🎷 Tuesday check-in: I haven't seen a new post since the last brief "
         f"({brief_at:%b} {brief_at.day}). Did you post, or running behind?\n"
         "Reply: posted · behind · skip (this week)")
    print("Sent check-in.")


def handle(text, state):
    """Act on one message from you. Returns the reply to send. `state` may gain or lose
    pending profile changes (they wait for your yes/no)."""
    t = text.strip()
    low = t.lower().rstrip(".!")
    if low in ("help", "/help", "/start"):
        return HELP
    if state.get("pending") and low in ("yes", "y", "no", "n"):
        pending = state.pop("pending")
        if low.startswith("n"):
            return "Dropped — your profile is unchanged."
        import profile_store
        for a in pending["actions"]:
            profile_store.record(a["op"], a["fields"], pending["message"])
        return f"Saved {len(pending['actions'])} profile change(s). The next brief will use them."
    m = re.fullmatch(r"(made|reject(?:ed)?|park(?:ed)?)\s+(\d+)\s*(?::\s*(.*))?", t, re.I | re.S)
    if m:
        status, n, reason = STATUS_WORDS[m.group(1).lower()], int(m.group(2)), (m.group(3) or "").strip()
        brief, ideas = latest_brief_ideas()
        if not 1 <= n <= len(ideas):
            return f"The latest brief has only {len(ideas)} ideas."
        idea = ideas[n - 1]
        append_jsonl(IDEAS, {"type": "status", "brief": brief, "kind": idea["kind"],
                             "status": status, "reason": reason or None, "at": now_iso()})
        short = idea["pitch"][:90] + ("…" if len(idea["pitch"]) > 90 else "")
        return f"Marked {n} as {status}{f' ({reason})' if reason else ''}:\n{short}"
    if low in ("posted", "behind", "skip"):
        append_jsonl(INBOX, {"type": "checkin", "answer": low, "at": now_iso()})
        return {"posted": "Nice — I'll pick it up on the next Instagram pull.",
                "behind": "No stress. The brief stays the same; post when it's ready.",
                "skip": "Got it, skipping this week. The rhythm continues next week."}[low]
    return handle_freeform(t, state)


def handle_freeform(t, state):
    """Anything that isn't a command goes to the reply agent (needs the .venv packages)."""
    append_jsonl(INBOX, {"type": "freeform", "text": t, "at": now_iso()})
    env = load_env(ENV)
    if not env.get("OPENAI_API_KEY"):
        return "Saved your message, but OPENAI_API_KEY is missing so I can't read it yet."
    try:
        import reply_agent
        reply, pending = reply_agent.handle_message(
            t, env["OPENAI_API_KEY"], env.get("OPENAI_MODEL") or "gpt-6.1-sol")
    except Exception as e:  # never lose a message to a crash; it's already in the inbox
        print(f"reply agent failed: {type(e).__name__}: {e}", file=sys.stderr)
        return "Saved your message, but I couldn't process it this time (error logged)."
    if pending:
        if state.get("pending"):
            reply += "\n\n(This replaces the earlier unconfirmed profile change.)"
        state["pending"] = {"message": t, "actions": pending, "at": now_iso()}
    return reply


def cmd_check_new_posts():
    """Ask about posts the pull found but post_labels.csv doesn't have, once per post."""
    token, chat = config()
    import reply_agent
    state = load_state()
    asked = set(state.get("asked_posts", []))
    new = [m for m in reply_agent.unlabelled_posts() if m["id"] not in asked]
    for m in new:
        caption = (m.get("caption") or "").split("\n")[0][:100]
        when = datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00"))
        send(token, chat, f"🆕 New post found: \"{caption}\" ({when:%b} {when.day})\n{m.get('permalink', '')}\n\n"
             "What is it? Tell me in your own words, e.g. \"relatable, 15s, 40 follows so far, "
             "hook: me refusing to transpose, effort 3h, 8/10\".")
        asked.add(m["id"])
    state["asked_posts"] = sorted(asked)
    save_state(state)
    print(f"Asked about {len(new)} new post(s).")


def cmd_poll():
    token, chat = config()
    state = load_state()
    try:
        updates = api(token, "getUpdates", {"offset": state.get("offset", 0), "timeout": 0},
                      retries=True)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        if isinstance(e, urllib.error.HTTPError):
            raise
        # Telegram keeps unread messages for 24h and the next tick is ~15 min away, so a blip
        # isn't worth an alert. Only a long outage is: then fail the run so it gets noticed.
        now = datetime.now(timezone.utc)
        since = state.setdefault("poll_unreachable_since", now.isoformat(timespec="seconds"))
        save_state(state)
        hours = (now - datetime.fromisoformat(since)).total_seconds() / 3600
        if hours >= POLL_OUTAGE_ALERT_HOURS:
            raise TelegramError(f"Telegram unreachable for {hours:.0f}h (since {since}): {e}") from e
        print(f"Telegram unreachable ({e}); will try again next run.")
        return
    state.pop("poll_unreachable_since", None)
    handled = 0
    for u in updates:
        state["offset"] = u["update_id"] + 1
        msg = u.get("message") or {}
        # Anyone can find and message a bot; only your chat is listened to.
        if str((msg.get("chat") or {}).get("id")) != str(chat) or not msg.get("text"):
            continue
        send(token, chat, handle(msg["text"], state))
        handled += 1
        save_state(state)   # after each message, so a crash never replays a handled command
    save_state(state)
    print(f"Handled {handled} message(s).")


def main():
    args = sys.argv[1:]
    if not args or args[0] not in ("setup", "send-brief", "checkin", "poll", "check-new-posts", "notify"):
        sys.exit(__doc__)
    if args[0] == "notify":   # used by the scheduled job to alert you when a run fails
        token, chat = config()
        send(token, chat, " ".join(args[1:]) or "(empty notification)")
        return
    try:
        {"setup": cmd_setup, "checkin": cmd_checkin, "poll": cmd_poll,
         "check-new-posts": cmd_check_new_posts,
         "send-brief": lambda: cmd_send_brief(args[1] if len(args) > 1 else None)}[args[0]]()
    except TelegramError as e:
        sys.exit(f"Telegram said no: {e}")


if __name__ == "__main__":
    main()
