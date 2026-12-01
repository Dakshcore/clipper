"""The daily picture check: clips are made first and looked at later."""
import json
import time

import pytest

from clipper import judge, pipeline, vision
from clipper.moments import Window
from clipper.output import build_sidecar, write_sidecar
from clipper.scoring import Signals, score_window

CFG = {"vision": True, "vision_when": "judge", "judge_at": "20:15", "publish_at": "21:00",
       "judge_keep": 2, "judge_max_looks": 10, "judge_pass_score": 0.5,
       "min_score": 0.45, "vision_min": 3, "vision_model": "eyes-model"}


def at(hour, minute):
    return time.mktime((2026, 12, 1, hour, minute, 0, 0, 0, -1))


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(judge, "LOOKS", tmp_path / "looks")
    monkeypatch.setattr(vision, "enabled", lambda cfg: True)
    return out


def clip(out, name, score, action=False, s0=0.3, s1=0.9):
    cid = f"twitch_{name}_000001_abcdef"
    write_sidecar(out, build_sidecar(
        clip_id=cid, source_url="https://twitch.tv/x", platform="twitch", start=1, end=21,
        duration=20, score=score, transcript="words", title="t"))
    judge.remember(cid, b"jpeg", s0, s1, action)
    return cid


def score_of(out, cid):
    return json.loads((out / f"{cid}.json").read_text(encoding="utf-8"))["score"]


def seen(visual, **flags):
    return {"visual": visual, "screen": "x", "dead": False, "event": False, **flags}


def test_looks_are_live_only_between_judge_and_publish_time():
    assert judge.deferred(CFG, at(12, 0))
    assert judge.deferred(CFG, at(20, 14))
    assert not judge.deferred(CFG, at(20, 15))
    assert not judge.deferred(CFG, at(20, 59))
    assert judge.deferred(CFG, at(21, 0))
    assert not judge.deferred({**CFG, "vision_when": "live"}, at(12, 0))
    assert not judge.deferred({**CFG, "judge_at": "soon"}, at(12, 0))


def test_new_score_runs_between_the_two_ends():
    note = {"s0": 0.3, "s1": 0.9, "action": False}
    assert judge.new_score(note, seen(5.0), 3) == pytest.approx(0.6)
    assert judge.new_score(note, seen(2.0), 3) == 0.0          # below vision_min
    act = {**note, "action": True}
    assert judge.new_score(act, seen(8.0), 3) == 0.0           # motion, no event seen
    assert judge.new_score(act, seen(8.0, event=True), 3) == pytest.approx(0.78)


def test_the_two_ends_match_the_scorer(monkeypatch):
    from clipper import llm
    monkeypatch.setattr(llm, "rate", lambda text, model: None)
    w = Window(0, 20, "wait what is that", [])
    weights = {"text": 0.55, "loudness": 0.25, "chat": 0.20, "visual": 0.40}
    ends = [score_window(w, Signals(loudness=0.7, visual=v, weights=weights)) for v in (0, 1)]
    real = score_window(w, Signals(loudness=0.7, visual=0.65, weights=weights))
    note = {"s0": ends[0], "s1": ends[1], "action": False}
    assert judge.new_score(note, seen(6.5), 3) == pytest.approx(real)


def test_judge_rewrites_scores_best_first_and_holds_back_the_unseen(dirs, monkeypatch):
    a, b, c, d = (clip(dirs, n, s) for n, s in
                  (("a", 0.9), ("b", 0.8), ("c", 0.7), ("d", 0.6)))
    answers = iter([seen(8.0), seen(0.0, dead=True), seen(5.0)])
    looks = []

    def look(sheet, cfg):
        looks.append(sheet)
        return next(answers)
    monkeypatch.setattr(vision, "look_sheet", look)
    res = judge.judge(CFG, dirs)
    assert res == {"looked": 3, "passed": 2, "dropped": 1, "held": 1, "left": 0}
    assert score_of(dirs, a) == pytest.approx(0.78)
    assert score_of(dirs, b) == 0.0          # nothing to watch
    assert score_of(dirs, c) == pytest.approx(0.6)
    assert score_of(dirs, d) == 0.0          # two passed: the unseen one is held back
    assert judge.waiting(dirs) == []         # a second run has nothing to do
    assert judge.judge(CFG, dirs)["looked"] == 0


def test_unseen_clips_keep_their_score_when_too_few_passed(dirs, monkeypatch):
    a = clip(dirs, "a", 0.9)
    b = clip(dirs, "b", 0.8)
    act = clip(dirs, "act", 0.7, action=True)
    monkeypatch.setattr(vision, "look_sheet", lambda sheet, cfg: seen(8.0))
    res = judge.judge({**CFG, "judge_max_looks": 1}, dirs)
    assert res == {"looked": 1, "passed": 1, "dropped": 0, "held": 1, "left": 1}
    assert score_of(dirs, b) == 0.8          # still waiting for a look
    assert score_of(dirs, act) == 0.0        # an action clip never goes out unseen
    assert [n["clip_id"] for n, _ in judge.waiting(dirs)] == [b]


def test_a_failed_look_changes_nothing(dirs, monkeypatch):
    a = clip(dirs, "a", 0.9)
    monkeypatch.setattr(vision, "look_sheet", lambda sheet, cfg: None)
    res = judge.judge(CFG, dirs)
    assert res["looked"] == 0 and res["left"] == 1
    assert score_of(dirs, a) == 0.9


def test_notes_of_deleted_clips_are_removed(dirs):
    a = clip(dirs, "a", 0.9)
    (dirs / f"{a}.json").unlink()
    assert judge.waiting(dirs) == []
    assert not (judge.LOOKS / f"{a}.json").exists()


def test_no_model_look_while_clipping_when_deferred(monkeypatch):
    monkeypatch.setattr(vision, "enabled", lambda cfg: True)
    monkeypatch.setattr(vision, "look", lambda *a, **k: pytest.fail("looked live"))
    w, act = Window(0, 20, "words", []), Window(30, 50, "", [], action=True)
    scored = [(0.8, w, Signals()), (0.6, act, Signals())]
    out, looked = pipeline._apply_eyes("x.ts", scored, score_window, CFG, 1, None, later=True)
    assert looked == 0 and [s for s, _ in out] == [0.8, 0.6]


def test_encoder_setting(monkeypatch):
    from clipper import edit
    assert edit.encoder({"video_encoder": "libx264"}) == "libx264"
    assert edit.encoder({"video_encoder": "h264_nvenc"}) == "h264_nvenc"

    def broken(cmd, **kw):
        raise RuntimeError("no such encoder")
    monkeypatch.setattr(edit, "run", broken)
    monkeypatch.setattr(edit, "_encoder", {})
    assert edit.encoder({"video_encoder": "auto"}) == "libx264"
