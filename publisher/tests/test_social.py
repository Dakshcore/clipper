"""TikTok and Instagram adapters, tested against fake servers only.
Nothing here touches the network or a real account."""
import json

import pytest

from publisher.adapters import instagram as ig
from publisher.adapters import tiktok as tt
from publisher.adapters.base import DestinationBlocked, NotSetUp
from publisher.config import DEFAULTS, load_config
from publisher.core import Publisher
from publisher.state import State

from test_publisher import FakeAdapter, cfg, make_clips, T0

MD = {"title": "He did not see that coming", "description": "d", "tags": ["gta 6", "clips"],
      "privacy_status": "public"}
TT_ENV = {"TIKTOK_CLIENT_KEY": "k", "TIKTOK_CLIENT_SECRET": "s", "TIKTOK_REFRESH_TOKEN": "r0"}
IG_ENV = {"INSTAGRAM_ACCESS_TOKEN": "tok", "INSTAGRAM_USER_ID": "1234"}


def conf(**over):
    c = {"tiktok": dict(DEFAULTS["tiktok"]), "instagram": dict(DEFAULTS["instagram"])}
    for k, v in over.items():
        c[k].update(v)
    return c


class FakeTikTok:
    """Answers like TikTok's API; records every call."""

    def __init__(self, options=("SELF_ONLY",), put=201, init_error=None, token_status=200):
        self.calls, self.options, self.put = [], list(options), put
        self.init_error, self.token_status = init_error, token_status

    def __call__(self, method, url, headers=None, data=None, timeout=120):
        self.calls.append((method, url, headers or {}, data))
        ok = {"code": "ok"}
        if url.endswith("/v2/oauth/token/"):
            if self.token_status != 200:
                return self.token_status, b'{"error": "invalid_grant"}'
            return 200, json.dumps({"access_token": "a1", "refresh_token": "r1",
                                    "expires_in": 86400}).encode()
        if url.endswith("/creator_info/query/"):
            return 200, json.dumps({"data": {"privacy_level_options": self.options},
                                    "error": ok}).encode()
        if url.endswith("/video/init/"):
            if self.init_error:
                return 403, json.dumps({"error": {"code": self.init_error}}).encode()
            return 200, json.dumps({"data": {
                "publish_id": "p1", "upload_url": "https://open-upload.tiktokapis.com/video/?id=1"},
                "error": ok}).encode()
        if method == "PUT":
            return self.put, b""
        if url.endswith("/status/fetch/"):
            return 200, json.dumps({"data": {"status": "PUBLISH_COMPLETE"}, "error": ok}).encode()
        raise AssertionError(url)


def tiktok(tmp_path, fake, env=TT_ENV, **opts):
    return tt.TikTokAdapter(conf(tiktok=opts), call=fake, now=lambda: T0, env=env,
                            token_file=tmp_path / "secrets" / "tiktok_token.json")


def clip(tmp_path, size=10):
    p = tmp_path / "c.mp4"
    p.write_bytes(b"v" * size)
    return p


def test_tiktok_without_account_details_is_not_set_up(tmp_path):
    fake = FakeTikTok()
    with pytest.raises(NotSetUp):
        tiktok(tmp_path, fake, env={})
    assert fake.calls == []                       # nothing was sent anywhere
    assert not getattr(NotSetUp("x"), "stop_run", False)


def test_tiktok_upload_sends_what_the_docs_ask_for(tmp_path):
    fake = FakeTikTok()
    a = tiktok(tmp_path, fake)
    assert a.upload(clip(tmp_path), MD) == "p1"
    urls = [c[1] for c in fake.calls]
    assert urls[0].endswith("/v2/oauth/token/")
    assert urls[1].endswith("/v2/post/publish/creator_info/query/")
    assert urls[2] == "https://open.tiktokapis.com/v2/post/publish/video/init/"
    _, _, headers, data = fake.calls[2]
    assert headers["Authorization"] == "Bearer a1"
    assert headers["Content-Type"] == "application/json; charset=UTF-8"
    body = json.loads(data)
    assert body["post_info"]["privacy_level"] == "SELF_ONLY"
    assert body["post_info"]["title"] == "He did not see that coming #gta6 #clips"
    assert body["source_info"] == {"source": "FILE_UPLOAD", "video_size": 10,
                                   "chunk_size": 10, "total_chunk_count": 1}
    method, url, headers, data = fake.calls[3]
    assert (method, data) == ("PUT", b"v" * 10)
    assert headers["Content-Range"] == "bytes 0-9/10"
    assert headers["Content-Type"] == "video/mp4"
    assert "Authorization" not in headers          # the token never goes to the upload host
    assert a.status("p1") == {"state": "PUBLISH_COMPLETE", "reason": None}


def test_tiktok_keeps_the_rotated_refresh_token_and_reuses_the_access_token(tmp_path):
    fake = FakeTikTok()
    a = tiktok(tmp_path, fake)
    a.upload(clip(tmp_path), MD)
    a.upload(clip(tmp_path), MD)
    assert sum(c[1].endswith("/oauth/token/") for c in fake.calls) == 1
    saved = json.loads((tmp_path / "secrets" / "tiktok_token.json").read_text())
    assert saved["refresh_token"] == "r1"
    again = tiktok(tmp_path, FakeTikTok())         # a restart reads the saved token
    assert again.token["refresh_token"] == "r1"


def test_tiktok_privacy_the_account_does_not_allow_keeps_the_clip_pending(tmp_path):
    fake = FakeTikTok(options=["SELF_ONLY"])
    a = tiktok(tmp_path, fake, privacy_level="PUBLIC_TO_EVERYONE")
    with pytest.raises(DestinationBlocked) as e:
        a.upload(clip(tmp_path), MD)
    assert e.value.not_started and not getattr(e.value, "stop_run", False)
    assert not any(c[1].endswith("/video/init/") for c in fake.calls)


def test_tiktok_refusals_before_the_post_exist_are_blocked_not_failed(tmp_path):
    with pytest.raises(DestinationBlocked):
        tiktok(tmp_path, FakeTikTok(init_error="spam_risk_too_many_posts")).upload(clip(tmp_path), MD)
    with pytest.raises(DestinationBlocked):
        (tmp_path / "b").mkdir()
        tiktok(tmp_path / "b", FakeTikTok(token_status=400)).upload(clip(tmp_path), MD)


def test_tiktok_refused_bytes_is_a_failed_upload(tmp_path):
    with pytest.raises(RuntimeError) as e:
        tiktok(tmp_path, FakeTikTok(put=500)).upload(clip(tmp_path), MD)
    assert not isinstance(e.value, DestinationBlocked)


def test_tiktok_never_sends_the_file_to_a_foreign_host(tmp_path):
    class Odd(FakeTikTok):
        def __call__(self, method, url, headers=None, data=None, timeout=120):
            if url.endswith("/video/init/"):
                self.calls.append((method, url, headers, data))
                return 200, json.dumps({"data": {"publish_id": "p1",
                                                 "upload_url": "https://evil.example/x"},
                                        "error": {"code": "ok"}}).encode()
            return super().__call__(method, url, headers, data, timeout)
    fake = Odd()
    with pytest.raises(DestinationBlocked):
        tiktok(tmp_path, fake).upload(clip(tmp_path), MD)
    assert not any(c[0] == "PUT" for c in fake.calls)


def test_tiktok_chunks_and_caption_limits():
    mb = 1024 * 1024
    assert tt.chunks(4 * mb) == [(0, 4 * mb - 1)]
    assert tt.chunks(64 * mb) == [(0, 64 * mb - 1)]
    parts = tt.chunks(65 * mb)
    assert len(parts) == 6 == (65 * mb) // tt.CHUNK
    assert parts[0] == (0, 10 * mb - 1) and parts[-1] == (50 * mb, 65 * mb - 1)
    assert all(b + 1 == parts[i + 1][0] for i, (_, b) in enumerate(parts[:-1]))
    long = tt.caption({"title": "x" * 3000, "tags": []})
    assert len(long) == 2200
    assert len(tt.cut_utf16("\U0001F600" * 5, 5)) == 2      # each is 2 UTF-16 units


class FakeMeta:
    def __init__(self, codes=("IN_PROGRESS", "FINISHED"), start=200, upload_ok=True,
                 publish=200, uri="https://rupload.facebook.com/ig-api-upload/v23.0/900"):
        self.calls, self.codes, self.start = [], list(codes), start
        self.upload_ok, self.publish, self.uri = upload_ok, publish, uri

    def __call__(self, method, url, headers=None, data=None, timeout=120):
        self.calls.append((method, url, headers or {}, data))
        if method == "POST" and url.endswith("/1234/media"):
            if self.start != 200:
                return self.start, b'{"error": {"message": "bad token"}}'
            return 200, json.dumps({"id": "900", "uri": self.uri}).encode()
        if "rupload" in url or "evil" in url:
            return 200, json.dumps({"success": self.upload_ok}).encode()
        if method == "GET" and "/900?" in url:
            return 200, json.dumps({"status_code": self.codes.pop(0)}).encode()
        if url.endswith("/1234/media_publish"):
            return self.publish, (b'{"id": "777"}' if self.publish == 200 else b"{}")
        raise AssertionError(url)


def insta(fake, env=IG_ENV, sleeps=None, **opts):
    return ig.InstagramAdapter(conf(instagram=opts), call=fake, env=env,
                               sleep=(sleeps.append if sleeps is not None else lambda s: None))


def test_instagram_without_account_details_is_not_set_up():
    fake = FakeMeta()
    with pytest.raises(NotSetUp):
        insta(fake, env={})
    with pytest.raises(NotSetUp):
        insta(fake, env={"INSTAGRAM_ACCESS_TOKEN": "t", "INSTAGRAM_USER_ID": "me/../x"})
    assert fake.calls == []


def test_instagram_upload_follows_the_resumable_flow(tmp_path):
    fake, sleeps = FakeMeta(), []
    a = insta(fake, sleeps=sleeps, api_version="v23.0")
    assert a.upload(clip(tmp_path), MD) == "777"
    method, url, headers, data = fake.calls[0]
    assert (method, url) == ("POST", "https://graph.facebook.com/v23.0/1234/media")
    assert headers["Authorization"] == "Bearer tok"
    body = json.loads(data)
    assert body["media_type"] == "REELS" and body["upload_type"] == "resumable"
    assert body["caption"] == "He did not see that coming\n\n#gta6 #clips"
    method, url, headers, data = fake.calls[1]
    assert url == "https://rupload.facebook.com/ig-api-upload/v23.0/900"
    assert headers["Authorization"] == "OAuth tok"
    assert (headers["offset"], headers["file_size"], data) == ("0", "10", b"v" * 10)
    assert "status_code" in fake.calls[2][1] and "tok" not in fake.calls[2][1]
    assert sleeps == [5.0]                         # asked twice, waited once
    assert json.loads(fake.calls[-1][3]) == {"creation_id": "900"}


def test_instagram_is_only_used_for_public_posts(tmp_path):
    fake = FakeMeta()
    with pytest.raises(DestinationBlocked):
        insta(fake).upload(clip(tmp_path), {**MD, "privacy_status": "private"})
    assert fake.calls == []


def test_instagram_refused_start_keeps_the_clip_pending(tmp_path):
    with pytest.raises(DestinationBlocked):
        insta(FakeMeta(start=400)).upload(clip(tmp_path), MD)
    fake = FakeMeta(uri="https://evil.example/upload")
    with pytest.raises(DestinationBlocked):
        insta(fake).upload(clip(tmp_path), MD)
    assert len(fake.calls) == 1                    # the file and token went nowhere


def test_instagram_does_not_publish_a_video_meta_could_not_process(tmp_path):
    for fake in (FakeMeta(codes=["ERROR"]), FakeMeta(upload_ok=False),
                 FakeMeta(codes=["IN_PROGRESS"] * 100)):
        with pytest.raises(RuntimeError) as e:
            insta(fake, wait_seconds=10).upload(clip(tmp_path), MD)
        assert not isinstance(e.value, DestinationBlocked)
        assert not any(c[1].endswith("/media_publish") for c in fake.calls)


def test_a_destination_without_details_never_stops_youtube(tmp_path):
    (tmp_path / "out").mkdir()
    make_clips(tmp_path / "out", 2)
    yt, lines = FakeAdapter(), []
    c = cfg(tmp_path / "out", destinations=["tiktok", "youtube", "instagram"],
            privacy_status="public", **conf())
    p = Publisher(c, State(tmp_path / "state.json"), {
        "youtube": yt,
        "tiktok": lambda: tt.TikTokAdapter(c, env={}, token_file=tmp_path / "t.json"),
        "instagram": lambda: ig.InstagramAdapter(c, env={})},
        now=lambda: T0, out=lines.append)
    assert p.run_once()["uploaded"] == 2 and len(yt.uploaded) == 2
    assert sum("is not set up yet" in line for line in lines) == 2
    state = json.loads((tmp_path / "state.json").read_text())
    assert "failed" not in json.dumps(state)


def test_a_blocked_destination_keeps_its_clip_pending_and_the_rest_go_on(tmp_path):
    (tmp_path / "out").mkdir()
    make_clips(tmp_path / "out", 1)
    yt = FakeAdapter()
    c = cfg(tmp_path / "out", destinations=["tiktok", "youtube"], **conf())
    fake = FakeTikTok(init_error="unaudited_client_can_only_post_to_private_accounts")
    st = State(tmp_path / "state.json")
    p = Publisher(c, st, {"youtube": yt, "tiktok": tt.TikTokAdapter(
        c, call=fake, now=lambda: T0, env=TT_ENV, token_file=tmp_path / "t.json")},
        now=lambda: T0, out=lambda *_: None)
    summary = p.run_once()
    assert (summary["uploaded"], summary["failed"]) == (1, 0)
    assert st.get("youtube_test_000000_abc123", "tiktok")["status"] == "pending"


def test_config_keeps_the_new_destinations_off_and_rejects_unknown_ones(tmp_path):
    assert DEFAULTS["destinations"] == ["youtube"]
    f = tmp_path / "config.yaml"
    f.write_text("tiktok:\n  privacy_level: PUBLIC_TO_EVERYONE\n", encoding="utf-8")
    c = load_config(f)
    assert c["destinations"] == ["youtube"]
    assert c["tiktok"]["privacy_level"] == "PUBLIC_TO_EVERYONE"
    assert c["tiktok"]["api_daily_upload_limit"] == 10 == c["instagram"]["api_daily_upload_limit"]
    f.write_text("destinations: [youtube, tiktok, snapchat]\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(f)
