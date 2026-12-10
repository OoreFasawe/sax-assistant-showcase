"""The creative loop's routing and gates (director -> writer -> editor), with a scripted fake
model: no API calls. What matters here is the control flow the creator agreed to: every
dimension >= 9 to pass, writer fixes execution, director fixes premise, shelve after 2
failed revisions, and an editor score only counts if it quotes the treatment."""
import copy

import pytest

import brief
import creative

SEED = {"kind": "main", "slot": "performance", "allowed_formats": ["performance"],
        "max_effort_hours": 8, "analyst_pitch": "Reginald plays background music",
        "variable": "delayed final note", "hypothesis": "h"}
CONTEXT = {"profile": {}, "taste": {}}


def take(title):
    return {"title": title, "premise": "p", "share_moment": "the missing note lands",
            "why_you": "w", "how_it_tests": "t", "format": "performance", "characters": ["Reginald"]}


def direction(titles=("Birthday cadenza", "Elevator", "Wedding")):
    return {"observation": "Everyone sings the last note of Happy Birthday in their head",
            "takes": [take(t) for t in titles], "chosen": 0, "why_chosen": "w"}


def treatment(logline="Reginald withholds the last note"):
    return {"logline": logline, "format": "performance", "length_s": 30, "est_effort_hours": 5,
            "hook": "Caption: They hired me to play background music",
            "hook_alternatives": ["Bow tie straightened in silence", "A party horn, then the sax"],
            "opening": "Reginald in a bow tie, first note of Happy Birthday",
            "beats": [{"at_s": 0, "see": "bow tie", "hear": "Happy Birthday, restrained"},
                      {"at_s": 18, "see": "eyes close", "hear": "a wildly overqualified cadenza"},
                      {"at_s": 27, "see": "checks his watch", "hear": "the missing note"}],
            "turn": "one beat of silence where the last note should be",
            "ending": "he turns the page", "on_screen_text": "", "post_caption": "c",
            "shoot_notes": "one take, phone on a stand"}


def review(clarity=9, voice=9, payoff=9, feasibility=9, fix_by="writer"):
    ev = {"clarity": "first note of Happy Birthday", "voice": "bow tie",
          "payoff": "one beat of silence", "feasibility": "phone on a stand"}
    return {"scores": [{"dimension": d, "score": s, "evidence": ev[d], "reason": "r",
                        "to_raise": f"raise {d}", "fix_by": fix_by}
                       for d, s in [("clarity", clarity), ("voice", voice),
                                    ("payoff", payoff), ("feasibility", feasibility)]],
            "summary": "s"}


class Script:
    """Fake ask(): returns queued outputs per role and records every call."""
    def __init__(self, **queues):
        self.queues = {k: list(v) for k, v in queues.items()}
        self.calls = []

    def __call__(self, role, payload, check_arg):
        self.calls.append((role, payload))
        out = self.queues[role].pop(0)
        assert not creative.CHECKS[role](out, check_arg), "fixture output must be valid"
        return out


def roles(script):
    return [r for r, _ in script.calls]


def test_passes_first_time():
    s = Script(director=[direction()], writer=[treatment()], editor=[review()])
    out = creative.develop(SEED, CONTEXT, s)
    assert out["status"] == "passed" and len(out["rounds"]) == 1
    assert roles(s) == ["director", "writer", "editor"]


def test_eight_is_not_enough_and_writer_fixes_execution():
    s = Script(director=[direction()], writer=[treatment(), treatment("v2")],
               editor=[review(payoff=8), review(payoff=10)])
    out = creative.develop(SEED, CONTEXT, s)
    assert out["status"] == "passed" and out["treatment"]["logline"] == "v2"
    assert roles(s) == ["director", "writer", "editor", "writer", "editor"]
    rewrite = s.calls[3][1]
    assert rewrite["editor_notes"][0]["dimension"] == "payoff"
    assert rewrite["previous_treatment"]["logline"] == "Reginald withholds the last note"


def test_premise_problem_goes_back_to_director():
    s = Script(director=[direction(), direction(("Funeral", "Lift", "Bus"))],
               writer=[treatment(), treatment("new premise")],
               editor=[review(voice=6, fix_by="director"), review()])
    out = creative.develop(SEED, CONTEXT, s)
    assert out["status"] == "passed" and out["take"]["title"] == "Funeral"
    assert roles(s) == ["director", "writer", "editor", "director", "writer", "editor"]
    assert s.calls[3][1]["editor_notes"][0]["dimension"] == "voice"


def test_shelved_after_two_failed_revisions():
    s = Script(director=[direction()], writer=[treatment()] * 3, editor=[review(payoff=7)] * 3)
    out = creative.develop(SEED, CONTEXT, s)
    assert out["status"] == "shelved" and len(out["rounds"]) == 3
    assert roles(s).count("editor") == creative.MAX_REVISIONS + 1


def test_editor_reads_fresh():
    """No earlier scores or director reasoning reach the editor."""
    s = Script(director=[direction()], writer=[treatment()] * 2, editor=[review(clarity=8), review()])
    creative.develop(SEED, CONTEXT, s)
    for role, payload in s.calls:
        if role == "editor":
            assert set(payload) == {"profile", "taste", "treatment"}


def test_editor_evidence_must_quote_the_treatment():
    bad = review()
    bad["scores"][2]["evidence"] = "the viewer laughs"
    errors = creative.check_editor(bad, treatment())
    assert len(errors) == 1 and "payoff" in errors[0]
    # Case, curly quotes and spacing don't matter; the words do.
    ok = review()
    ok["scores"][2]["evidence"] = "One  beat of SILENCE."
    assert not creative.check_editor(ok, treatment())


def test_editor_must_score_every_dimension_once():
    r = review()
    r["scores"] = r["scores"][:3]
    assert creative.check_editor(r, treatment())


def test_writer_limits():
    t = treatment()
    t["est_effort_hours"] = 4
    assert creative.check_writer(t, {**SEED, "max_effort_hours": 3})   # low-effort backup
    t = treatment()
    t["length_s"] = 50
    assert creative.check_writer(t, SEED)                              # under 50s
    t = treatment()
    t["beats"][1]["at_s"] = 40
    assert creative.check_writer(t, SEED)                              # beats out of order


def test_writer_gives_two_alternative_hooks():
    t = treatment()
    t["hook_alternatives"] = t["hook_alternatives"][:1]
    assert creative.check_writer(t, SEED)


def test_editor_can_quote_the_hook():
    r = review()
    r["scores"][0]["evidence"] = "They hired me to play background music"
    assert not creative.check_editor(r, treatment())


def test_director_needs_three_different_takes():
    assert creative.check_director(direction(("A", "a", "B")), SEED)
    d = direction()
    d["takes"] = d["takes"][:2]
    assert creative.check_director(d, SEED)


def test_taste_ignores_silence_and_shelving():
    ideas = [{"pitch": "a", "status": "proposed"}, {"pitch": "b", "status": "shelved"},
             {"pitch": "c", "status": "rejected", "reason": "too cheesy"}]
    taste = creative.taste_context({"posts": []}, ideas)
    assert [i["pitch"] for i in taste["reactions_to_past_pitches"]] == ["c"]


def test_brief_renders_and_logs_creative_results(tmp_path, monkeypatch):
    passed = {"status": "passed", "treatment": treatment(), "review": review(),
              "direction": direction(), "take": take("Birthday cadenza"),
              "rounds": [{}]}
    shelved = {**copy.deepcopy(passed), "status": "shelved", "review": review(payoff=7),
               "rounds": [{}, {}, {}]}
    b = {"main_experiment": {"idea": "raw main", "format": "performance"},
         "backups": [{"idea": "raw b1", "format": "performance", "low_effort": True,
                      "est_effort_hours": 2, "why": "w"},
                     {"idea": "raw b2", "format": "performance", "low_effort": False,
                      "est_effort_hours": 5, "why": "w"}],
         "creative": {"main": passed, "backup1": shelved,
                      "backup2": {"status": "unreviewed", "error": "timeout"}}}

    md = "\n".join(brief.render_pitch(passed, "raw main"))
    assert "Reginald withholds the last note" in md and "payoff | 9/10" in md
    shelved_md = "\n".join(brief.render_pitch(shelved, "raw b1"))
    assert "Below the bar" in shelved_md and "**Hook:**" in shelved_md and "payoff | 7/10" in shelved_md
    assert brief.summary_pitch(shelved, "raw b1").startswith("⚠️ BELOW THE BAR · Reginald")
    assert "raw b2" in brief.summary_pitch(b["creative"]["backup2"], "raw b2")
    assert "Turn:" in brief.summary_pitch(passed, "raw main", full=True)
    assert "Hook: Caption: They hired me" in brief.summary_pitch(passed, "raw b1")
    assert "**Hook:**" in md and "Other hooks" in md

    monkeypatch.setattr(brief, "IDEAS", tmp_path / "ideas.jsonl")
    brief.log_ideas(b, brief.date(2026, 12, 14), "performance", "briefs/x.md")
    import json
    rows = [json.loads(l) for l in (tmp_path / "ideas.jsonl").read_text().splitlines()]
    assert [r["status"] for r in rows] == ["proposed", "shelved", "proposed"]
    assert rows[0]["pitch"] == "Reginald withholds the last note"
    assert rows[0]["editor_scores"] == {"clarity": 9, "voice": 9, "payoff": 9, "feasibility": 9}
    assert rows[2]["pitch"] == "raw b2" and "editor_scores" not in rows[2]
