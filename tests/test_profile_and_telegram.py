"""Profile log merging, and the Telegram commands that are handled by code (no LLM)."""
import json

import pytest

import telegram_bot


# --- profile_store ---------------------------------------------------------------------

def roster(p):
    return p.load_profile()["characters"]["roster"]


def test_rename_via_alias_keeps_one_character(profile_tmp):
    before = len(roster(profile_tmp))
    profile_tmp.record("character", {"name": "Vibratissimo", "aliases": ["Vibrato"]}, "rename")
    chars = roster(profile_tmp)
    assert len(chars) == before
    c = next(c for c in chars if c["name"] == "Vibratissimo")
    assert {"Vibrato", "Lusso", "Velluto"} <= set(c["aliases"])
    assert c["personality"] == "Italian"          # existing details survive the rename


def test_new_character_is_added(profile_tmp):
    profile_tmp.record("character", {"name": "Boris", "reed": "5"}, "new")
    assert any(c["name"] == "Boris" for c in roster(profile_tmp))


def test_schedule_override_replaces_same_week(profile_tmp):
    profile_tmp.record("schedule_override", {"week_of": "2026-11-16", "slot": "funny"}, "m")
    ovs = profile_tmp.load_profile()["schedule"]["overrides"]
    assert [o["slot"] for o in ovs if str(o["week_of"]) == "2026-11-16"] == ["funny"]


def test_profile_yaml_is_never_rewritten(profile_tmp):
    text = profile_tmp.PROFILE.read_text()
    profile_tmp.record("add_preference", {"statement": "No characters in edu"}, "m")
    assert profile_tmp.PROFILE.read_text() == text
    assert "No characters in edu" in profile_tmp.UPDATES.read_text()


def test_bad_change_is_not_written(profile_tmp):
    with pytest.raises(ValueError):
        profile_tmp.record("delete_everything", {}, "m")
    assert not profile_tmp.UPDATES.exists()


# --- telegram commands -----------------------------------------------------------------

@pytest.fixture
def bot(tmp_path, ideas_file, monkeypatch):
    monkeypatch.setattr(telegram_bot, "IDEAS", ideas_file)
    monkeypatch.setattr(telegram_bot, "INBOX", tmp_path / "inbox.jsonl")
    monkeypatch.setattr(telegram_bot, "load_env", lambda path: {})   # no API key: no LLM calls
    return telegram_bot


def status_rows(path):
    return [json.loads(l) for l in path.read_text().splitlines() if '"type": "status"' in l]


def test_reject_with_reason_is_logged(bot, ideas_file):
    reply = bot.handle("reject 2: too easy", {})
    assert "rejected" in reply
    row = status_rows(ideas_file)[-1]
    assert (row["kind"], row["status"], row["reason"]) == ("backup1", "rejected", "too easy")


def test_made_is_case_insensitive(bot, ideas_file):
    bot.handle("Made 1", {})
    assert status_rows(ideas_file)[-1]["status"] == "made"


def test_out_of_range_number_is_explained(bot, ideas_file):
    assert "only 3 ideas" in bot.handle("made 9", {})
    assert status_rows(ideas_file) == []


def test_checkin_answer_goes_to_inbox(bot):
    bot.handle("posted", {})
    assert json.loads(bot.INBOX.read_text())["answer"] == "posted"


def test_freeform_without_key_is_saved_not_lost(bot):
    reply = bot.handle("the new key one is relatable", {})
    assert "OPENAI_API_KEY is missing" in reply
    assert "relatable" in bot.INBOX.read_text()


def test_yes_applies_pending_profile_change(bot, profile_tmp):
    state = {"pending": {"message": "m", "actions": [
        {"op": "add_preference", "fields": {"statement": "Keep edu under 15s"}}]}}
    assert "Saved 1 profile change" in bot.handle("yes", state)
    assert "pending" not in state
    assert "Keep edu under 15s" in profile_tmp.UPDATES.read_text()


def test_no_drops_pending_profile_change(bot, profile_tmp):
    state = {"pending": {"message": "m", "actions": [
        {"op": "add_preference", "fields": {"statement": "x"}}]}}
    assert "Dropped" in bot.handle("no", state)
    assert not profile_tmp.UPDATES.exists()


# --- network blips while polling ------------------------------------------------------------

class _Resp:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, *a):
        return json.dumps(self.body).encode()


@pytest.fixture
def poll_env(tmp_path, monkeypatch):
    import telegram_bot
    monkeypatch.setattr(telegram_bot, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(telegram_bot, "config", lambda: ("token", "1"))
    monkeypatch.setattr(telegram_bot.time, "sleep", lambda s: None)
    return telegram_bot


def test_poll_retries_a_blip(poll_env, monkeypatch, capsys):
    calls = []

    def urlopen(req, timeout):
        calls.append(1)
        if len(calls) < 3:
            raise poll_env.urllib.error.URLError(OSError(101, "Network is unreachable"))
        return _Resp({"ok": True, "result": []})
    monkeypatch.setattr(poll_env.urllib.request, "urlopen", urlopen)
    poll_env.cmd_poll()
    assert len(calls) == 3 and "Handled 0" in capsys.readouterr().out


def test_short_outage_passes_quietly_long_one_fails(poll_env, monkeypatch):
    def down(req, timeout):
        raise TimeoutError("The read operation timed out")
    monkeypatch.setattr(poll_env.urllib.request, "urlopen", down)
    poll_env.cmd_poll()                      # first failure: no exception, outage start recorded
    state = json.loads(poll_env.STATE.read_text())
    assert "poll_unreachable_since" in state
    state["poll_unreachable_since"] = "2000-01-01T00:00:00+00:00"
    poll_env.STATE.write_text(json.dumps(state))
    with pytest.raises(poll_env.TelegramError, match="unreachable"):
        poll_env.cmd_poll()


def test_recovery_clears_the_outage(poll_env, monkeypatch):
    poll_env.STATE.write_text(json.dumps({"offset": 0, "poll_unreachable_since": "2026-12-09T11:00:00+00:00"}))
    monkeypatch.setattr(poll_env.urllib.request, "urlopen", lambda req, timeout: _Resp({"ok": True, "result": []}))
    poll_env.cmd_poll()
    assert "poll_unreachable_since" not in json.loads(poll_env.STATE.read_text())


def test_sends_are_not_retried(poll_env, monkeypatch):
    calls = []

    def down(req, timeout):
        calls.append(1)
        raise TimeoutError("timed out")
    monkeypatch.setattr(poll_env.urllib.request, "urlopen", down)
    with pytest.raises(TimeoutError):
        poll_env.send("token", "1", "hi")
    assert len(calls) == 1
