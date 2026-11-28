"""The brief validator is what stops the LLM from inventing numbers or claims (DESIGN.md §7).
These use a tiny hand-made dataset so they don't change when real numbers do."""
import copy

import pytest

import brief

FACTS = {
    "posts": [
        {"id": "2026-11-12-wood-vs-plastic", "platform": "ig", "format": "sketch", "era": "current",
         "metrics": {"reach": 2663, "skip_rate_pct": 28.1, "completion_pct": 82, "saves_per_1k_reach": 3.8},
         "vs_cell_median": {}, "age_days": 3, "length_s": 22, "effort_hours": None,
         "self_rating_of_10": None},
        {"id": "2026-11-02-practice-room", "platform": "ig", "format": "relatable", "era": "current",
         "metrics": {"reach": 37036, "follows_per_1k_reach": 0.5}, "vs_cell_median": {"saves_1k": 1.7},
         "age_days": 13, "length_s": 10, "effort_hours": None, "self_rating_of_10": None},
    ],
    "baselines": [
        {"platform": "ig", "format": "performance", "era": "current", "metric": "follows_1k",
         "median": 2.5, "n": 9, "status": "ok"},
    ],
}
ALLOWED = ["sketch", "relatable"]
WOOD = "2026-11-12-wood-vs-plastic"


def claim(text, cites=(WOOD,), label="observed"):
    return {"label": label, "text": text, "cites": list(cites)}


def make_brief(**overrides):
    b = {
        "headline": "A funny week.",
        "last_post": {"post_id": WOOD, "read": [
            claim("It has a 28.1% skip rate and 82% completion, with 2,663 reach so far.")]},
        "page": [],
        "main_experiment": {"idea": "Headphones", "format": "relatable", "est_effort_hours": 4,
                            "hypothesis": "h", "variable": "v", "keep_same": ["length"],
                            "evidence": [], "alternatives": "a", "success_metric": "s",
                            "review": "d7 early read, d30 verdict", "what_we_learn": "w"},
        "backups": [
            {"idea": "b1", "format": "sketch", "est_effort_hours": 4, "low_effort": False, "why": "w"},
            {"idea": "b2", "format": "relatable", "est_effort_hours": 2, "low_effort": True, "why": "w"},
        ],
        "edu_test": "Not started.", "questions_for_you": [],
    }
    b.update(overrides)
    return b


def errors_for(b):
    return brief.validate(b, FACTS, ALLOWED)


def test_correct_brief_passes():
    assert errors_for(make_brief()) == []


@pytest.mark.parametrize("text, expected", [
    ("2,663 reach", [2663.0]),
    ("about 37k people", [37000.0]),
    ("28.1% skip", [28.1]),
    ("posted Nov 12, 2026-11-12", []),          # dates aren't data values
    ("3.8 saves per 1k reach", [3.8]),          # "per 1k" isn't a value
    ("its d7 snapshot", []),                    # "d7" isn't a value
])
def test_numbers_in(text, expected):
    assert [v for _, v, _ in brief.numbers_in(text)] == expected


def test_observed_claim_without_citation_is_rejected():
    b = make_brief(page=[claim("Skip rate was low.", cites=())])
    assert any("cites no post" in e for e in errors_for(b))


def test_unknown_post_id_is_rejected():
    b = make_brief(page=[claim("Fine.", cites=("not-a-post",))])
    assert any("unknown post id" in e for e in errors_for(b))


def test_invented_number_is_rejected():
    b = make_brief(page=[claim("Reach was 9,999.")])
    assert any("'9,999'" in e for e in errors_for(b))


def test_number_from_uncited_post_is_rejected():
    # 37036 is real, but it belongs to Practice room, which this claim doesn't cite.
    b = make_brief(page=[claim("Reach was 37,036.")])
    assert any("37,036" in e for e in errors_for(b))


def test_rounded_and_k_numbers_match_the_data():
    b = make_brief(page=[claim("Practice room reached 37k people.", cites=("2026-11-02-practice-room",))])
    assert errors_for(b) == []


def test_baseline_from_another_format_is_allowed():
    b = make_brief(page=[claim("0.5 follows per 1k reach vs 2.5 for a typical performance.",
                               cites=("2026-11-02-practice-room",))])
    assert errors_for(b) == []


def test_small_whole_numbers_are_free():
    b = make_brief(page=[claim("2 of 5 relatable posts.", label="interpretation", cites=())])
    assert errors_for(b) == []


@pytest.mark.parametrize("word", ["caused", "led to", "drove", "because of", "due to"])
def test_causal_wording_is_rejected(word):
    b = make_brief(page=[claim(f"The hook {word} the low skip rate.", label="interpretation")])
    assert any("causal wording" in e for e in errors_for(b))


def test_post_id_in_text_is_rejected():
    b = make_brief(page=[claim(f"{WOOD} did well.")])
    assert any("use the post title" in e for e in errors_for(b))


def test_label_prefix_anywhere_is_rejected():
    b = make_brief()
    b["main_experiment"]["hypothesis"] = "Speculation: maybe."
    assert any("main_experiment.hypothesis" in e for e in errors_for(b))


def test_format_must_fit_the_slot():
    b = make_brief()
    b["main_experiment"]["format"] = "performance"
    assert any("not allowed for this week" in e for e in errors_for(b))


def test_needs_two_backups_one_low_effort():
    b = make_brief()
    b["backups"] = b["backups"][:1]
    errs = errors_for(b)
    assert any("exactly 2 backups" in e for e in errs)
    assert any("low_effort" in e for e in errs)


def test_main_idea_must_fit_effort_budget():
    b = make_brief()
    b["main_experiment"]["est_effort_hours"] = 9
    assert any("4–8 h budget" in e for e in errors_for(b))


def test_validator_does_not_modify_the_brief():
    b = make_brief()
    before = copy.deepcopy(b)
    errors_for(b)
    assert b == before
