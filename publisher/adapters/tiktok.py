"""TikTok via the official Content Posting API (Direct Post, FILE_UPLOAD).

Flow, from TikTok's "Content Posting API" docs: ask creator_info which
privacy levels the account allows, POST /v2/post/publish/video/init/ to get a
publish_id and an upload_url, then PUT the file to the upload_url. No browser
automation. The account details are placeholders until the owner fills them
in (see SETUP)."""
import json
import os
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from ..config import SECRETS
from . import http
from .base import Adapter, DestinationBlocked, NotSetUp

API = "https://open.tiktokapis.com"
UPLOAD_HOST = ".tiktokapis.com"   # the token-free upload address must be TikTok's own
TOKEN_FILE = SECRETS / "tiktok_token.json"
PRIVACY = ("SELF_ONLY", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "PUBLIC_TO_EVERYONE")
CAPTION_MAX = 2200            # UTF-16 units, TikTok's limit for `title`
MB = 1024 * 1024
ONE_PIECE_MAX = 64 * MB       # larger files must be sent in chunks
CHUNK = 10 * MB               # chunks must be 5 to 64 MB; the last takes the rest

SETUP = """TikTok is not set up yet. One-time steps (you do these yourself):
  1. developers.tiktok.com -> create an app -> add the "Content Posting API"
     product with Direct Post, scope video.publish.
  2. Authorize your own TikTok account for the app and get a refresh token.
  3. Put TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET and TIKTOK_REFRESH_TOKEN in
     publisher/.env (see .env.example).
  4. Add tiktok to `destinations` in config.yaml.
Until TikTok has audited the app, it only accepts privacy_level SELF_ONLY."""


def cut_utf16(text: str, limit: int) -> str:
    out, used = [], 0
    for ch in text:
        n = 2 if ord(ch) > 0xFFFF else 1
        if used + n > limit:
            break
        out.append(ch)
        used += n
    return "".join(out)


def caption(metadata: dict) -> str:
    tags = " ".join("#" + t.replace(" ", "") for t in metadata.get("tags", []))
    return cut_utf16(f"{metadata['title']} {tags}".strip(), CAPTION_MAX)


def chunks(size: int) -> list:
    """[(first byte, last byte)] for a file of `size` bytes."""
    if size <= ONE_PIECE_MAX:
        return [(0, size - 1)]
    n = size // CHUNK
    return [(i * CHUNK, size - 1 if i == n - 1 else (i + 1) * CHUNK - 1) for i in range(n)]


class TikTokAdapter(Adapter):
    name = "tiktok"

    def __init__(self, cfg: dict, call=http.call, now=time.time, env=None, token_file=None):
        env = os.environ if env is None else env
        self.opts, self.call, self.now = cfg["tiktok"], call, now
        self.token_file = Path(token_file) if token_file else TOKEN_FILE
        self.key, self.secret = env.get("TIKTOK_CLIENT_KEY"), env.get("TIKTOK_CLIENT_SECRET")
        self.token = self._load(env.get("TIKTOK_REFRESH_TOKEN"))
        if not self.key or not self.secret or not self.token.get("refresh_token"):
            raise NotSetUp(SETUP)
        if self.opts["privacy_level"] not in PRIVACY:
            raise NotSetUp(f"tiktok.privacy_level must be one of {PRIVACY}")

    def _load(self, seed) -> dict:
        try:
            return json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"refresh_token": seed} if seed else {}

    def _save(self) -> None:
        self.token_file.parent.mkdir(exist_ok=True)
        tmp = self.token_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.token), encoding="utf-8")   # never printed
        os.replace(tmp, self.token_file)

    def _access(self) -> str:
        """A valid access token; TikTok's refresh call may rotate the refresh token."""
        if self.token.get("access_token") and self.token.get("expires_at", 0) > self.now() + 60:
            return self.token["access_token"]
        body = urlencode({"client_key": self.key, "client_secret": self.secret,
                          "grant_type": "refresh_token",
                          "refresh_token": self.token["refresh_token"]}).encode()
        try:
            status, raw = self.call("POST", API + "/v2/oauth/token/",
                                    {"Content-Type": "application/x-www-form-urlencoded"}, body)
        except OSError as e:
            raise DestinationBlocked(f"could not reach TikTok to sign in ({type(e).__name__})") from e
        data = http.as_json(raw)
        if status != 200 or not data.get("access_token"):
            raise DestinationBlocked(
                f"TikTok sign-in was refused (HTTP {status} {data.get('error', '')}). "
                "Get a new refresh token; the clip stays pending.")
        self.token = {"access_token": data["access_token"],
                      "refresh_token": data.get("refresh_token") or self.token["refresh_token"],
                      "expires_at": self.now() + float(data.get("expires_in", 0))}
        self._save()
        return self.token["access_token"]

    def _api(self, path: str, body: dict) -> dict:
        """POST to the TikTok API. Returns `data`; any refusal here happens
        before a post exists, so it is a DestinationBlocked."""
        headers = {"Authorization": "Bearer " + self._access(),
                   "Content-Type": "application/json; charset=UTF-8"}
        try:
            status, raw = self.call("POST", API + path, headers, json.dumps(body).encode())
        except OSError as e:
            raise DestinationBlocked(f"could not reach TikTok ({type(e).__name__})") from e
        reply = http.as_json(raw)
        code = (reply.get("error") or {}).get("code")
        if status != 200 or code != "ok":
            raise DestinationBlocked(f"TikTok refused {path} (HTTP {status} {code}). "
                                     "The clip stays pending.")
        return reply.get("data") or {}

    def upload(self, clip: Path, metadata: dict) -> str:
        level = self.opts["privacy_level"]
        allowed = self._api("/v2/post/publish/creator_info/query/", {}).get(
            "privacy_level_options") or []
        if level not in allowed:
            raise DestinationBlocked(f"this TikTok account does not allow privacy_level "
                                     f"{level} (allowed: {allowed}). The clip stays pending.")
        size = clip.stat().st_size
        parts = chunks(size)
        first = parts[0][1] - parts[0][0] + 1
        data = self._api("/v2/post/publish/video/init/", {
            "post_info": {"title": caption(metadata), "privacy_level": level,
                          "disable_duet": bool(self.opts["disable_duet"]),
                          "disable_stitch": bool(self.opts["disable_stitch"]),
                          "disable_comment": bool(self.opts["disable_comment"])},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": first, "total_chunk_count": len(parts)}})
        publish_id, url = data.get("publish_id"), str(data.get("upload_url") or "")
        u = urlsplit(url)
        if (not publish_id or u.scheme != "https"
                or not (u.hostname or "").endswith(UPLOAD_HOST)):
            raise DestinationBlocked("TikTok's reply had no usable upload address. "
                                     "The clip stays pending.")
        # From here a post exists at TikTok: a failure is a failed upload.
        with open(clip, "rb") as f:
            for a, b in parts:
                f.seek(a)
                status, _ = self.call("PUT", url, {
                    "Content-Type": "video/mp4", "Content-Length": str(b - a + 1),
                    "Content-Range": f"bytes {a}-{b}/{size}"}, f.read(b - a + 1), 600)
                if status not in (200, 201, 206):
                    raise RuntimeError(f"TikTok refused the video bytes (HTTP {status}), "
                                       f"publish_id {publish_id}")
        return publish_id

    def status(self, id: str) -> dict:
        d = self._api("/v2/post/publish/status/fetch/", {"publish_id": id})
        return {"state": d.get("status"), "reason": d.get("fail_reason")}
