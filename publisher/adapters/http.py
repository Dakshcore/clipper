"""One small HTTP call, so the TikTok and Instagram adapters need no extra
package and tests can swap it for a fake."""
import json
import urllib.error
import urllib.request


def call(method: str, url: str, headers: dict = None, data: bytes = None, timeout: float = 120):
    """Return (status, body bytes). An HTTP error status is returned, not
    raised; a network error raises OSError."""
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def as_json(body: bytes) -> dict:
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}
