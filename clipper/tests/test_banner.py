"""Game banners: read from the end frame by the daily judge."""
import json

import pytest

from clipper import judge, llm, vision
from clipper.output import build_sidecar, write_sidecar

CFG = {"vision": True, "vision_when": "judge", "judge_at": "20:15", "publish_at": "21:00",
       "judge_keep": 2, "judge_max_looks": 10, "judge_pass_score": 0.5, "min_score": 0.45,
       "vision_min": 3, "vision_model": "eyes-model", "game_banners": True}
GAME = {"visual": 5.0, "screen": "x", "dead": False, "game": True, "event": False,
        "reaction": False, "clear": True, "opens": False, "payoff": False}


@pytest.fixture
def out(tmp_path, monkeypatch):
    d = tmp_path / "out"
    d.mkdir()
    monkeypatch.setattr(judge, "LOOKS", tmp_path / "looks")
    monkeypatch.setattr(vision, "enabled", lambda cfg: True)
    monkeypatch.setattr(vision, "look_sheet", lambda sheet, cfg: dict(GAME))
    return d


def clip(out, name, action=False, frame=b"frame"):
    cid = f"twitch_{name}_000001_abcdef"
    write_sidecar(out, build_sidecar(
        clip_id=cid, source_url="https://twitch.tv/x", platform="twitch", start=1, end=21,
        duration=20, score=0.6, transcript="words", title="t"))
    judge.remember(cid, b"jpeg", 0.3, 0.9, action, frame)
    return cid


def score_of(out, cid):
    return json.loads((out / f"{cid}.json").read_text(encoding="utf-8"))["score"]


def test_a_banner_counts_as_an_event(out, monkeypatch):
    cid = clip(out, "a")
    monkeypatch.setattr(vision, "banner", lambda frame, cfg: "WASTED")
    judge.judge(CFG, out)
    # game 1.5 + clear 0.5 + event 2.5 on base 3.0 = 7.5 -> 0.3 + 0.6 * 0.75
    assert score_of(out, cid) == pytest.approx(0.75)
    assert not list(judge.LOOKS.glob("*"))            # end frame removed too


def test_a_banner_saves_an_action_clip_with_no_event_seen(out, monkeypatch):
    cid = clip(out, "a", action=True)
    monkeypatch.setattr(vision, "banner", lambda frame, cfg: "")
    judge.judge(CFG, out)
    assert score_of(out, cid) == 0.0
    cid = clip(out, "b", action=True)
    monkeypatch.setattr(vision, "banner", lambda frame, cfg: "MISSION PASSED")
    judge.judge(CFG, out)
    assert score_of(out, cid) == pytest.approx(0.75)


def test_the_question_is_not_asked_when_it_cannot_help(out, monkeypatch):
    asked = []
    monkeypatch.setattr(vision, "banner", lambda frame, cfg: asked.append(1) or "WASTED")
    clip(out, "off")
    judge.judge({**CFG, "game_banners": False}, out)
    clip(out, "noframe", frame=None)
    judge.judge(CFG, out)
    monkeypatch.setattr(vision, "look_sheet", lambda sheet, cfg: {**GAME, "event": True})
    clip(out, "event")
    judge.judge(CFG, out)
    monkeypatch.setattr(vision, "look_sheet", lambda sheet, cfg: {**GAME, "game": False})
    clip(out, "talk")
    judge.judge(CFG, out)
    assert asked == []


def test_no_banner_question_after_half_the_judge_time():
    late = judge._banner("x", dict(GAME), CFG, 23 * 60)
    assert late == GAME


def test_banner_reads_the_reply(monkeypatch):
    monkeypatch.setattr(llm, "backend", lambda: "local")
    reply = {"raw": '{"text": " MISSION  PASSED ", "banner": true}'}
    monkeypatch.setattr(vision, "_local_chat", lambda *a, **k: reply["raw"])
    assert vision.banner(b"x", CFG) == "MISSION PASSED"
    reply["raw"] = '{"text": "Moses: hello", "banner": false}'
    assert vision.banner(b"x", CFG) == ""
    reply["raw"] = None
    assert vision.banner(b"x", CFG) is None
    reply["raw"] = '{"text": "x", "banner": "yes"}'
    assert vision.banner(b"x", CFG) is None
