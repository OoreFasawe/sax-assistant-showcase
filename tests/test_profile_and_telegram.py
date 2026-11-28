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
