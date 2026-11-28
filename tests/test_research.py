"""Research (step 6): what code keeps from the web-search agent, and how the brief uses it."""
import pytest

import brief
import research
import scheduled

WATCH = {"rejected": ["somecreator"], "known": {"knowncreator", "somecreator"}, "active": [], "hashtags": []}
SOURCES = {research.norm_url("https://www.youtube.com/watch?v=abc"),
           research.norm_url("https://example.com/article")}


def finding(**kw):
    f = {"creator": "knowncreator", "ring": "core", "url": "https://youtube.com/watch?v=abc",
         "observation": "A 44-second clip titled 'I Was Wrong' with 9,968 views.",
         "guess": "Maybe the changed-opinion hook.", "creator_size": "442K on YouTube",
         "relevance": "Try an honest changed-opinion hook."}
    f.update(kw)
    return f


def suggestion(**kw):
    c = {"handle": "newsaxguy", "platform": "tiktok", "ring": "core", "why": "funny",
         "size": None, "url": "https://example.com/article"}
    c.update(kw)
    return c


@pytest.mark.parametrize("a, b", [
    ("https://www.youtube.com/watch?v=abc", "http://youtube.com/watch?utm_source=openai"),
    ("https://example.com/article/", "https://EXAMPLE.com/article#top"),
])
def test_norm_url_ignores_noise(a, b):
    assert research.norm_url(a) == research.norm_url(b)


def test_clean_strips_inline_citations():
    text = "Shows 319 comments. ([imginn.com](https://imginn.com/p/x/?utm_source=openai))"
    assert research.clean(text) == "Shows 319 comments."


def test_good_finding_is_kept():
    kept, dropped = research.check({"findings": [finding()], "suggested_creators": []}, SOURCES, WATCH)
    assert len(kept["findings"]) == 1 and dropped == []


def test_invented_url_is_dropped():
    kept, dropped = research.check(
        {"findings": [finding(url="https://made-up.example/x")], "suggested_creators": []}, SOURCES, WATCH)
    assert kept["findings"] == [] and "not from the search" in dropped[0]


def test_observation_must_not_explain():
    f = finding(observation="It went viral because the hook is great.")
    kept, dropped = research.check({"findings": [f], "suggested_creators": []}, SOURCES, WATCH)
    assert kept["findings"] == [] and "explains" in dropped[0]


@pytest.mark.parametrize("handle, reason", [
    ("@Somecreator", "you rejected"), ("knowncreator", "already on the watchlist")])
def test_rejected_and_known_creators_are_not_suggested(handle, reason):
    kept, dropped = research.check(
        {"findings": [], "suggested_creators": [suggestion(handle=handle)]}, SOURCES, WATCH)
    assert kept["suggested_creators"] == [] and reason in dropped[0]


def test_new_creator_with_real_url_is_suggested():
    kept, _ = research.check({"findings": [], "suggested_creators": [suggestion()]}, SOURCES, WATCH)
    assert kept["suggested_creators"][0]["handle"] == "newsaxguy"


def test_load_watchlist(tmp_path, monkeypatch):
    p = tmp_path / "watchlist.yaml"
    p.write_text("creators:\n"
                 "  - {handle: a, status: active, ring: core, why: x}\n"
                 "  - {handle: b, status: rejected, ring: core, why: y}\n"
                 "hashtags:\n  - {tag: musicianhumor, status: active}\n")
    monkeypatch.setattr(research, "WATCHLIST", p)
    w = research.load_watchlist()
    assert [c["handle"] for c in w["active"]] == ["a"]
    assert w["rejected"] == ["b"] and w["known"] == {"a", "b"} and len(w["hashtags"]) == 1


# --- brief side ------------------------------------------------------------------------

FINDINGS = [dict(finding(), id="r20261128-4")]


def test_research_pick_must_exist():
    errors = []
    brief.check_research([{"finding_id": "r-nope", "application": "x"}], FINDINGS, errors)
    assert "not a finding id" in errors[0]


def test_research_pick_numbers_must_come_from_the_finding():
    errors = []
    brief.check_research([{"finding_id": "r20261128-4", "application": "Aim for 50,000 views."}],
                         FINDINGS, errors)
    assert "50,000" in errors[0]
    errors = []
    brief.check_research([{"finding_id": "r20261128-4",
                           "application": "Their 44-second clip reached 9,968 views; they're 442K."}],
                         FINDINGS, errors)
    assert errors == []


def test_at_most_three_research_picks():
    errors = []
    brief.check_research([{"finding_id": "r20261128-4", "application": "x"}] * 4, FINDINGS, errors)
    assert any("at most 3" in e for e in errors)


def test_brief_without_research_still_renders():
    lines = brief.render_research([], None)
    assert "No research this week" in "\n".join(lines)


def test_research_runs_before_the_brief_and_is_in_the_weekly_job():
    steps = [s[0] for s in scheduled.STEPS["brief"]]
    assert steps.index("scripts/research.py") < steps.index("scripts/brief.py")


def test_suggestion_text_is_cleaned_too():
    c = suggestion(why="Comedic tutorials. ([youtube.com](https://youtube.com/x?utm_source=openai))")
    kept, _ = research.check({"findings": [], "suggested_creators": [c]}, SOURCES, WATCH)
    assert kept["suggested_creators"][0]["why"] == "Comedic tutorials."
