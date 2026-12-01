"""The local review page: labels change the sidecar score and are saved."""
import json
import threading
import urllib.error
import urllib.request

import pytest

from clipper import judge, review
from clipper.output import build_sidecar, write_sidecar


@pytest.fixture
def out(tmp_path, monkeypatch):
    d = tmp_path / "out"
    d.mkdir()
    monkeypatch.setattr(judge, "LOOKS", tmp_path / "looks")
    monkeypatch.setattr(review, "LABELS", tmp_path / "labels.json")
    return d


def clip(out, name, score, note=False):
    cid = f"twitch_{name}_000001_abcdef"
    write_sidecar(out, build_sidecar(
        clip_id=cid, source_url="https://twitch.tv/x", platform="twitch", start=1, end=21,
        duration=20, score=score, transcript="words", title="t"))
    (out / f"{cid}.mp4").write_bytes(b"0123456789")
    if note:
        judge.remember(cid, b"jpeg", 0.3, 0.9, False)
    return cid


def score_of(out, cid):
    return json.loads((out / f"{cid}.json").read_text(encoding="utf-8"))["score"]


def test_keep_drop_and_undo(out):
    a, b = clip(out, "a", 0.7), clip(out, "b", 0.6)
    assert review.label(a, "drop", out)["score"] == 0.0
    assert review.label(b, "keep", out)["score"] == 1.0
    assert (score_of(out, a), score_of(out, b)) == (0.0, 1.0)
    review.label(a, "keep", out)                       # changed my mind
    saved = json.loads(review.LABELS.read_text(encoding="utf-8"))
    assert saved[a]["label"] == "keep" and saved[a]["score_before"] == 0.7
    assert review.label(a, "undo", out)["label"] is None
    assert score_of(out, a) == 0.7
    shown = {c["clip_id"]: c for c in review.clips(out)}
    assert shown[a]["label"] is None and shown[b]["label"] == "keep"
    assert shown[b]["score"] == 0.6                    # the page shows the model's score


def test_a_labelled_clip_is_left_alone_by_the_judge(out):
    a = clip(out, "a", 0.7, note=True)
    assert review.clips(out)[0]["unseen"]
    review.label(a, "keep", out)
    assert judge.waiting(out) == []
    assert json.loads(review.LABELS.read_text(encoding="utf-8"))[a]["s1"] == 0.9
    review.label(a, "undo", out)
    assert [n["clip_id"] for n, _ in judge.waiting(out)] == [a]


def test_bad_requests_are_refused(out):
    a = clip(out, "a", 0.7)
    for cid, what in ((a, "publish"), ("../secret", "keep"), ("twitch_none_000001_abcdef", "keep")):
        with pytest.raises(ValueError):
            review.label(cid, what, out)
    assert score_of(out, a) == 0.7


def test_the_server_answers_only_its_own_page(out):
    a = clip(out, "a", 0.7)
    srv = review.serve(0, out)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    def call(path, data=None, headers=None):
        req = urllib.request.Request(base + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers
    try:
        assert call("/")[0] == 200
        assert [c["clip_id"] for c in json.loads(call("/api/clips")[1])] == [a]
        code, body, head = call(f"/clip/{a}.mp4", headers={"Range": "bytes=2-5"})
        assert (code, body, head["Content-Range"]) == (206, b"2345", "bytes 2-5/10")
        assert call("/clip/..%2Fx.mp4")[0] == 404
        body = json.dumps({"clip_id": a, "label": "drop"}).encode()
        js = {"Content-Type": "application/json"}
        assert call("/api/label", body, {**js, "Origin": "https://example.com"})[0] == 403
        assert call("/api/label", body, {**js, "Host": "example.com"})[0] == 403
        assert call("/api/label", body, {"Content-Type": "text/plain"})[0] == 415
        assert score_of(out, a) == 0.7
        assert call("/api/label", body, js)[0] == 200
        assert score_of(out, a) == 0.0
    finally:
        srv.shutdown()
        srv.server_close()


def test_labels_sent_at_the_same_time_are_all_saved(out):
    ids = [clip(out, f"c{i}", 0.6) for i in range(12)]
    errors = []

    def go(cid):
        try:
            review.label(cid, "keep", out)
        except Exception as e:            # noqa: BLE001 - the test reports any failure
            errors.append(e)
    threads = [threading.Thread(target=go, args=(c,)) for c in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert set(json.loads(review.LABELS.read_text(encoding="utf-8"))) == set(ids)
