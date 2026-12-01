"""Instagram Reels via Meta's resumable upload ("Upload Video to Meta
Servers" in the Instagram Platform docs, updated 2026-03-15).

Flow: create a REELS container with upload_type=resumable, POST the file to
the rupload address Meta returns, wait until the container is FINISHED, then
media_publish. Needs an app with Facebook Login for Business and an Instagram
professional account. Instagram has no private posts, so this adapter only
runs with privacy_status: public. No browser automation."""
import json
import os
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from . import http
from .base import Adapter, DestinationBlocked, NotSetUp

GRAPH = "https://graph.facebook.com"
UPLOAD_HOST = "rupload.facebook.com"
CAPTION_MAX = 2200

SETUP = """Instagram is not set up yet. One-time steps (you do these yourself):
  1. Make the Instagram account a professional (creator or business) account
     linked to a Facebook Page.
  2. developers.facebook.com -> create an app with Facebook Login for Business
     and the Instagram content publishing permission.
  3. Get a long-lived user access token and the Instagram user id.
  4. Put INSTAGRAM_ACCESS_TOKEN and INSTAGRAM_USER_ID in publisher/.env
     (see .env.example).
  5. Add instagram to `destinations` in config.yaml."""


def caption(metadata: dict) -> str:
    tags = " ".join("#" + t.replace(" ", "") for t in metadata.get("tags", []))
    return f"{metadata['title']}\n\n{tags}".strip()[:CAPTION_MAX]


class InstagramAdapter(Adapter):
    name = "instagram"

    def __init__(self, cfg: dict, call=http.call, sleep=time.sleep, env=None):
        env = os.environ if env is None else env
        self.opts, self.call, self.sleep = cfg["instagram"], call, sleep
        self.token, self.user = env.get("INSTAGRAM_ACCESS_TOKEN"), env.get("INSTAGRAM_USER_ID")
        if not self.token or not self.user or not str(self.user).isdigit():
            raise NotSetUp(SETUP)
        version = str(self.opts.get("api_version") or "").strip("/")
        self.base = GRAPH + ("/" + version if version else "")

    def _graph(self, method: str, path: str, params: dict = None):
        url = f"{self.base}/{path}" + ("?" + urlencode(params) if method == "GET" and params else "")
        data = json.dumps(params).encode() if method == "POST" else None
        status, raw = self.call(method, url, {"Authorization": "Bearer " + self.token,
                                              "Content-Type": "application/json"}, data)
        reply = http.as_json(raw)
        return status, reply, str((reply.get("error") or {}).get("message", ""))[:200]

    def upload(self, clip: Path, metadata: dict) -> str:
        if metadata["privacy_status"] != "public":
            raise DestinationBlocked(
                "Instagram has no private posts; it is only used with privacy_status: "
                "public. The clip stays pending.")
        try:
            status, reply, err = self._graph("POST", f"{self.user}/media", {
                "media_type": "REELS", "upload_type": "resumable",
                "caption": caption(metadata),
                "share_to_feed": bool(self.opts["share_to_feed"])})
        except OSError as e:
            raise DestinationBlocked(f"could not reach Instagram ({type(e).__name__})") from e
        container, uri = reply.get("id"), str(reply.get("uri") or "")
        u = urlsplit(uri)
        if status != 200 or not container or u.scheme != "https" or u.hostname != UPLOAD_HOST:
            raise DestinationBlocked(f"Instagram refused to start the upload "
                                     f"(HTTP {status} {err}). The clip stays pending.")
        size = clip.stat().st_size
        status, raw = self.call("POST", uri, {
            "Authorization": "OAuth " + self.token, "offset": "0", "file_size": str(size),
            "Content-Type": "application/octet-stream"}, clip.read_bytes(), 600)
        if status != 200 or http.as_json(raw).get("success") is not True:
            raise RuntimeError(f"Instagram refused the video bytes (HTTP {status}), "
                               f"container {container}")
        waited, step, limit = 0.0, float(self.opts["poll_seconds"]), float(self.opts["wait_seconds"])
        while True:
            status, reply, err = self._graph("GET", str(container), {"fields": "status_code"})
            code = reply.get("status_code")
            if code == "FINISHED":
                break
            if code in ("ERROR", "EXPIRED") or status != 200:
                raise RuntimeError(f"Instagram could not process the video "
                                   f"(HTTP {status} {code or err}), container {container}")
            if waited >= limit:
                raise RuntimeError(f"Instagram was still processing after {limit:.0f}s, "
                                   f"container {container}; it was not published")
            self.sleep(step)
            waited += step
        status, reply, err = self._graph("POST", f"{self.user}/media_publish",
                                         {"creation_id": str(container)})
        if status != 200 or not reply.get("id"):
            raise RuntimeError(f"Instagram did not publish the reel (HTTP {status} {err}), "
                               f"container {container}")
        return str(reply["id"])

    def status(self, id: str) -> dict:
        status, reply, err = self._graph("GET", str(id), {"fields": "id,permalink"})
        return ({"state": "published", "url": reply.get("permalink")} if status == 200
                else {"state": "not found", "error": err})
