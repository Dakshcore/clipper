"""The slow picture check, run once a day instead of on every segment.

With `vision_when: judge` a clip is rendered without waiting for the vision
model (a look took 31 to 34 s on the CPU and put three streams behind live).
`remember()` keeps the picture the model would have seen and what is needed
to work out the score again. `judge()` runs shortly before the publisher's
time: it looks at the best waiting clips, best first, and rewrites each
sidecar score. Once `judge_keep` clips have passed, the clips nobody looked
at are held back (score 0), so an unseen clip never goes out ahead of a seen
one. Between `judge_at` and `publish_at` the clipper looks live again, since
a clip made then would miss the judge.
"""
import json
import os
import time
from pathlib import Path

from . import vision
from .output import write_sidecar
from .util import OUT, WORK, log

LOOKS = WORK / "looks"


def minute(text):
    """"20:15" -> minutes after midnight, or None."""
    try:
        h, m = str(text).split(":")
        h, m = int(h), int(m)
    except ValueError:
        return None
    return h * 60 + m if 0 <= h < 24 and 0 <= m < 60 else None


def in_window(cfg: dict, now: float = None) -> bool:
    """True from judge_at up to publish_at (this computer's clock)."""
    a, b = minute(cfg.get("judge_at")), minute(cfg.get("publish_at"))
    if a is None or b is None:
        return False
    t = time.localtime(now if now is not None else time.time())
    n = t.tm_hour * 60 + t.tm_min
    return a <= n < b if a <= b else (n >= a or n < b)


def deferred(cfg: dict, now: float = None) -> bool:
    """True when clips are made now and looked at later by `judge()`."""
    return (bool(cfg.get("vision")) and cfg.get("vision_when") == "judge"
            and minute(cfg.get("judge_at")) is not None
            and minute(cfg.get("publish_at")) is not None
            and not in_window(cfg, now))


def remember(clip_id: str, sheet, s0: float, s1: float, action: bool, frame=None) -> None:
    """Keep the picture and the two ends of the score for the judge:
    s0 is the score with visual 0, s1 with visual 10. `frame` is the large
    end frame for the banner question."""
    LOOKS.mkdir(parents=True, exist_ok=True)
    if sheet:
        (LOOKS / f"{clip_id}.jpg").write_bytes(sheet)
    if frame:
        (LOOKS / f"{clip_id}.end.jpg").write_bytes(frame)
    tmp = LOOKS / f"{clip_id}.json.tmp"
    tmp.write_text(json.dumps({"clip_id": clip_id, "s0": round(float(s0), 4),
                               "s1": round(float(s1), 4), "action": bool(action)}),
                   encoding="utf-8")
    os.replace(tmp, LOOKS / f"{clip_id}.json")


def _forget(clip_id: str) -> None:
    for ext in ("json", "jpg", "end.jpg"):
        (LOOKS / f"{clip_id}.{ext}").unlink(missing_ok=True)


def waiting(out_dir: Path = None) -> list:
    """[(note, sidecar)] of clips not looked at yet, best score first. Notes
    of clips that are gone are removed."""
    out_dir = Path(out_dir) if out_dir else OUT
    found = []
    for f in sorted(LOOKS.glob("*.json")) if LOOKS.exists() else []:
        try:
            note = json.loads(f.read_text(encoding="utf-8"))
            side = json.loads((out_dir / f.name).read_text(encoding="utf-8"))
            float(note["s0"]), float(note["s1"]), float(side["score"])
        except (OSError, ValueError, KeyError, TypeError):
            if not (out_dir / f.name).exists():
                _forget(f.stem)
            continue
        if not note.get("held"):
            found.append((note, side))
    return sorted(found, key=lambda x: -x[1]["score"])


def new_score(note: dict, seen: dict, low: float) -> float:
    """The clip's score now that the picture was seen. 0 = nothing to watch."""
    visual = float(seen["visual"])
    if note.get("action") and not seen.get("event"):
        visual = 0.0                   # motion alone is not a moment
    if visual < low:
        return 0.0
    v = visual / 10.0
    return max(0.0, min(1.0, note["s0"] + (note["s1"] - note["s0"]) * v))


def _banner(cid: str, seen: dict, cfg: dict, used: float) -> dict:
    """`seen`, with a game banner counted as an event. The banner question is
    only asked when it can change the answer (gameplay, no event seen) and
    while the judge has used less than half its time."""
    if (not cfg.get("game_banners") or seen.get("dead") or seen.get("event")
            or not seen.get("game") or seen.get("topic") is False):
        return seen
    a, b = minute(cfg.get("judge_at")), minute(cfg.get("publish_at"))
    if a is None or b is None or used > ((b - a) % 1440) * 60 / 2:
        return seen
    try:
        frame = (LOOKS / f"{cid}.end.jpg").read_bytes()
    except OSError:
        return seen
    text = vision.banner(frame, cfg)
    if not text:
        return seen
    seen = {**seen, "event": True, "banner": text}
    return {**seen, "visual": vision.rating(seen)}


def judge(cfg: dict, out_dir: Path = None, stop=None) -> dict:
    """Look at the waiting clips, best first, and rewrite their scores.
    Returns {'looked', 'passed', 'dropped', 'held', 'left'}."""
    out_dir = Path(out_dir) if out_dir else OUT
    todo = waiting(out_dir)
    keep = int(cfg.get("judge_keep", 10))
    limit = int(cfg.get("judge_max_looks", 40))
    ok = float(cfg.get("judge_pass_score") or cfg["min_score"])
    low = float(cfg.get("vision_min", 3))
    res = {"looked": 0, "passed": 0, "dropped": 0, "held": 0, "left": 0}
    if not todo:
        return res
    if not vision.enabled(cfg):
        log(f"judge: the vision model is not available; {len(todo)} clip(s) keep their score")
        res["left"] = len(todo)
        return res
    log(f"judge: {len(todo)} clip(s) waiting; looking at up to {limit}, best first, "
        f"until {keep} pass")
    t0, tried, rest = time.time(), 0, []
    for note, side in todo:
        if res["passed"] >= keep or tried >= limit or (stop is not None and stop.is_set()):
            rest.append((note, side))
            continue
        cid = note["clip_id"]
        try:
            sheet = (LOOKS / f"{cid}.jpg").read_bytes()
        except OSError:
            sheet = None
        tried += 1
        seen = vision.look_sheet(sheet, cfg) if sheet else None
        if seen is None:
            rest.append((note, side))      # could not be seen: treated as unseen
            continue
        res["looked"] += 1
        seen = _banner(cid, seen, cfg, time.time() - t0)
        new = new_score(note, seen, low)
        write_sidecar(out_dir, {**side, "score": round(new, 4)})
        _forget(cid)
        res["passed" if new >= ok else "dropped"] += 1
        yes = " ".join(k for k, v in seen.items() if v is True) or "none"
        log(f"judge: {cid} visual {seen['visual']:.1f}/10 (yes: {yes}), "
            f"score {side['score']:.3f} -> {new:.3f}"
            f"{' (dropped, nothing to watch)' if new == 0.0 else ''}: {seen['screen']}"
            + (f" [banner: {seen['banner']}]" if seen.get("banner") else ""))
    for note, side in rest:
        # an action clip is never published unseen; the others are held back
        # only when enough seen clips passed to fill the day
        if note.get("action") or res["passed"] >= keep:
            write_sidecar(out_dir, {**side, "score": 0.0})
            tmp = LOOKS / f"{note['clip_id']}.json.tmp"
            tmp.write_text(json.dumps({**note, "held": True, "score_before": side["score"]}),
                           encoding="utf-8")
            os.replace(tmp, LOOKS / f"{note['clip_id']}.json")
            for ext in ("jpg", "end.jpg"):
                (LOOKS / f"{note['clip_id']}.{ext}").unlink(missing_ok=True)
            res["held"] += 1
        else:
            res["left"] += 1
    log(f"judge: looked at {res['looked']} in {time.time() - t0:.0f}s: {res['passed']} passed, "
        f"{res['dropped']} dropped, {res['held']} held back unseen, "
        f"{res['left']} left with their score")
    return res
