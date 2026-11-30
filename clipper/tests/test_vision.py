"""The eyes: frames of a candidate moment judged by a vision model.
No live server is needed; the ffmpeg test is skipped when ffmpeg is missing."""
import json
import shutil
import subprocess

import pytest

from clipper import llm, pipeline, vision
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
    calls = venice(monkeypatch, 'Sure. {"screen": "a car  crash\\n on a bridge", "visual": 8}')
    seen = vision.look("x.mp4", 10.0, 40.0, CFG)
    assert seen == {"visual": 8.0, "screen": "a car crash on a bridge"}
    assert calls[0]["model"] == "eyes-model"
    parts = calls[0]["messages"][1]["content"]
    assert parts[0] == {"type": "text", "text": "Rate this picture."}
    assert parts[1]["image_url"]["url"] == "data:image/jpeg;base64,SlBFR0RBVEE="


def test_look_clamps_the_number(monkeypatch):
    monkeypatch.setattr(vision, "contact_sheet", lambda p, s, e: b"J")
    venice(monkeypatch, '{"screen": "x", "visual": 42}')
    assert vision.look("x.mp4", 0, 30, CFG)["visual"] == 10.0


@pytest.mark.parametrize("reply", ["no json here", '{"screen": "x"}',
                                   '{"visual": "high"}', '{"visual": NaN}', ""])
def test_look_gives_none_on_a_bad_reply(monkeypatch, reply):
    monkeypatch.setattr(vision, "contact_sheet", lambda p, s, e: b"J")
    venice(monkeypatch, reply)
    assert vision.look("x.mp4", 0, 30, CFG) is None


def test_look_gives_none_without_frames(monkeypatch):
    monkeypatch.setattr(vision, "contact_sheet", lambda p, s, e: None)
    calls = venice(monkeypatch, '{"screen": "x", "visual": 8}')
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
    assert size.stdout.strip() == f"{640 * vision.COLS},{360 * vision.ROWS}"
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
    calls = ollama(monkeypatch, '{"screen": "a boss fight", "visual": 7}')
    assert vision.enabled(CFG)
    assert vision.look("x.mp4", 0, 30, CFG) == {"visual": 7.0, "screen": "a boss fight"}
    user = calls[0]["messages"][1]
    assert calls[0]["model"] == "eyes-model" and calls[0]["think"] is False
    assert user["images"] == ["SlBFR0RBVEE="] and "transcript" not in user["content"]
    assert calls[0]["options"]["num_gpu"] == 0
    vision.look("x.mp4", 0, 30, {**CFG, "vision_gpu": True})
    assert "num_gpu" not in calls[1]["options"]
    assert calls[0]["format"]["required"] == ["screen", "visual"]


def test_local_look_retries_a_model_without_thinking_mode(monkeypatch):
    calls = ollama(monkeypatch, '{"screen": "x", "visual": 4}', fail_think=True)
    assert vision.look("x.mp4", 0, 30, CFG)["visual"] == 4.0
    assert len(calls) == 2 and "think" not in calls[1]
    vision.look("x.mp4", 0, 30, CFG)
    assert len(calls) == 3


def test_local_eyes_are_off_when_ollama_lacks_the_model(monkeypatch):
    ollama(monkeypatch, "{}", models=("llama3.2:latest",))
    assert not vision.enabled(CFG)
    assert vision.enabled({**CFG, "vision_model": "llama3.2"})
