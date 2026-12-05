"""Reply-agent checks: the code that decides which of the LLM's proposed updates get saved."""
import json

import pytest

import reply_agent
from conftest import FIXTURES

NEW_POST = "90000000000000027"
OLD_POST = "90000000000000025"
CTX = {
    "posts": [{"ig_media_id": NEW_POST, "labelled": False},
              {"ig_media_id": OLD_POST, "labelled": True}],
    "latest_brief_ideas": [{"number": 1}, {"number": 2}, {"number": 3}],
}


@pytest.fixture(autouse=True)
def no_raw_pulls(monkeypatch):
    # check() also accepts any post in the latest pull; tests use CTX only.
    monkeypatch.setattr(reply_agent, "latest_media", lambda: [])


def action(type_, fields=None, **kw):
    a = {"type": type_, "ig_media_id": None, "idea_number": None, "status": None, "op": None,
         "fields": [{"name": k, "value": v} for k, v in (fields or {}).items()]}
    a.update(kw)
    return a


@pytest.mark.parametrize("raw, expected", [
    ("12", "12"), ("1,588", "1,588"), ("12k", "12k"),
    ("1.5-2", "1.75"), ("1.5 – 2", "1.75"), ("2 to 3", "2.5"),
    ("1.5 - 2hrs", "1.75"), ("12s", "12"), ("3 hours", "3"), ("16 follows", "16"),
    ("about 2", None), ("8/10", None), ("", None),
])
def test_number_parsing(raw, expected):
    assert reply_agent._number(raw) == expected


def test_real_model_output_keeps_everything_and_fixes_the_range():
    proposal = json.loads((FIXTURES / "reply_example.json").read_text())["actions"][0]
    clean, problems = reply_agent.check(proposal, CTX)
    assert clean is not None
    assert clean["fields"]["effort_hours"] == "1.75"
    assert clean["fields"]["format"] == "relatable"
    assert clean["fields"]["ig_follows"] == "16"
    assert any("midpoint" in p for p in problems)


def test_one_bad_field_only_drops_that_field():
    a = action("post_details", {"length_s": "twelve", "ig_follows": "16"}, ig_media_id=OLD_POST)
    clean, problems = reply_agent.check(a, CTX)
    assert clean["fields"] == {"ig_follows": "16"}
    assert any(p.startswith("length_s") for p in problems)


def test_unknown_post_is_dropped():
    clean, problems = reply_agent.check(action("post_details", {"length_s": "12"}, ig_media_id="999"), CTX)
    assert clean is None and "unknown post" in problems[0]


def test_new_post_accepts_partial_details():
    clean, problems = reply_agent.check(action("post_details", {"length_s": "12"}, ig_media_id=NEW_POST), CTX)
    assert clean["fields"] == {"length_s": "12"} and not problems


def test_bad_format_is_dropped():
    a = action("post_details", {"format": "vlog", "length_s": "12"}, ig_media_id=OLD_POST)
    clean, problems = reply_agent.check(a, CTX)
    assert "format" not in clean["fields"] and any(p.startswith("format") for p in problems)


def test_dates_are_normalised():
    a = action("post_details", {"ig_follows": "5", "ig_follows_date": "11/21/2026"}, ig_media_id=OLD_POST)
    clean, _ = reply_agent.check(a, CTX)
    assert clean["fields"]["ig_follows_date"] == "2026-11-21"


def test_tiktok_fields_only_in_tiktok_actions():
    a = action("tiktok", {"tt_views": "12k", "length_s": "12"}, ig_media_id=OLD_POST)
    clean, problems = reply_agent.check(a, CTX)
    assert clean["fields"] == {"tt_views": "12k"}
    assert any("length_s" in p for p in problems)


@pytest.mark.parametrize("n, ok", [(1, True), (3, True), (4, False), (0, False)])
def test_idea_number_must_exist(n, ok):
    clean, _ = reply_agent.check(action("idea_status", idea_number=n, status="made"), CTX)
    assert (clean is not None) == ok


def test_profile_change_lists_are_split():
    a = action("profile", {"name": "Vibratissimo", "aliases": "Vibrato; Lusso"}, op="character")
    clean, _ = reply_agent.check(a, CTX)
    assert clean["fields"]["aliases"] == ["Vibrato", "Lusso"]


def test_unknown_profile_op_is_dropped():
    clean, problems = reply_agent.check(action("profile", {"x": "y"}, op="delete_everything"), CTX)
    assert clean is None and "unknown profile change" in problems[0]
