import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
SECRETS = ROOT / ".secrets"
STATE_FILE = ROOT / "state.json"
PRIVACY = ("private", "unlisted", "public")

DEFAULTS = {
    "clips_dir": "../clipper/out",
    "destinations": ["youtube"],
    "dry_run": True,
    "privacy_status": "private",
    "min_score": 0.5,
    "skip_overlapping": True,
    "overlap_fraction": 0.5,
    "max_uploads_per_day": 5,
    "min_gap_minutes": 60,
    "publish_at": None,
    "daily_best": 10,
    "retry_failed": False,
    "poll_seconds": 30,
    "youtube": {"api_daily_upload_limit": 100, "category_id": "22",
                "made_for_kids": False, "notify_subscribers": False},
    # the two daily limits below are this project's own cautious caps, not
    # numbers published by TikTok or Meta
    "tiktok": {"api_daily_upload_limit": 10, "privacy_level": "SELF_ONLY",
               "disable_duet": False, "disable_stitch": False, "disable_comment": False},
    "instagram": {"api_daily_upload_limit": 10, "api_version": "", "share_to_feed": True,
                  "poll_seconds": 5, "wait_seconds": 300},
}
NESTED = ("youtube", "tiktok", "instagram")
KNOWN = NESTED


def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        if v:
            os.environ.setdefault(k.strip(), v)


def load_config(path=None) -> dict:
    path = Path(path) if path else ROOT / "config.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = {**DEFAULTS, **data}
    for name in NESTED:
        cfg[name] = {**DEFAULTS[name], **(data.get(name) or {})}
    unknown = [d for d in cfg["destinations"] if d not in KNOWN]
    if unknown:
        raise ValueError(f"unknown destinations {unknown}; known: {list(KNOWN)}")
    if cfg["privacy_status"] not in PRIVACY:
        raise ValueError(f"privacy_status must be one of {PRIVACY}")
    if cfg["dry_run"] is not True and cfg["dry_run"] is not False:
        raise ValueError("dry_run must be true or false")
    if cfg["publish_at"] is not None:
        publish_minute(cfg)   # raises on a bad value
        best = cfg["daily_best"]
        if isinstance(best, bool) or not isinstance(best, int) or best < 1:
            raise ValueError("daily_best must be a whole number, 1 or more")
    cfg["clips_dir"] = (ROOT / cfg["clips_dir"]).resolve()
    return cfg


def publish_minute(cfg: dict):
    """`publish_at` ("HH:MM", this computer's clock) as minutes after midnight,
    or None when clips are published as soon as they are ready."""
    at = cfg.get("publish_at")
    if at is None:
        return None
    try:
        h, m = (int(x) for x in str(at).split(":"))
    except ValueError:
        h = m = -1
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError('publish_at must be a quoted time like "21:00", or left out')
    return h * 60 + m


def daily_cap(cfg: dict, dest: str) -> int:
    """The owner's cap, never above the platform's API limit."""
    cap = int(cfg["max_uploads_per_day"])
    limit = (cfg.get(dest) or {}).get("api_daily_upload_limit")
    return max(0, min(cap, int(limit))) if limit is not None else max(0, cap)
