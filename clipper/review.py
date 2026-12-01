"""A local page to watch the clips and mark each one keep or drop.

`python -m clipper review` serves it on this computer only (127.0.0.1).
A label does two things:

- it changes what the publisher sees: drop sets the sidecar score to 0, keep
  sets it to 1, so your picks go out ahead of the model's;
- it is saved in `work/labels.json` with the score the clip had and what the
  picture check knew, so the labels can later be used to test the scorer.

A labelled clip is left alone by the daily picture check (`judge.py`).
"""
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import judge
from .output import list_clips, write_sidecar
from .util import OUT, WORK, log

LABELS = WORK / "labels.json"
CLIP_ID = re.compile(r"[A-Za-z0-9_]{1,120}")
SCORE = {"keep": 1.0, "drop": 0.0}
_lock = threading.Lock()      # the page can send two labels at once


def _labels() -> dict:
    try:
        d = json.loads(LABELS.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(labels: dict) -> None:
    LABELS.parent.mkdir(parents=True, exist_ok=True)
    tmp = LABELS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(labels, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, LABELS)


def _note(clip_id: str):
    try:
        return json.loads((judge.LOOKS / f"{clip_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _set_note(clip_id: str, note: dict) -> None:
    tmp = judge.LOOKS / f"{clip_id}.json.tmp"
    tmp.write_text(json.dumps(note), encoding="utf-8")
    os.replace(tmp, judge.LOOKS / f"{clip_id}.json")


def clips(out_dir: Path = None) -> list:
    """Every clip with its label and whether the picture check has seen it,
    newest first."""
    out_dir = Path(out_dir) if out_dir else OUT
    labels = _labels()
    found = []
    for c in list_clips(out_dir):
        cid = c.get("clip_id", "")
        if not CLIP_ID.fullmatch(str(cid)) or not (out_dir / f"{cid}.mp4").exists():
            continue
        lab, note = labels.get(cid), _note(cid)
        found.append({
            "clip_id": cid, "title": c.get("title", ""), "platform": c.get("platform", ""),
            "source_url": c.get("source_url", ""), "created_at": c.get("created_at", ""),
            "duration": c.get("duration", 0), "transcript": c.get("transcript", ""),
            "score": lab["score_before"] if lab else c.get("score", 0),
            "label": lab["label"] if lab else None,
            "action": bool(note and note.get("action")),
            "unseen": bool(note and not note.get("held") and not lab),
        })
    return found[::-1]


def label(clip_id: str, what: str, out_dir: Path = None) -> dict:
    """Mark a clip 'keep' or 'drop', or 'undo' a label. Returns
    {'clip_id', 'label', 'score'}; raises ValueError on a bad request."""
    with _lock:
        return _label(clip_id, what, out_dir)


def _label(clip_id: str, what: str, out_dir: Path = None) -> dict:
    out_dir = Path(out_dir) if out_dir else OUT
    if not CLIP_ID.fullmatch(str(clip_id)) or what not in ("keep", "drop", "undo"):
        raise ValueError("bad request")
    try:
        side = json.loads((out_dir / f"{clip_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("no such clip") from None
    labels = _labels()
    old, note = labels.get(clip_id), _note(clip_id)
    if what == "undo":
        if not old:
            return {"clip_id": clip_id, "label": None, "score": side["score"]}
        score = old["score_before"]
        del labels[clip_id]
        if note and note.get("labelled"):
            # give the clip back to the picture check
            _set_note(clip_id, {k: v for k, v in note.items() if k not in ("held", "labelled")})
    else:
        score = SCORE[what]
        before = old["score_before"] if old else side["score"]
        if not old and note and note.get("held"):
            before = note.get("score_before", before)   # held back unseen by the judge
        labels[clip_id] = {
            "label": what, "score_before": before, "at": int(time.time()),
            "platform": side.get("platform"), "duration": side.get("duration"),
            "action": bool(note and note.get("action")),
            "s0": note.get("s0") if note else None, "s1": note.get("s1") if note else None,
        }
        if note and not note.get("held"):
            _set_note(clip_id, {**note, "held": True, "labelled": True})
    _save(labels)
    write_sidecar(out_dir, {**side, "score": round(float(score), 4)})
    return {"clip_id": clip_id, "label": None if what == "undo" else what, "score": score}


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Clip review</title>
<style>
:root { --bg:#f6f5f2; --panel:#fff; --ink:#1c1b19; --dim:#6d6a63; --line:#e3e0d9;
        --keep:#1f7a4d; --drop:#b3372f; --sel:#ece9e1; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#161513; --panel:#1f1e1b; --ink:#eceae4; --dim:#9a968c; --line:#33312c;
          --keep:#4fbf88; --drop:#e8766d; --sel:#2a2824; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink);
       font:15px/1.45 system-ui, "Segoe UI", sans-serif; }
header { display:flex; gap:16px; align-items:center; flex-wrap:wrap;
         padding:12px 20px; border-bottom:1px solid var(--line); }
h1 { font-size:16px; margin:0; font-weight:650; }
#count { color:var(--dim); font-variant-numeric:tabular-nums; }
.tabs { display:flex; gap:4px; margin-left:auto; }
.tabs button, .act button { font:inherit; color:inherit; background:none; cursor:pointer;
       border:1px solid var(--line); border-radius:6px; padding:6px 12px; }
.tabs button[aria-pressed=true] { background:var(--ink); color:var(--bg); border-color:var(--ink); }
main { display:grid; grid-template-columns:minmax(260px, 380px) 1fr; height:calc(100vh - 54px); }
#list { overflow-y:auto; border-right:1px solid var(--line); margin:0; padding:0; list-style:none; }
#list li { padding:10px 16px; border-bottom:1px solid var(--line); cursor:pointer; }
#list li[aria-selected=true] { background:var(--sel); }
#list .t { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
#list .m { color:var(--dim); font-size:13px; font-variant-numeric:tabular-nums; }
.tag { font-size:12px; font-weight:650; margin-left:6px; }
.tag.keep { color:var(--keep); } .tag.drop { color:var(--drop); }
#view { overflow-y:auto; padding:20px; display:grid; gap:20px; align-content:start;
        grid-template-columns:minmax(220px, 340px) minmax(0, 520px); }
video { width:100%; aspect-ratio:9/16; background:#000; border-radius:8px; }
h2 { font-size:18px; margin:0 0 6px; overflow-wrap:anywhere; }
.meta { color:var(--dim); font-size:13px; margin-bottom:14px; }
.act { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:16px; }
.act button { padding:10px 18px; font-weight:650; }
#keep { border-color:var(--keep); color:var(--keep); }
#drop { border-color:var(--drop); color:var(--drop); }
#keep[aria-pressed=true] { background:var(--keep); color:var(--panel); }
#drop[aria-pressed=true] { background:var(--drop); color:var(--panel); }
button:focus-visible, li:focus-visible { outline:2px solid var(--ink); outline-offset:2px; }
#words { color:var(--dim); overflow-wrap:anywhere; }
.keys { color:var(--dim); font-size:13px; margin-top:16px; }
kbd { border:1px solid var(--line); border-radius:4px; padding:0 5px; font:inherit; }
#empty { padding:40px 20px; color:var(--dim); }
@media (max-width: 760px) {
  main { grid-template-columns:1fr; height:auto; }
  #list { max-height:34vh; border-right:0; border-bottom:1px solid var(--line); }
  #view { grid-template-columns:1fr; } }
</style></head><body>
<header><h1>Clip review</h1><span id="count"></span>
<div class="tabs" role="group" aria-label="Which clips">
<button data-f="todo" aria-pressed="true">To review</button>
<button data-f="today" aria-pressed="false">Last 24 hours</button>
<button data-f="all" aria-pressed="false">All</button></div></header>
<main><ul id="list" role="listbox" aria-label="Clips"></ul>
<section id="view"><div id="empty">Nothing to review here.</div></section></main>
<script>
let all = [], filter = "todo", cur = null, busy = false;
const $ = s => document.querySelector(s);
const day = 24 * 3600 * 1000;
const fresh = c => Date.now() - Date.parse(c.created_at) < day;
function shown() {
  if (filter === "all") return all;
  if (filter === "today") return all.filter(fresh);
  return all.filter(c => fresh(c) && (!c.label || c.clip_id === cur))
            .sort((a, b) => b.score - a.score);
}
function meta(c) {
  const when = new Date(c.created_at).toLocaleString([], {day:"numeric", month:"short", hour:"2-digit", minute:"2-digit"});
  return `${c.platform} · ${c.duration.toFixed(1)} s · score ${c.score.toFixed(3)} · ${when}` +
         (c.action ? " · action" : "") + (c.unseen ? " · not looked at yet" : "");
}
function draw() {
  const rows = shown(), list = $("#list");
  list.textContent = "";
  for (const c of rows) {
    const li = document.createElement("li");
    li.setAttribute("role", "option"); li.tabIndex = 0;
    li.setAttribute("aria-selected", c.clip_id === cur);
    const t = document.createElement("div"); t.className = "t"; t.textContent = c.title;
    if (c.label) { const s = document.createElement("span"); s.className = "tag " + c.label;
                   s.textContent = c.label === "keep" ? "Keep" : "Drop"; t.append(s); }
    const m = document.createElement("div"); m.className = "m"; m.textContent = meta(c);
    li.append(t, m);
    li.onclick = () => open(c.clip_id);
    li.onkeydown = e => { if (e.key === "Enter") open(c.clip_id); };
    list.append(li);
  }
  const todo = all.filter(c => fresh(c) && !c.label).length;
  $("#count").textContent = `${todo} to review · ${all.filter(c => c.label === "keep").length} kept · ` +
                            `${all.filter(c => c.label === "drop").length} dropped`;
  if (!rows.some(c => c.clip_id === cur)) open(rows.length ? rows[0].clip_id : null);
}
function open(id) {
  cur = id;
  const c = all.find(x => x.clip_id === id), view = $("#view");
  if (!c) { view.innerHTML = '<div id="empty">Nothing to review here.</div>'; draw0(); return; }
  view.innerHTML = `<video controls autoplay playsinline></video><div><h2></h2><div class="meta"></div>
    <div class="act"><button id="keep">Keep</button><button id="drop">Drop</button>
    <button id="undo">Undo</button></div><div id="words"></div>
    <div class="keys"><kbd>K</kbd> keep · <kbd>D</kbd> drop · <kbd>U</kbd> undo ·
    <kbd>↑</kbd> <kbd>↓</kbd> move · <kbd>Space</kbd> play or pause</div></div>`;
  view.querySelector("video").src = "/clip/" + c.clip_id + ".mp4";
  view.querySelector("h2").textContent = c.title;
  view.querySelector(".meta").textContent = meta(c);
  $("#words").textContent = c.transcript;
  $("#keep").setAttribute("aria-pressed", c.label === "keep");
  $("#drop").setAttribute("aria-pressed", c.label === "drop");
  $("#undo").hidden = !c.label;
  $("#keep").onclick = () => mark("keep"); $("#drop").onclick = () => mark("drop");
  $("#undo").onclick = () => mark("undo");
  draw0();
}
function draw0() {
  const rows = shown();
  [...$("#list").children].forEach((li, i) => {
    li.setAttribute("aria-selected", rows[i] && rows[i].clip_id === cur);
    if (rows[i] && rows[i].clip_id === cur) li.scrollIntoView({block: "nearest"});
  });
}
async function mark(what) {
  const c = all.find(x => x.clip_id === cur);
  if (!c || busy) return;           // one label at a time: a fast second key
  busy = true;                      // would land on the same clip
  let r;
  try {
    r = await fetch("/api/label", {method: "POST", headers: {"Content-Type": "application/json"},
                                   body: JSON.stringify({clip_id: c.clip_id, label: what})});
  } catch (e) { r = null; }
  busy = false;
  if (!r || !r.ok) { alert("Could not save: " + (r ? await r.text() : "the review page is not running")); return; }
  const before = shown().map(x => x.clip_id), at = before.indexOf(c.clip_id);
  c.label = (await r.json()).label; c.unseen = false;
  if (what !== "undo" && filter === "todo") {
    const next = before[at + 1] || before[at - 1] || null;
    cur = null; draw(); open(next);
  } else { draw(); open(c.clip_id); }
}
function move(d) {
  const rows = shown(), i = rows.findIndex(c => c.clip_id === cur);
  const n = rows[Math.max(0, Math.min(rows.length - 1, i + d))];
  if (n) open(n.clip_id);
}
document.querySelectorAll(".tabs button").forEach(b => b.onclick = () => {
  filter = b.dataset.f;
  document.querySelectorAll(".tabs button").forEach(x => x.setAttribute("aria-pressed", x === b));
  draw();
});
document.addEventListener("keydown", e => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const k = e.key.toLowerCase();
  if (k === "k") mark("keep"); else if (k === "d") mark("drop"); else if (k === "u") mark("undo");
  else if (k === "arrowdown") { e.preventDefault(); move(1); }
  else if (k === "arrowup") { e.preventDefault(); move(-1); }
  else if (k === " " && e.target.tagName !== "BUTTON" && e.target.tagName !== "VIDEO") {
    e.preventDefault(); const v = $("video"); if (v) v.paused ? v.play() : v.pause(); }
});
fetch("/api/clips").then(r => r.json()).then(d => { all = d; draw(); });
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    out_dir = OUT
    server_version = "clipper-review"

    def log_message(self, *args):       # keep the console quiet
        pass

    def _local(self) -> bool:
        """Only this computer's own browser, on this page's own address."""
        port = self.server.server_address[1]
        ok = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in ok and (origin is None or urlparse(origin).netloc in ok)

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        if not self._local():
            return self._send(403, b"forbidden", "text/plain")
        path = urlparse(self.path).path
        if path == "/":
            return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/api/clips":
            return self._json(200, clips(self.out_dir))
        m = re.fullmatch(r"/clip/([A-Za-z0-9_]{1,120})\.mp4", path)
        if m:
            return self._video(Path(self.out_dir) / f"{m.group(1)}.mp4")
        self._send(404, b"not found", "text/plain")

    def _video(self, f: Path) -> None:
        try:
            size = f.stat().st_size
        except OSError:
            return self._send(404, b"not found", "text/plain")
        start, end, code = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(f, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(1 << 16, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except OSError:
            pass                        # the browser stopped the download

    def do_POST(self):
        if not self._local():
            return self._send(403, b"forbidden", "text/plain")
        if urlparse(self.path).path != "/api/label":
            return self._send(404, b"not found", "text/plain")
        if "application/json" not in self.headers.get("Content-Type", ""):
            return self._send(415, b"send JSON", "text/plain")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 4096:
                raise ValueError("bad request")
            data = json.loads(self.rfile.read(n))
            res = label(data["clip_id"], data["label"], self.out_dir)
        except (ValueError, KeyError, TypeError) as e:
            return self._send(400, str(e).encode("utf-8")[:200] or b"bad request", "text/plain")
        except OSError:
            return self._send(500, b"could not write the label", "text/plain")
        log(f"review: {res['clip_id']} {res['label'] or 'label removed'}")
        self._json(200, res)


def serve(port: int = 8765, out_dir: Path = None) -> ThreadingHTTPServer:
    handler = type("Handler", (Handler,), {"out_dir": Path(out_dir) if out_dir else OUT})
    return ThreadingHTTPServer(("127.0.0.1", int(port)), handler)
