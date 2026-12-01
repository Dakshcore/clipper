"""The eyes: frames of a candidate moment judged by a vision model.
No live server is needed; the ffmpeg test is skipped when ffmpeg is missing."""
import json
import shutil
import subprocess

import pytest

import numpy as np

from clipper import llm, pipeline, signals, vision
from clipper.moments import Window
from clipper.scoring import Signals, score_window
from clipper.tests.test_picks import FakeReply

CFG = {"vision": True, "vision_model": "eyes-model", "vision_min": 3,
       "vision_max_looks": 3, "min_score": 0.45}
WEIGHTS = {"text": 0.55, "loudness": 0.25, "chat": 0.20, "visual": 0.40}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(llm, "_backend", "venice")
    monkeypatch.setattr(llm, "_disabled", False)
    monkeypatch.setenv("VENICE_API_KEY", "test-key")
    monkeypatch.setattr(llm, "rate", lambda text, model: None)


def reply(screen="x", **flags):
    """A model reply: every question answered false unless given."""
    return json.dumps({"screen": screen, "dead": False, "game": False,
                       "event": False, "reaction": False, "clear": False,
                       "opens": False, "payoff": False, **flags})


def venice(monkeypatch, content):
    calls = []

    def urlopen(req, timeout=None):
        calls.append(json.loads(req.data))
        return FakeReply(json.dumps(
            {"choices": [{"message": {"content": content}}]}).encode("utf-8"))

    monkeypatch.setattr(llm.urllib.request, "urlopen", urlopen)
    return calls


def scorer(w, sig):
    return score_window(w, sig)


def cand(score_loud, start):
    """One scored candidate: (score, window, signals)."""
    w = Window(start, start + 30.0, f"moment at {start}")
    sig = Signals(loudness=score_loud, chat_rate=None, weights=WEIGHTS)
    return (score_window(w, sig), w, sig)


# ---- scoring

def test_no_look_leaves_the_score_alone():
    w = Window(0.0, 30.0, "some words here.")
    a = score_window(w, Signals(loudness=0.5, weights=WEIGHTS))
    b = score_window(w, Signals(loudness=0.5, weights=WEIGHTS, visual=None))
    assert a == b


def test_a_good_picture_raises_and_a_dull_one_lowers():
    w = Window(0.0, 30.0, "some words here.")
    plain = score_window(w, Signals(loudness=0.5, weights=WEIGHTS))
    good = score_window(w, Signals(loudness=0.5, weights=WEIGHTS, visual=0.9))
    dull = score_window(w, Signals(loudness=0.5, weights=WEIGHTS, visual=0.1))
    assert dull < plain < good
    assert 0.0 <= dull and good <= 1.0


# ---- look()

def test_look_sends_the_picture_and_parses_the_reply(monkeypatch):
    monkeypatch.setattr(vision, "contact_sheet", lambda p, s, e: b"JPEGDATA")
    calls = venice(monkeypatch, "Sure. " + reply("a car  crash\n on a bridge",
                                                 game=True, event=True))
    seen = vision.look("x.mp4", 10.0, 40.0, CFG)
    assert seen == {"visual": 7.0, "screen": "a car crash on a bridge", "dead": False,
                    "game": True, "event": True, "reaction": False,
                    "clear": False, "opens": False, "payoff": False}
    assert calls[0]["model"] == "eyes-model"
    parts = calls[0]["messages"][1]["content"]
    assert parts[0] == {"type": "text", "text": "Rate this picture."}
    assert parts[1]["image_url"]["url"] == "data:image/jpeg;base64,SlBFR0RBVEE="


def test_the_rating_is_worked_out_from_the_answers():
    assert vision.rating({"dead": True, "game": True, "event": True}) == 0.0
    assert vision.rating({}) == vision.BASE
    assert vision.rating({"game": True, "event": True, "reaction": True}) == 8.5
    assert vision.rating({"game": True, "event": True, "topic": False}) == vision.OFF_TOPIC
    assert vision.OFF_TOPIC < CFG["vision_min"] <= vision.BASE


def test_the_topic_is_only_asked_when_set(monkeypatch):
    monkeypatch.setattr(vision, "contact_sheet", lambda p, s, e: b"J")
    calls = venice(monkeypatch, reply(game=True, topic=False))
    assert "topic" not in vision.look("x.mp4", 0, 30, CFG)
    assert "topic:" not in calls[0]["messages"][0]["content"]
    seen = vision.look("x.mp4", 0, 30, {**CFG, "vision_topic": "GTA 6"})
    assert seen["topic"] is False and seen["visual"] == vision.OFF_TOPIC
    assert "the picture shows GTA 6 itself" in calls[1]["messages"][0]["content"]


@pytest.mark.parametrize("bad", ["no json here", '{"screen": "x"}', "",
                                 '{"screen": "x", "dead": "no", "game": false, '
                                 '"event": false, "reaction": false}'])
def test_look_gives_none_on_a_bad_reply(monkeypatch, bad):
    monkeypatch.setattr(vision, "contact_sheet", lambda p, s, e: b"J")
    venice(monkeypatch, bad)
    assert vision.look("x.mp4", 0, 30, CFG) is None


def test_look_gives_none_without_frames(monkeypatch):
    monkeypatch.setattr(vision, "contact_sheet", lambda p, s, e: None)
    calls = venice(monkeypatch, reply(event=True))
    assert vision.look("x.mp4", 0, 30, CFG) is None
    assert calls == []


def test_enabled_needs_the_switch_and_venice(monkeypatch):
    assert vision.enabled(CFG)
    assert not vision.enabled({**CFG, "vision": False})
    monkeypatch.setattr(llm, "_backend", "local")
    assert not vision.enabled(CFG)


def test_an_empty_balance_stops_the_calls_for_this_run(monkeypatch):
    calls = []

    def urlopen(req, timeout=None):
        calls.append(1)
        raise llm.urllib.error.HTTPError(req.full_url, 402, "Payment Required", {}, None)

    monkeypatch.setattr(llm.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(vision, "contact_sheet", lambda p, s, e: b"J")
    assert vision.look("x.mp4", 0, 30, CFG) is None
    assert not llm.available() and not vision.enabled(CFG)
    assert calls == [1]


# ---- _apply_eyes()

def looks(monkeypatch, answers):
    """Fake vision.look that answers by window start."""
    asked = []

    def look(path, start, end, cfg):
        asked.append(start)
        return answers.get(start)

    monkeypatch.setattr(vision, "look", look)
    return asked


def test_eyes_off_changes_nothing(monkeypatch):
    asked = looks(monkeypatch, {})
    scored = [cand(0.9, 0.0), cand(0.8, 100.0)]
    out, n = pipeline._apply_eyes("x.mp4", scored, scorer, {**CFG, "vision": False}, 1)
    assert n == 0 and asked == []
    assert out == [(s, w) for s, w, _ in scored]


def test_nothing_to_watch_is_dropped(monkeypatch):
    looks(monkeypatch, {0.0: {"visual": 1.0, "screen": "loading screen"}})
    scored = [cand(0.9, 0.0)]
    assert scored[0][0] >= CFG["min_score"]
    out, n = pipeline._apply_eyes("x.mp4", scored, scorer, CFG, 1)
    assert n == 1 and out[0][0] == 0.0


def test_the_picture_reorders_the_candidates(monkeypatch):
    looks(monkeypatch, {0.0: {"visual": 3.0, "screen": "talking"},
                        100.0: {"visual": 9.0, "screen": "a crash"}})
    scored = [cand(0.9, 0.0), cand(0.8, 100.0)]
    assert scored[0][0] > scored[1][0]
    out, n = pipeline._apply_eyes("x.mp4", scored, scorer, CFG, 1)
    assert n == 2 and out[1][0] > out[0][0]


def test_a_failed_look_keeps_the_old_score(monkeypatch):
    looks(monkeypatch, {})
    scored = [cand(0.9, 0.0)]
    out, n = pipeline._apply_eyes("x.mp4", scored, scorer, CFG, 1)
    assert n == 0 and out[0][0] == scored[0][0]


def test_only_the_best_few_above_the_bar_are_looked_at(monkeypatch):
    asked = looks(monkeypatch, {})
    low = cand(0.0, 500.0)
    assert low[0] < CFG["min_score"]
    scored = [cand(0.9, 0.0), cand(0.85, 100.0), cand(0.8, 200.0),
              cand(0.75, 300.0), cand(0.7, 400.0), low]
    pipeline._apply_eyes("x.mp4", scored, scorer, CFG, 1)
    assert asked == [0.0, 100.0, 200.0]          # max_clips + vision_max_looks - 1
    asked.clear()
    pipeline._apply_eyes("x.mp4", [low], scorer, CFG, 1)
    assert asked == []


# ---- contact_sheet() with real ffmpeg

@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_contact_sheet_makes_one_tiled_jpeg(tmp_path):
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc=duration=12:size=640x360:rate=10", "-pix_fmt",
                    "yuv420p", str(src)], check=True)
    sheet = vision.contact_sheet(src, 1.0, 11.0)
    assert sheet[:3] == b"\xff\xd8\xff"
    out = tmp_path / "sheet.jpg"
    out.write_bytes(sheet)
    size = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
                           "-of", "csv=p=0", str(out)], capture_output=True, text=True)
    assert size.stdout.strip() == f"{384 * vision.COLS},{216 * vision.ROWS}"
    assert vision.contact_sheet(tmp_path / "missing.mp4", 0.0, 5.0) is None


# ---- local route (Ollama)

def ollama(monkeypatch, content, models=("eyes-model",), fail_think=False):
    """Fake Ollama: /api/tags lists `models`, /api/chat answers with `content`."""
    calls = []

    def urlopen(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        if url.endswith("/api/tags"):
            return FakeReply(json.dumps({"models": [{"name": m} for m in models]}).encode())
        body = json.loads(req.data)
        calls.append(body)
        if fail_think and "think" in body:
            raise llm.urllib.error.HTTPError(url, 400, "Bad Request", {}, None)
        return FakeReply(json.dumps({"message": {"content": content}}).encode())

    monkeypatch.setattr(llm.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(llm, "_backend", "local")
    monkeypatch.setattr(vision, "_local", {})
    monkeypatch.setattr(vision, "_no_think", set())
    monkeypatch.setattr(vision, "contact_sheet", lambda p, s, e: b"JPEGDATA")
    return calls


def test_local_look_sends_the_picture_to_ollama(monkeypatch):
    calls = ollama(monkeypatch, reply("a boss fight", game=True, event=True))
    assert vision.enabled(CFG)
    seen = vision.look("x.mp4", 0, 30, CFG)
    assert seen["visual"] == 7.0 and seen["screen"] == "a boss fight"
    user = calls[0]["messages"][1]
    assert calls[0]["model"] == "eyes-model" and calls[0]["think"] is False
    assert user["images"] == ["SlBFR0RBVEE="] and "transcript" not in user["content"]
    assert calls[0]["options"]["num_gpu"] == 0
    vision.look("x.mp4", 0, 30, {**CFG, "vision_gpu": True})
    assert "num_gpu" not in calls[1]["options"]
    assert calls[0]["format"]["required"] == [
        "screen", "dead", "game", "event", "reaction", "clear", "opens", "payoff"]


def test_local_look_retries_a_model_without_thinking_mode(monkeypatch):
    calls = ollama(monkeypatch, reply(game=True), fail_think=True)
    assert vision.look("x.mp4", 0, 30, CFG)["visual"] == 4.5
    assert len(calls) == 2 and "think" not in calls[1]
    vision.look("x.mp4", 0, 30, CFG)
    assert len(calls) == 3


def test_local_eyes_are_off_when_ollama_lacks_the_model(monkeypatch):
    ollama(monkeypatch, "{}", models=("llama3.2:latest",))
    assert not vision.enabled(CFG)
    assert vision.enabled({**CFG, "vision_model": "llama3.2"})


# ---- cheap picture checks (no model)

def frames_of(kind, seconds=30):
    n = seconds * signals.FPS
    rng = np.random.default_rng(0)
    if kind == "black":
        return np.zeros((n, signals.GH, signals.GW), dtype=np.uint8)
    if kind == "frozen":
        return np.tile(rng.integers(0, 255, (1, signals.GH, signals.GW), dtype=np.uint8), (n, 1, 1))
    return rng.integers(0, 255, (n, signals.GH, signals.GW), dtype=np.uint8)


def test_black_and_frozen_pictures_are_found_without_a_model():
    assert signals.dead_picture(frames_of("black")) == "black"
    assert signals.dead_picture(frames_of("frozen")) == "frozen"
    assert signals.dead_picture(frames_of("moving")) is None
    mixed = np.concatenate([frames_of("moving", 30), frames_of("frozen", 30)])
    assert signals.dead_picture(mixed, 0, 30) is None
    assert signals.dead_picture(mixed, 30, 60) == "frozen"
    assert signals.dead_picture(mixed, 0, 60) is None      # half of it moves


def test_a_dead_picture_is_dropped_before_the_model_is_asked(monkeypatch):
    asked = looks(monkeypatch, {0.0: {"visual": 8.0, "screen": "x"}})
    scored = [cand(0.9, 0.0)]
    out, n = pipeline._apply_eyes("x.mp4", scored, scorer, CFG, 1, frames_of("black"))
    assert out[0][0] == 0.0 and asked == [] and n == 0


def test_motion_score_is_a_spike_against_the_file():
    motion = np.array([1.0] * 50 + [30.0] * 10, dtype=np.float32)
    assert signals.motion_score(motion, 50, 60) == 1.0
    assert signals.motion_score(motion, 0, 20) == 0.0
    assert signals.motion_score(np.full(60, 30.0, dtype=np.float32), 10, 30) == 0.0


ACT = {"min_clip_seconds": 15, "max_clip_seconds": 60}


def test_action_windows_are_found_where_nobody_talks():
    db = np.array([-40.0] * 80 + [-15.0] * 20 + [-40.0] * 20, dtype=np.float32)
    motion = np.array([1.0] * 80 + [40.0] * 20 + [1.0] * 20, dtype=np.float32)
    quiet = pipeline.action_windows([], db, motion, ACT)
    assert quiet and quiet[0].action and quiet[0].text == ""
    assert quiet[0].start <= 85 and quiet[0].end >= 95
    assert all(a.end <= b.start or b.end <= a.start for a in quiet for b in quiet if a is not b)
    words = [{"word": "hi", "start": float(t), "end": t + 0.9} for t in range(120)]
    assert pipeline.action_windows(words, db, motion, ACT) == []


def act(start=0.0):
    w = Window(start, start + 20.0, "", [], action=True)
    sig = Signals(loudness=1.0, motion=1.0, weights={**WEIGHTS, "motion": 0.25})
    return (score_window(w, sig), w, sig)


def test_an_action_window_is_scored_without_text():
    assert act()[0] == 1.0
    w = Window(0.0, 20.0, "", [], action=True)
    assert score_window(w, Signals(loudness=0.0, motion=0.0, weights=WEIGHTS)) == 0.0


def test_an_action_window_needs_the_eyes_to_see_an_event(monkeypatch):
    looks(monkeypatch, {0.0: {"visual": 7.0, "screen": "a car crash", "event": True}})
    scored = [act()]
    out, n = pipeline._apply_eyes("x.mp4", scored, scorer, CFG, 1)
    assert n == 1 and out[0][0] > CFG["min_score"] and scored[0][1].note == "a car crash"
    looks(monkeypatch, {0.0: {"visual": 4.5, "screen": "driving", "event": False}})
    assert pipeline._apply_eyes("x.mp4", [act()], scorer, CFG, 1)[0][0][0] == 0.0
    looks(monkeypatch, {})                                   # the look failed
    assert pipeline._apply_eyes("x.mp4", [act()], scorer, CFG, 1)[0][0][0] == 0.0
    off = {**CFG, "vision": False}
    assert pipeline._apply_eyes("x.mp4", [act()], scorer, off, 1)[0][0][0] == 0.0


def test_a_dropped_moment_takes_the_overlapping_ones_with_it(monkeypatch):
    asked = looks(monkeypatch, {0.0: {"visual": 1.0, "screen": "loading screen"}})
    scored = [cand(0.9, 0.0), cand(0.85, 10.0), cand(0.8, 100.0)]
    out, n = pipeline._apply_eyes("x.mp4", scored, scorer, {**CFG, "vision_max_looks": 1}, 1)
    assert asked == [0.0] and n == 1
    assert out[0][0] == 0.0 and out[1][0] == 0.0          # 10-40 s is mostly 0-30 s
    assert out[2][0] == scored[2][0]                      # 100-130 s is another picture


# ---------- learned from the most viewed Shorts ----------

def test_quality_answers_add_to_the_rating():
    assert vision.rating({"clear": True, "opens": True, "payoff": True}) == 5.0
    assert vision.rating({"game": True, "event": True, "payoff": True}) == 7.5
    assert vision.rating({"game": True, "opens": True}) == 5.5
    assert vision.rating({k: True for k in vision.POINTS}) == 10.0
    assert vision.rating({"dead": True, "clear": True, "payoff": True}) == 0.0


def test_the_quality_questions_are_in_the_prompt():
    system, schema, keys = vision._prompt({"vision_topic": None})
    for k in vision.QUALITY:
        assert k in keys and f"{k}:" in system and schema["properties"][k] == {"type": "boolean"}


def test_action_window_starts_just_before_the_biggest_movement():
    db = np.array([-40.0] * 80 + [-15.0] * 20 + [-40.0] * 20, dtype=np.float32)
    motion = np.array([1.0] * 88 + [60.0] + [40.0] * 11 + [1.0] * 20, dtype=np.float32)
    w = pipeline.action_windows([], db, motion, {**ACT, "hook_seconds": 2})[0]
    assert (w.start, w.end) == (86.0, 106.0)
    late = np.array([1.0] * 118 + [60.0, 1.0], dtype=np.float32)
    w = pipeline.action_windows([], np.full(120, -15.0, dtype=np.float32) * (late > 5) - 40 * (late <= 5),
                                late, {**ACT, "hook_seconds": 2})
    assert all(x.end <= 120 and x.duration == 20 for x in w)


def test_clip_lengths_aim_for_the_targets():
    from clipper.moments import candidate_windows
    words = [{"word": "word.", "start": float(t), "end": t + 0.8} for t in range(70)]
    got = {round(w.duration) for w in candidate_windows(words, 15, 60, [20, 29, 45]) if w.start == 0}
    assert got == {20, 29, 45}
    old = {round(w.duration) for w in candidate_windows(words, 15, 60) if w.start == 0}
    assert old == {20, 38, 55}


def test_punch_ins_land_on_sentence_starts():
    from clipper import edit
    words = [{"word": "a.", "start": float(t), "end": t + 0.8} for t in range(12)]
    assert edit.punch_times(words, 12.8, 3.0) == [3.0, 6.0, 9.0]
    assert edit.punch_times(words, 12.8, 100.0) == []
    run_on = [{"word": "a", "start": t * 0.5, "end": t * 0.5 + 0.4} for t in range(24)]
    assert edit.punch_times(run_on, 12.0, 3.0) == [6.0]       # no break: after twice as long
    f = edit.punch_filter([3.0, 6.0, 9.0], 1.08)
    assert f.startswith("zoompan=z='1+0.080*(between(it,3.0,5.999)+between(it,9.0,")
    assert f.endswith("s=1080x1920:fps=30,")
    assert edit.punch_filter([], 1.08) == "" and edit.punch_filter([3.0], 1.0) == ""

def test_no_unseen_clip_after_an_off_topic_look(monkeypatch):
    one = {**CFG, "vision_max_looks": 1}
    asked = looks(monkeypatch, {0.0: {"visual": 2.0, "topic": False, "screen": "people talking"}})
    scored = [cand(0.9, 0.0), cand(0.88, 2.0), cand(0.85, 100.0)]   # the second overlaps the first
    out, n = pipeline._apply_eyes("x.mp4", scored, scorer, one, 1)
    assert asked == [0.0] and n == 1 and [x[0] for x in out] == [0.0, 0.0, 0.0]
    asked = looks(monkeypatch, {0.0: {"visual": 6.0, "topic": True, "screen": "a chase"}})
    scored = [cand(0.9, 0.0), cand(0.85, 100.0)]
    out, n = pipeline._apply_eyes("x.mp4", scored, scorer, one, 1)
    assert asked == [0.0] and out[1][0] == scored[1][0]       # a good look spoils nothing
