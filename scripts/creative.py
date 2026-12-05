#!/usr/bin/env python3
"""Creative loop: director -> writer -> editor, before any idea reaches the creator.

The weekly brief (scripts/brief.py) decides WHAT to test from the data. This loop decides
whether each pitch is worth making, the way a small creative team would:

  director  three genuinely different takes on one audience observation; picks one and names
            the moment a viewer would send to a friend.
  writer    makes the chosen take playable: hook (+2 alternatives), opening, beats, turn, ending.
  editor    a fresh read of the treatment only. Scores clarity, voice, payoff and feasibility
            1-10, each with a verbatim quote from the treatment, a reason, what would raise
            it, and who should fix it (writer or director).

A pitch passes when every dimension scores >= PASS_SCORE. Otherwise the editor's notes go to
the writer (execution) or the director (premise) and the editor scores the revision afresh.
After MAX_REVISIONS failed revisions the pitch is shelved: an empty slot beats a weak idea.

The scores are editorial judgments to calibrate, not truth. They are logged with each idea
(data/ideas.jsonl) so they can be compared later with what the creator made, rejected and why,
and with how the audience responded.
"""
import json
import re
import sys

DIMENSIONS = ["clarity", "voice", "payoff", "feasibility"]
PASS_SCORE = 9
MAX_REVISIONS = 2
REASONING_EFFORT = "medium"
MAX_LENGTH_S = 50                 # profile: all videos under 50s
RELATABLE_MAX_S = 20              # profile: relatable videos 10-20s


# ---------------------------------------------------------------------------------------
# Roles: instructions + output schemas
# ---------------------------------------------------------------------------------------

_CONTEXT = """\
The creator is a saxophonist who posts short videos: performances, character sketches (their
alter-ego characters in profile.characters), relatable funny clips, occasional educational
posts. Their own preferences in profile.preferences are rules, not suggestions. taste holds
what they actually made, rejected (with their reasons) and parked, plus their own posts with
self-ratings: treat their stated reasons as the strongest evidence of taste you have. Silence
about an idea or post is not a judgement either way."""

DIRECTOR = _CONTEXT + """

You are the creative director. You decide what is worth making.

You get a seed from the analyst: the slot, allowed formats, effort budget and (for the main
experiment) the one variable the week is testing. Your job:
1. Name one specific audience observation the video is built on: something the intended
   viewer already knows or feels (e.g. "every sax player has been asked to 'just play
   something' at a party"), not a content category.
2. Develop exactly three GENUINELY different takes on it. Different means a different moment
   that pays off, not a different caption, costume or character on the same joke.
3. For each take, describe the exact moment someone would send to a friend, and why it feels
   like something THIS creator would make (cite their preferences, characters or past work).
4. Choose the strongest and say why the other two lost.
If the seed carries a variable to test, every take must still test it; say how.

If you get editor notes, the previous premise didn't hold up: don't polish it. Rethink the
observation or choose a different take, and say what changed."""

WRITER = _CONTEXT + """

You are the writer. You make the director's chosen take playable: a short sequence the creator
can picture shooting this weekend.
- hook: exactly what stops the scroll in the first 1-2 seconds, written so it can be shot as-is:
  the spoken line or on-screen text word for word, the image, or the sound. Their past hooks are
  in taste.own_posts[].hook with their self-ratings: learn their style from them, don't copy.
- hook_alternatives: exactly 2 more hooks for the SAME video that work differently (e.g. a
  line vs. a visual vs. a sound), so the creator can pick or test one.
- opening: the first frame and the first sound around the hook, and why that's enough context
  for the viewer to follow the setup.
- beats: what we SEE and HEAR, second by second, through the turn to the ending. For a
  performance the musical decisions ARE the script: which tune, where the phrasing, silence,
  recognition or delay happens. For a sketch: dialogue, behaviour, timing, cuts.
- turn: the moment the video pays off. ending: how it lands and when it cuts.
- on_screen_text / post_caption: only what helps; never explain the joke before it lands.
- shoot_notes: setup, takes, what to watch for, how the essential moment gets captured with
  their time and gear (a phone and their sax, unless the profile says otherwise).
Stay within the length and effort limits you're given. Write in the creator's voice.

If you get editor notes, fix exactly what they name without breaking what already worked."""

EDITOR = _CONTEXT + """

You are the editor. You decide whether this treatment is ready to go in front of the creator
and their audience. You see only the treatment: judge what's on the page, not what was meant.

Score each dimension as a whole number 1-10:
- clarity: the hook and opening image/sound make the intended viewer stop and give them
  enough context to follow the setup; you can say what they understand before the payoff.
- voice: a specific choice in the playing, humour or character reflects the creator's taste;
  connect it to a stated preference, a reason they gave, or their past work.
- payoff: there is a beat that rewards watching, and you can say why it matters to a
  particular viewer and why they'd replay or share it.
- feasibility: the essential moment can be captured with their time, gear and setup, and any
  timing, performance or edit the payoff depends on has been worked out.

Scale: 10 = you can find no material improvement on this dimension within the aims of the
piece. 9 = you can point to the line that earns it. 7-8 = solid with a specific weakness worth
fixing. 5-6 = generic; any sax creator could make it, or it's vague. 1-4 = broken. First drafts
usually land at 6-8; don't inflate. A score is only as good as its evidence.

For every dimension give:
- evidence: a short quote copied EXACTLY (verbatim) from the treatment that the score rests on.
- reason: why that evidence earns this score.
- to_raise: the concrete change that would raise it (for a 10, what you'd protect).
- fix_by: "writer" if the execution can fix it (opening, beats, timing, caption, shoot plan),
  "director" if the premise itself is the problem (generic observation, wrong voice, no real
  moment)."""

_TAKE = {"type": "object", "additionalProperties": False,
         "required": ["title", "premise", "share_moment", "why_you", "how_it_tests", "format",
                      "characters"],
         "properties": {"title": {"type": "string"}, "premise": {"type": "string"},
                        "share_moment": {"type": "string"}, "why_you": {"type": "string"},
                        "how_it_tests": {"type": "string"}, "format": {"type": "string"},
                        "characters": {"type": "array", "items": {"type": "string"}}}}

SCHEMAS = {
    "director": {"type": "object", "additionalProperties": False,
                 "required": ["observation", "takes", "chosen", "why_chosen"],
                 "properties": {"observation": {"type": "string"},
                                "takes": {"type": "array", "items": _TAKE},
                                "chosen": {"type": "integer"},
                                "why_chosen": {"type": "string"}}},
    "writer": {"type": "object", "additionalProperties": False,
               "required": ["logline", "format", "length_s", "est_effort_hours", "hook",
                            "hook_alternatives", "opening",
                            "beats", "turn", "ending", "on_screen_text", "post_caption",
                            "shoot_notes"],
               "properties": {
                   "logline": {"type": "string"}, "format": {"type": "string"},
                   "length_s": {"type": "integer"}, "est_effort_hours": {"type": "number"},
                   "hook": {"type": "string"},
                   "hook_alternatives": {"type": "array", "items": {"type": "string"}},
                   "opening": {"type": "string"},
                   "beats": {"type": "array", "items": {
                       "type": "object", "additionalProperties": False,
                       "required": ["at_s", "see", "hear"],
                       "properties": {"at_s": {"type": "integer"}, "see": {"type": "string"},
                                      "hear": {"type": "string"}}}},
                   "turn": {"type": "string"}, "ending": {"type": "string"},
                   "on_screen_text": {"type": "string"}, "post_caption": {"type": "string"},
                   "shoot_notes": {"type": "string"}}},
    "editor": {"type": "object", "additionalProperties": False,
               "required": ["scores", "summary"],
               "properties": {
                   "scores": {"type": "array", "items": {
                       "type": "object", "additionalProperties": False,
                       "required": ["dimension", "score", "evidence", "reason", "to_raise",
                                    "fix_by"],
                       "properties": {"dimension": {"type": "string", "enum": DIMENSIONS},
                                      "score": {"type": "integer"},
                                      "evidence": {"type": "string"},
                                      "reason": {"type": "string"},
                                      "to_raise": {"type": "string"},
                                      "fix_by": {"type": "string",
                                                 "enum": ["writer", "director"]}}}},
                   "summary": {"type": "string"}}},
}
INSTRUCTIONS = {"director": DIRECTOR, "writer": WRITER, "editor": EDITOR}


# ---------------------------------------------------------------------------------------
# Checks (code decides whether a role's output is usable)
# ---------------------------------------------------------------------------------------

def check_director(out, seed):
    errors = []
    if len(out["takes"]) != 3:
        errors.append(f"need exactly 3 takes, got {len(out['takes'])}")
    if not 0 <= out["chosen"] < len(out["takes"]):
        errors.append(f"chosen must be an index into takes (0-{len(out['takes']) - 1})")
    titles = [t["title"].strip().lower() for t in out["takes"]]
    if len(set(titles)) != len(titles):
        errors.append("takes must be different ideas; two have the same title")
    for i, t in enumerate(out["takes"]):
        if t["format"] not in seed["allowed_formats"]:
            errors.append(f"takes[{i}].format {t['format']!r} not allowed; use {seed['allowed_formats']}")
    return errors


def check_writer(out, seed):
    errors = []
    if out["format"] not in seed["allowed_formats"]:
        errors.append(f"format {out['format']!r} not allowed; use {seed['allowed_formats']}")
    limit = RELATABLE_MAX_S if out["format"] == "relatable" else MAX_LENGTH_S - 1
    if not 0 < out["length_s"] <= limit:
        errors.append(f"length_s {out['length_s']} must be 1-{limit} for {out['format']}")
    if not 0 < out["est_effort_hours"] <= seed["max_effort_hours"]:
        errors.append(f"est_effort_hours {out['est_effort_hours']:g} must be within "
                      f"{seed['max_effort_hours']:g} h for this pitch")
    if len(out["hook_alternatives"]) != 2:
        errors.append(f"need exactly 2 hook_alternatives, got {len(out['hook_alternatives'])}")
    times = [b["at_s"] for b in out["beats"]]
    if len(times) < 3:
        errors.append("need at least 3 beats (setup, turn, ending)")
    if times != sorted(times) or any(t < 0 or t > out["length_s"] for t in times):
        errors.append(f"beat times must rise within 0-{out['length_s']}s, got {times}")
    return errors


def _norm(s):
    s = s.lower().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip(" .\"'")


def treatment_text(t):
    """Everything on the page the editor may quote from."""
    parts = [t["logline"], t["hook"], t["opening"], t["turn"], t["ending"], t["on_screen_text"],
             t["post_caption"], t["shoot_notes"]]
    parts += [x for b in t["beats"] for x in (b["see"], b["hear"])]
    # Length and effort are fair evidence for feasibility; editors quote them as "30s" or "5 h".
    parts += [f"{t['length_s']:g}s" if t.get("length_s") else "",
              f"{t['est_effort_hours']:g} h" if t.get("est_effort_hours") else ""]
    return _norm(" \n ".join(parts))


def check_editor(out, treatment):
    errors = []
    dims = [s["dimension"] for s in out["scores"]]
    if sorted(dims) != sorted(DIMENSIONS):
        errors.append(f"score each of {DIMENSIONS} exactly once; got {dims}")
    page = treatment_text(treatment)
    for s in out["scores"]:
        if not 1 <= s["score"] <= 10:
            errors.append(f"{s['dimension']}: score {s['score']} must be 1-10")
        # The evidence rule is what keeps a 9 honest: it must point at something on the page.
        ev = _norm(s["evidence"])
        if not ev or ev not in page:
            errors.append(f"{s['dimension']}: evidence {s['evidence']!r} isn't a verbatim quote "
                          "from the treatment; copy the exact words your score rests on")
    return errors


CHECKS = {"director": check_director, "writer": check_writer, "editor": check_editor}


# ---------------------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------------------

def passes(review):
    return all(s["score"] >= PASS_SCORE for s in review["scores"])


def weakest(review):
    return min(s["score"] for s in review["scores"])


def develop(seed, context, ask, log=lambda msg: None):
    """Run one pitch through director -> writer -> editor until it passes or is shelved.

    seed: {"kind", "slot", "allowed_formats", "max_effort_hours", "analyst_pitch", "variable"?}
    context: {"profile", "taste"} shared by every role.
    ask(role, payload, check_arg) -> the role's validated JSON (see make_asker).
    Returns {"status": "passed" | "shelved", "treatment", "review", "direction", "rounds"}.
    """
    base = {"seed": seed, **context}
    direction = ask("director", base, seed)
    take = direction["takes"][direction["chosen"]]
    treatment = ask("writer", {**base, "observation": direction["observation"], "take": take}, seed)
    rounds = []
    for revision in range(MAX_REVISIONS + 1):
        # The editor never sees earlier scores or the director's reasoning: each read is fresh,
        # so fixing one dimension can't hide a new problem in another.
        review = ask("editor", {**context, "treatment": treatment}, treatment)
        scores = {s["dimension"]: s["score"] for s in review["scores"]}
        rounds.append({"take": take["title"], "logline": treatment["logline"], "scores": scores,
                       "notes": [f"{s['dimension']} {s['score']}: {s['to_raise']}"
                                 for s in review["scores"] if s["score"] < PASS_SCORE]})
        log(f"  {seed['kind']} round {revision + 1}: "
            + " · ".join(f"{d} {scores.get(d)}" for d in DIMENSIONS))
        if passes(review):
            return {"status": "passed", "treatment": treatment, "review": review,
                    "direction": direction, "take": take, "rounds": rounds}
        if revision == MAX_REVISIONS:
            break
        weak = [s for s in review["scores"] if s["score"] < PASS_SCORE]
        notes = [{k: s[k] for k in ("dimension", "score", "reason", "to_raise")} for s in weak]
        if any(s["fix_by"] == "director" for s in weak):
            direction = ask("director", {**base, "previous": direction,
                                         "previous_treatment": treatment,
                                         "editor_notes": notes}, seed)
            take = direction["takes"][direction["chosen"]]
            treatment = ask("writer", {**base, "observation": direction["observation"],
                                       "take": take}, seed)
        else:
            treatment = ask("writer", {**base, "observation": direction["observation"],
                                       "take": take, "previous_treatment": treatment,
                                       "editor_notes": notes}, seed)
    return {"status": "shelved", "treatment": treatment, "review": review,
            "direction": direction, "take": take, "rounds": rounds}


# ---------------------------------------------------------------------------------------
# Model calls
# ---------------------------------------------------------------------------------------

def make_asker(client, model, usage, max_retries=2):
    """ask(role, payload, check_arg): one model call per role, with the same
    validate-and-send-back loop the brief uses. usage is a [in, out] token counter."""
    def ask(role, payload, check_arg):
        messages = [{"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)}]
        for attempt in range(max_retries + 1):
            resp = client.responses.create(
                model=model, instructions=INSTRUCTIONS[role], input=messages,
                reasoning={"effort": REASONING_EFFORT},
                text={"format": {"type": "json_schema", "name": role,
                                 "schema": SCHEMAS[role], "strict": True}})
            usage[0] += resp.usage.input_tokens
            usage[1] += resp.usage.output_tokens
            out = json.loads(resp.output_text)
            errors = CHECKS[role](out, check_arg)
            if not errors:
                return out
            print(f"  {role} attempt {attempt + 1}: " + "; ".join(errors), file=sys.stderr)
            messages += [{"role": "assistant", "content": resp.output_text},
                         {"role": "user", "content": "Rejected. Fix exactly these problems and "
                          "return the whole answer again:\n- " + "\n- ".join(errors)}]
        raise RuntimeError(f"{role} output still invalid after {max_retries + 1} attempts")
    return ask


def seeds_from_brief(brief, slot, allowed_formats):
    """The analyst's three pitches become the loop's starting points. The main experiment
    keeps its variable, so the experiment table in the brief stays true."""
    me = brief["main_experiment"]
    out = [{"kind": "main", "slot": slot, "allowed_formats": allowed_formats,
            "max_effort_hours": 8, "analyst_pitch": me["idea"], "variable": me["variable"],
            "hypothesis": me["hypothesis"]}]
    for i, b in enumerate(brief["backups"], 1):
        out.append({"kind": f"backup{i}", "slot": slot, "allowed_formats": allowed_formats,
                    # A low-effort backup has to stay low effort through every revision.
                    "max_effort_hours": 3 if b["low_effort"] else 8,
                    "analyst_pitch": b["idea"], "variable": None, "hypothesis": b["why"]})
    return out


def taste_context(facts, ideas):
    """What the creator has shown about their taste: their reactions to past pitches (reasons
    first) and their own posts with self-ratings. Metrics are left out on purpose: the
    director and editor judge whether it's a good video for this creator, not whether it
    resembles past winners."""
    # Only the creator's own replies count: "shelved" was the editor's call, not theirs.
    reacted = [{k: i.get(k) for k in ("pitch", "format", "status", "reason")}
               for i in ideas if i.get("status") not in (None, "proposed", "shelved")]
    posts = [{k: p.get(k) for k in ("title", "format", "hook", "characters", "self_rating_of_10")}
             for p in facts["posts"] if p.get("format") != "unclassified"]
    return {"reactions_to_past_pitches": reacted, "own_posts": posts}
