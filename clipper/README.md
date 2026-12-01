# clipper

Turns your own videos and live streams (YouTube, Twitch, Kick) into vertical
short clips with burned-in captions. Personal use. Sources are limited to the
URLs in `config.yaml`, which is meant for channels you run or have permission
to clip.

No web UI, no database, no accounts, no uploading. Uploading is a separate
project (`publisher/`) that only reads `clipper/out/`.

## Commands

Run from the repo root.

```
clipper/.venv/Scripts/python -m clipper video <url>      # clip a finished video (URL must be in config.yaml)
clipper/.venv/Scripts/python -m clipper watch            # poll the channels in config.yaml, clip while live
clipper/.venv/Scripts/python -m clipper watch --minutes 5
clipper/.venv/Scripts/python -m clipper list             # list clips in clipper/out
clipper/.venv/Scripts/python -m clipper review           # local page to mark clips keep or drop
clipper/.venv/Scripts/python -m clipper --config other.yaml video <url>
clipper/.venv/Scripts/python -m pytest clipper/tests -q
```

Setup from scratch: `python -m venv clipper/.venv`, then
`clipper/.venv/Scripts/python -m pip install -r clipper/requirements.txt`.
ffmpeg must be on PATH. The two `nvidia-*` packages are only needed for GPU
transcription; without a CUDA GPU the clipper falls back to CPU.

No API key is needed by default. The text rating uses a local model served
by Ollama (`llm_backend: local`). Install Ollama, then run
`ollama pull llama3.2`. If Ollama or the model is not there, the clipper
falls back to a built-in text heuristic and says so in its log.

To use Claude instead, set `llm_backend: claude`, copy `.env.example` to
`.env` (git-ignored) and set `ANTHROPIC_API_KEY`.

## Pipeline

1. **Ingest** (`ingest.py`). A video URL is downloaded with yt-dlp. A channel
   URL is polled every `poll_seconds`; when live it is recorded with
   streamlink (yt-dlp as fallback) into rolling `segment_seconds` segments in
   `clipper/work/<source>/<session>/`.
2. **Find moments** (`transcribe.py`, `moments.py`, `signals.py`, `chat.py`,
   `scoring.py`, `llm.py`). faster-whisper gives word timestamps. Every
   15-60 s window that starts and ends on a sentence boundary is scored from
   loudness spikes, chat rate (when chat is readable) and a text rating.
   Live streams are processed as each segment closes, over a two-segment
   sliding window.
3. **Edit** (`edit.py`). ffmpeg cuts the window, removes pauses longer than
   `dead_air_seconds`, reframes to 1080x1920, burns word-by-word captions and
   normalises to `loudness_lufs` (two-pass loudnorm).
   Layouts: `stack` (facecam over gameplay) when a small, off-centre, steady
   face is found or `facecam_region` is set; `face` (crop follows the
   speaker) when a face is found; `center` otherwise.
   Caption styles: `group` (three words, spoken word highlighted) or `word`
   (one word at a time).
4. **Output** (`output.py`). `clipper/out/<clip_id>.mp4` and
   `clipper/out/<clip_id>.json`. The JSON is written last, so a JSON file
   always has a finished video next to it.

Disk cap: raw files in `clipper/work/` that are recorded as processed are
deleted once older than `raw_retention_hours` (default 2), and, when `work/`
is over `raw_max_gb` (default 20), the oldest processed ones go first.
Unprocessed and open segments are never deleted. Nothing outside
`clipper/work/` is ever deleted.

## Sidecar schema (version 1)

`clipper/out/<clip_id>.json`. Stable: fields are not renamed or removed
without raising `schema_version`. Exactly these fields are present.

| Field | Type | Notes |
|---|---|---|
| `schema_version` | int | `1` |
| `clip_id` | string | `<platform>_<source tail>_<start seconds, 6 digits>_<6 hex>`; also the file stem |
| `video_file` | string | `<clip_id>.mp4`, in the same folder |
| `created_at` | string | UTC, `YYYY-MM-DDTHH:MM:SSZ` |
| `duration` | number | seconds of the rendered clip, from ffprobe |
| `source_url` | string | the URL from `config.yaml` |
| `platform` | string | `youtube`, `twitch` or `kick` |
| `start_time` | number | seconds from the start of the video, or of the recording session for live |
| `end_time` | number | same clock as `start_time`; greater than it |
| `score` | number | 0 to 1 |
| `transcript` | string | words spoken in the clip |
| `title` | string | 1 to 80 characters |
| `description` | string | |
| `hashtags` | list of strings | 3 to 5, each starting with `#` |

`duration` can be shorter than `end_time - start_time` because dead air is cut.

Example (a real clip from the live test):

```json
{
  "schema_version": 1,
  "clip_id": "kick_sam_000160_d85231",
  "video_file": "kick_sam_000160_d85231.mp4",
  "created_at": "2026-11-17T14:43:17Z",
  "duration": 15.1,
  "source_url": "https://kick.com/sam",
  "platform": "kick",
  "start_time": 160.17,
  "end_time": 179.01,
  "score": 0.7576,
  "transcript": "...",
  "title": "...",
  "description": "...",
  "hashtags": ["#shorts", "#kick", "#clips"]
}
```

`output.py:validate_sidecar(d)` returns a list of problems (empty when valid).

## Swapping the scorer

The moment score comes from one function:

```python
def score_window(window: Window, signals: Signals) -> float  # 0..1
```

- `window` (`moments.py:Window`): `start`, `end`, `text`, `words`.
- `signals` (`scoring.py:Signals`): `loudness` (0..1), `chat_rate` (0..1 or
  `None` when chat is not readable), `llm_model` (model id, or `None` for
  windows that should not call the LLM), `weights`.

To replace it, write your own function with that signature and set
`scorer: your_module:your_function` in `config.yaml`.

The built-in scorer asks an LLM for hook strength, standalone-ness, a title,
a description and hashtags, for the best `llm_max_candidates` windows only.
`llm_backend` in `config.yaml` picks the model:

| `llm_backend` | What runs | Needs |
|---|---|---|
| `local` (default) | `local_model` (default `llama3.2`) through Ollama at `ollama_url` | Ollama running, model pulled. No key, no network. |
| `claude` | `llm_model` (default `claude-sonnet-5-5`) through the official `anthropic` SDK | `ANTHROPIC_API_KEY` |
| `venice` | `venice_model` (default `zai-org-glm-5`) through the OpenAI-compatible Venice API, standard library only | `VENICE_API_KEY` |
| `none` | text heuristic only | nothing |

With `llm_backend: venice` and `llm_pick_moments: true` (the default), the
model does not rate fixed windows. It gets the whole transcript in one call,
as numbered sentences with times, and returns the moments it would clip as
sentence ranges, each with scores, title, description and hashtags
(`llm.py:pick_moments`). A moment longer than `max_clip_seconds` is cut back
and one shorter than `min_clip_seconds` is extended to whole sentences
(`moments.py:windows_from_picks`); adjusted moments are rated again on their
final text. Loudness and chat still count in the final score. If the call
fails, the reply is not valid JSON, or the transcript is over 400,000
characters, the run falls back to rating the best `llm_max_candidates`
windows one by one.

The local backend sends one `POST /api/chat` per window with a JSON schema as
`format`, temperature 0, and `think: false` (dropped for models that reject
it). It uses only the Python standard library. Small models get an extra
scoring guide in the prompt (`llm.py:LOCAL_GUIDE`), because without it
`llama3.2` gave hook 8 to every sample. Any model from `ollama list` can be
set as `local_model`.

The Claude request opts in to server-side refusal fallbacks; if the installed
SDK rejects that option it sends a plain request.

## Discovery: the biggest live streams in a category

Set `discover_category` in `config.yaml` (for example `Just Chatting`) and
`watch` also finds and clips the biggest live streams in that category on
Twitch and Kick (`discover.py`).

- At start and every `discover_rescan_minutes` (default 30) it asks each
  platform for its live streams in the category, merges both lists and keeps
  the `discover_top` (default 10) with the most viewers.
- Streams new to the list are started. Streams that dropped out are stopped.
  Streams still on the list keep recording without a restart. Channels in
  `sources` are never stopped.
- If no platform can be read, the current channels are kept.
- Both use the official API with an app token. Twitch: `GET /helix/games`,
  then `GET /helix/streams`. Kick: `GET /public/v1/categories`, then
  `GET /public/v1/livestreams` with `sort=viewer_count`. The Kick category
  name must match exactly; the log lists the closest names if it does not.
- Keys go in `clipper/.env`: `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET`,
  `KICK_CLIENT_ID`, `KICK_CLIENT_SECRET`. A platform without keys is skipped.

Channels found this way are not checked for permission. Clipping and
re-uploading someone else's stream is the owner's decision and risk.

Load: one transcription or render runs at a time, so ten streams cannot all
be processed in full. With `live_skip_when_behind: true` (the default), a
stream that has several segments waiting processes only the busiest one, by
chat messages first, then loudness spike, and skips the rest.

Verified on 2026-11-21: `pytest clipper/tests -q`, 55 passed, with fake
servers for both platforms. With `discover_category` set and no keys, `watch`
logged both platforms as skipped and kept running.

Live run on 2026-11-21 with real keys, `discover_category: Just Chatting`,
`watch --minutes 6`:

- Both APIs answered: 10 live streams each. The merged top 10 was 7 Kick and
  3 Twitch channels, 21,367 down to 4,092 viewers. All 10 were started.
- 4 clips were made (3 Twitch, 1 Kick), 21.7 s to 29.3 s, scores 0.460 to 0.560.
- Kick returned HTTP 403 to Python's default user agent. `discover.py` now
  sends `clipper-discovery/1.0`.
- 5 of the 7 Kick streams wrote data to `seg_00000.ts` but never closed a
  segment in 6 minutes, so nothing from them was processed. Fixed later that
  day, see "Kick fixes" below.
- Kick chat failed on all 7 Kick streams (`JSONDecodeError`). Twitch chat was
  readable on all 3. Fixed later that day, see "Kick fixes" below.
- Lag behind live at each processing step ran from 54 s to 263 s.
- The "several segments waiting" skip never triggered in this run.

Not verified: a rescan after 30 minutes on real streams (the run was 6
minutes), and a run long enough for the lag to settle.

### Kick fixes (2026-11-21)

Chat. The cause was not the channel API reply. The Pusher app key in the code
was out of date: Pusher answered error 4001 ("App key not in this cluster"),
closed the socket, and the empty frame raised `JSONDecodeError`. Kick's site
now asks `web.kick.com/api/v1/realtime/channels/<id>/chat/connection` for the
key and cluster, so `chat.py` does the same at the start of each session and
keeps no key in the code. This is Kick's own web endpoint, not the documented
public API, so it can change again. A Pusher error is now logged as such.
Checked on one live channel: readable, 8 messages in 30 s.

Recording. Each Kick stream alone recorded at live speed (48.2 MB in 45 s with
streamlink). Seven at once at `best` (1080p60) got 3 to 8 MB each in 40 s, and
the same seven at 720p got 8 to 17 MB. The cause of the slowdown (this
connection or Kick's servers) was not measured. Two changes:

- `live_quality` in `config.yaml` sets the recorded quality. The code default
  is 720p; `config.yaml` is set to 480p.
- The recorder waits 90 s (was 30 s) for streamlink's first data before it
  falls back to yt-dlp.

`watch` also logs once per stream when a recording has closed fewer than half
the segments that live speed would give.

Two 6 minute runs of the top 10 `Just Chatting` streams after the fix:

| | 720p | 480p |
|---|---|---|
| Streams (Kick, Twitch) | 5, 5 | 6, 4 |
| Recorded with streamlink, no fallback | 10 of 10 | 10 of 10 |
| Chat readable | 10 of 10 | 10 of 10 |
| Segments closed per Kick stream | 1 to 4 | 5 to 7 |
| Segments closed per Twitch stream | 1 to 3 | 1 to 7 |
| Clips made | 4 | 10 |

At 720p no stream closed more than 4 segments in the 6 minutes (live speed is about 6). At 480p all 6 Kick streams kept
up; two Twitch streams closed only 1 and 2. One Twitch stream wrote
382 MB in the run, which suggests it had no 480p stream and was recorded at
its best quality instead (not checked). Logs: `work/discover-live2.log`, `work/discover-live3.log`.

Not verified: how 480p clips look next to 1080p ones, a 30 minute rescan, and
a long run. Two Twitch streams falling behind at 480p is not fixed.

### Why recordings fall behind (measured 2026-11-21, partly fixed)

The connection is not the cause. Two 6 minute runs of the top 5 `Just
Chatting` streams at 720p, about half an hour apart, on different channels:

| | `watch` (recording, chat and processing) | recording only |
|---|---|---|
| Segments per stream after 6 minutes | 1 to 2 processed | 5 closed, all 5 streams |
| streamlink and ffmpeg errors | not kept | none (ffmpeg log empty) |

So five 720p streams record at live speed when nothing else runs. The
recorders fall behind when transcription and rendering run on the same
machine. Which part starves them (CPU, disk) was not measured. Logs:
`work/discover-live4.log`, `work/diag-720-5.log`, `work/diag-720-5/`.

Priority change (same day): streamlink and ffmpeg now start above normal
priority and the `watch` process drops itself below normal (Windows only).
A third 6 minute run, again top 5 at 720p on other channels
(`work/discover-live5.log`):

- 180 s in, each stream had 1 to 2 segments closed. The run before the
  change had 0 to 1.
- No stream logged "recording is slower than live". All 5 did before.
- Recording still slows while clips are processed: one 60 s segment took up
  to 132 s to write. After processing ended, segments were written in 31 to
  39 s, so the recorder caught up. The times in `segments.csv` have no gaps.

So the change helps but does not make five 720p streams keep live speed
during processing. Whether a long run keeps catching up was not tested.

Also found in review that day (all but the 480p item fixed later, see "Review fixes
(2026-11-21)"): a rescan where one platform
fails stops that platform's recordings; chat collectors do not reconnect;
the chat clock starts up to 90 s before the first video frame; channels with
no 480p stream record at best quality; the disk cap is by age, not size; the
"segment closed" log line is printed when processing starts, not when the
segment closes.

## Chat

- Twitch: anonymous IRC read. No login.
- YouTube: yt-dlp live chat download. No login.
- Kick: public channel API plus the public Pusher websocket. No login.

When chat cannot be read, `chat_rate` is `None` and its weight is shared
among the other signals.

## Verified on 2026-11-17

Machine: Windows 11, Python 3.13, ffmpeg 9.0.2, RTX 3060. No
`ANTHROPIC_API_KEY` was set, so all text scoring below used the heuristic.

**`video`** on `https://www.youtube.com/watch?v=EJXTZ5jpSmk` (93.2 s source):
2 clips. ffprobe:

| Clip | Resolution | Duration | Size |
|---|---|---|---|
| `youtube_EJXTZ5jpSmk_000005_bd6a41.mp4` | 1080x1920 | 53.50 s | 18,727,990 bytes |
| `youtube_EJXTZ5jpSmk_000061_5e7048.mp4` | 1080x1920 | 25.30 s | 10,790,520 bytes |

Layout `center`. A 20.4 s sample measured -14.2 LUFS integrated. Both caption
styles were rendered and checked by eye
(`work/youtube-watch-v-ejxtz5jpsmk/sample_group.mp4`, `sample_word.mp4`).

**Unit tests**: `pytest clipper/tests -q` gives 19 passed (scoring function
and sidecar schema).

**`watch`**, three channels live at test time, 5.5 minutes
(`work/live-test.log`):

| Platform | Channel | Recording | Chat | Clips | Lag behind live |
|---|---|---|---|---|---|
| YouTube | `@SkyNews` | tested: 5 segments of 60 s | readable (85 messages) | 0 | under 3 s |
| Twitch | `nickmercs` | tested: 5 segments of 60 s | readable (502 messages) | 5, layout `face` | 23 to 44 s |
| Kick | `sam` | tested: 5 segments of 59 to 61 s | not readable | 4 (3 `face`, 1 `center`) | 5 to 31 s |

- YouTube made no clip because the Sky News stream was showing a silent
  "This live stream will resume shortly" slate (audio mean -74.0 dB, 0 words).
  A second 3.3-minute YouTube run on `@aljazeeraenglish`
  (`work/live-test2.log`) recorded 3 segments, read chat (84 messages) and
  made 1 clip: `youtube_aljazeeraenglish_000018_568c29.mp4`, 1080x1920,
  21.1 s, 6,436,835 bytes, layout `face`, 2 to 10 s behind live.
- Kick chat failed at start with `JSONDecodeError`. Kick clips were scored
  without chat. Fixed on 2026-11-21, see "Kick fixes" above.
- Four of the nine live clips came out shorter than 15 s (6.6 to 11.8 s)
  because dead-air trimming ran after the window was chosen. `pipeline.py`
  now drops windows that would fall under `min_clip_seconds` after trimming.
  The second YouTube run used the fix and its one clip was 21.1 s. The fix
  has not been rerun on Twitch or Kick.

## Local model, verified on 2026-11-18

Ollama 0.40.17-rc0, RTX 3060 Laptop GPU (6 GB), no `ANTHROPIC_API_KEY` set.

Three sample transcripts (a strong hook, filler, a clear explainer), scored
as hook / standalone, with seconds per call (first call includes model load):

| Model | Strong hook | Filler | Explainer | Seconds |
|---|---|---|---|---|
| `llama3.2` | 9 / 8 | 0 / 0 | 8 / 6 | 6.7, 2.5, 2.6 |
| `huihui_ai/qwen3.5-abliterated:4b` | 8 / 6 | 2 / 3 | 2 / 3 | 9.5, 3.2, 3.4 |
| `huihui_ai/qwen3-abliterated:8b-v2` | 8 / 9 | 2 / 2 | 7 / 8 | 12.9, 5.0, 5.1 |

All nine replies were valid JSON. `llama3.2` is the default: fastest, and it
fits on the GPU next to whisper. The 8b model ran 27% on CPU.

**`video`** on `https://www.youtube.com/watch?v=EJXTZ5jpSmk` with
`llm_backend: local`, `local_model: llama3.2`: log line
`text scored by local model llama3.2`, 31 candidate windows, 2 clips, whole
run 1 min 57 s.

| Clip | Resolution | Duration | Size | Score | Title from the model |
|---|---|---|---|---|---|
| `youtube_EJXTZ5jpSmk_000032_166eb6.mp4` | 1080x1920 | 53.10 s | 20,484,114 bytes | 0.5927 | Supermassive Black Holes |
| `youtube_EJXTZ5jpSmk_000005_25fd64.mp4` | 1080x1920 | 20.40 s | 7,443,143 bytes | 0.5581 | Black Holes |

**Unit tests**: `pytest clipper/tests -q` gives 28 passed. The 9 new ones
(`tests/test_llm_local.py`) cover reply parsing, backend selection, rating
with no API key, fallback when Ollama is unreachable or the model is missing,
and the retry without `think`. They use a fake server.

**`watch`** on `https://www.youtube.com/@aljazeeraenglish`, 4 minutes,
`llm_backend: local` (`work/live-test3.log`): log line
`text scored by local model llama3.2`, 3 segments (65 s, 60 s, 60 s), chat
readable (89 messages), 1 clip:
`youtube_aljazeeraenglish_000000_a67b7f.mp4`, 1080x1920, 29.40 s,
14,673,149 bytes, layout `face`, score 0.6299, title from the model
"Dirty Water in Camp". The sidecar passes `validate_sidecar`.
llama3.2 ran 100% on the GPU next to whisper (5,633 MiB of 6,144 MiB used).

Lag behind live was 68 to 86 s. The 2026-11-17 heuristic run on the same
channel was 2 to 10 s behind. This lag figure is not a clean measurement:
right after the run, another Python process on the machine (not the
clipper) held the GPU at 100% with about 4.9 GB in use. Timed on a recorded
60 s segment under that load, transcription alone took 22 to 26 s with no
local model loaded, and llama3.2 calls took 4.3 to 6.4 s each (2.5 s in the
earlier sample test). The lag needs a rerun on an idle GPU.

Not verified for the local backend: `watch` on Twitch or Kick, and how well
the scores match what performs as a short. Three samples is a sanity
check, not an evaluation.

## Venice backend, verified on 2026-11-20

`pytest clipper/tests -q`: 43 passed. The Venice tests use a fake server.

Live runs of `python -m clipper video` on
`https://www.youtube.com/watch?v=EJXTZ5jpSmk` (93.2 s, 221 words, 31
candidate windows), `venice_model: zai-org-glm-5`:

- One-by-one rating (`work/venice-run.log`): 2 picked, best score 0.658.
  Clips of 38.4 s (score 0.658) and 20.9 s (score 0.495).
- Whole-transcript picking (`work/picks-run.log`): log line `3 moments
  chosen by the model from the whole transcript`, 3 picked, best score
  0.627. Two new clips were rendered: 32.2 s (score 0.616) and 26.8 s
  (score 0.593). The third pick already existed in `out/` and was skipped.

Not verified for Venice: `watch` on a live stream, a transcript long enough
to hit the 400,000 character limit, and whether whole-transcript picks
perform better as shorts. One 93 s video is a sanity check, not an
evaluation.

## Not verified

- The Claude backend. No API key was set, so the Claude call and the
  refusal-fallback option have never run.
- The `stack` layout (facecam over gameplay). No test source triggered it.
- The 2-hour disk cleanup deleting real files. Nothing was old enough.

## Verified later on 2026-11-21

- Kick chat: readable on a live channel (8 messages in 30 s), and chat was readable on all 10 streams (Kick and Twitch) in the
  two 6 minute runs after the key fix, see "Kick fixes".
- yt-dlp recording fallback: in `work/discover-live.log` streamlink produced no
  data on 6 Kick channels and the log shows `recording with yt-dlp` for each;
  for `kick-odedsvr` the session folder `20261121-170209` holds `seg_00001.ts`.
  Whether every one of those six produced usable clips was not checked.

## Review fixes (2026-11-21)

Fixes for the defects listed under "Why recordings fall behind". Checked by
unit tests (`pytest clipper/tests -q`, 87 passed, `tests/test_review_fixes.py`)
and one 5 minute live run of the top 3 streams at 720p (`work/discover-live6.log`).

That run: segments closed every 46 to 70 s on all 3 streams, processing was
0 to 77 s behind live, no "slower than live" warning, chat readable on all 3,
2 clips made. After it ended every segment and `window.ts` was listed in
`processed.json`, and no streamlink or ffmpeg process from it was left.
`config.yaml` is therefore set to `live_quality: 720p`, `discover_top: 3`.
Four and five streams at 720p were not tested on this code.

Not seen live: a chat reconnect, a rescan with one platform down, the size
cap deleting files, the yt-dlp path, and a stream ending by itself.

1. A rescan no longer stops the running streams of a platform it could not
   read (`discover.top_streams(..., unread=set())`, `watch.plan_changes(..., unread)`).
2. `processed.json` is written to a temp file and swapped in with `os.replace`.
   `cleanup` ignores a corrupt or missing file, and a cleanup error is logged
   and never ends a recording.
3. Twitch and Kick chat reconnect with a 5 s to 60 s backoff until stopped.
   `readable` is false while disconnected. A reset during shutdown is not
   logged. YouTube chat is readable only after at least one message.
4. Chat times and the "behind live" figure start at the first data
   (`Recorder.origin()`, when the first `seg_*.ts` appears), not at process spawn.
5. `llm.rate` no longer caches a `None`.
6. `Recorder.stop()` runs `taskkill /PID <pid> /T /F` on Windows. `watch` stops the
   recorders of sessions still alive after the 180 s wait.
7. The segment that closes as a stream ends is processed once after the
   recorder exits, unless `watch` was stopped.
8. New `raw_max_gb` (default 20). Empty finished session folders are removed;
   the open segment left by a finished session is marked processed.
9. The log line now reads "processing segment X".

Not changed here: the "recording is slower than live" warning and transcript
caching. Quality fallback and simulcast dedupe were done later, see "Later
fixes". If the first data arrives after a
yt-dlp fallback, chat times already taken are shifted when `Recorder.origin()`
is first known; this path was not tested.

## Later fixes (2026-11-21)

`pytest clipper/tests -q`: 90 passed.

Measured first (`small` model, one 120 s window, two rounds): the whole window
took 37.3 s and 25.6 s. Transcription 8.9 and 6.7 s, the Venice pick call 17.1
and 9.1 s, the render 10.9 and 9.5 s, face sampling 1.5 and 1.4 s. Transcription
runs on the GPU (RTX 3060 Laptop, ctranslate2 sees 1 CUDA device; a 60 s
segment took 5.8 s, then 3.3 s). No log shows a fall back to CPU.

1. The LLM calls no longer hold the lock. `process_media(..., lock=LOCK)`
   holds it for transcription, loudness and the render only, so one stream
   waiting on Venice does not block the others.
2. Quality fallback. `stream_spec("480p")` now asks for 480p, then 360p, then
   the next heights up, and `best` last. Before, a channel without 480p got
   `best`. Unit tested; not seen live on a channel without that height.
3. Simulcasts. When the same channel name is live on Twitch and Kick, only the
   one with more viewers is recorded (`discover_skip_simulcast`, default true).
   The match is by name only. Unit tested; not seen live.
4. Token count. `watch` logs "LLM usage this run" when it ends.

Five streams at 720p still fall behind. A 6 minute run of the top 5 with the
lock change (`work/discover-live7.log`): 4 of 5 streams logged "recording is
slower than live" (1 segment closed in 180 to 182 s), and processing ended
172 to 270 s behind live on the four streams that got to a second window.
10 windows were processed and 6 clips made; the streams closed 2 to 4
segments each. No recorder process was left. So `discover_top: 3` stays. One
Kick chat drop (`Pusher error 4201`) and one Venice network error (the window
used the text heuristic) were logged in this run.

Not done: overlapping windows are still transcribed twice. That costs 6.7 to
8.9 s per 120 s window on the GPU, and a per-segment cache could split words
at the segment edge.

### Cost of the LLM

Venice lists `zai-org-glm-5` at $1 per 1M input tokens and $3.2 per 1M output
tokens (`https://api.venice.ai/api/v1/models?type=text`, read 2026-11-21). The
run above used 27 calls, 13024 input and 11035 output tokens: $0.048336 for
10 processed windows, $0.0048336 per window. At one window per stream per
minute that is an estimate of $0.29 per stream per hour. Tokens were not
counted before this change, so the total spent so far is only on the Venice
dashboard.

### Language filter (2026-11-21)

`discover_language: en` keeps only streams tagged with that language (sent to
Twitch and Kick as `language`, and checked again on each row). `config.yaml`
is set to `Grand Theft Auto VI` on Twitch and `Grand Theft Auto VI (GTA)` on
Kick, English. A live lookup returned 3 English Twitch streams; with no
language the top 10 held other languages too. No English Kick stream was in
the top 3, so the Kick filter was not seen to pick one. `pytest clipper/tests
-q`: 91 passed.

### YouTube in discovery, one stream per platform (2026-11-21)

- `discover_platforms` can list `youtube`. It needs no key: yt-dlp runs a
  YouTube search for live streams sorted by viewers, and the `youtube` entry
  of `discover_category` is the search phrase, not a category.
- YouTube gives no language for a live stream. When `discover_language` is
  set, the clipper listens to 20 s of each candidate and asks Whisper for the
  language, for at most 6 streams per scan. One stream was heard as `en` in
  one check and `pt` in the next, so this is not exact.
- `discover_per_platform: 1` takes at most one stream from each platform.
- Live lookup with the phrase `GTA 6`: all 6 streams checked were heard as
  pt, id, hi or vi, none English, and the scan took 207 s. With `GTA 6
  english` it returned one stream per platform (Twitch 40729 viewers, Kick
  9581, YouTube 144) in 54 s. Recording a discovered YouTube stream has not
  been run yet. `pytest clipper/tests -q`: 92 passed.

### Eyes: a vision check before clipping (2026-11-30)

Until now a moment was chosen from the transcript, loudness and chat only.
Nothing looked at the picture, so talk over a loading screen scored the same
as talk over a real event.

- `vision.py` takes six evenly spaced frames from a candidate moment, tiles
  them into one JPEG (3 x 2, each frame 360 px high) and sends it to
  `vision_model`. The model answers with what is on screen and a 0-10
  `visual` rating. It gets the picture only, not the transcript.
- The model runs on the same backend as the text model: Ollama on this
  machine (`llm_backend: local`) or Venice.
- A picture rated below `vision_min` (3) is never clipped. Otherwise the
  rating joins the score with `weights.visual` (0.40).
- Only candidates already at or above `min_score` are looked at, best first,
  at most `max_clips + vision_max_looks - 1` per run of `process_media`. A
  failed look leaves the old score.
- The log line starts with `eyes:` and gives the rating, the old and new
  score and what the model saw. The sidecar is unchanged.
- Venice error 402 (empty balance) now stops LLM calls for the rest of the
  run with a clear log line, like a rejected key does.

Setup used here: Ollama 0.40.19, `ollama pull qwen3.5:4b` (3.3 GB, vision)
and `ollama pull llama3.2` (2.0 GB, text). `config.yaml` now has
`llm_backend: local`, `vision: true`, `vision_model: qwen3.5:4b`,
`vision_max_looks: 1` and `vision_gpu: false`. The code default is still
`vision: false`.

`pytest clipper/tests -q`: 114 passed. 21 of them are in
`tests/test_vision.py`; they use fake Venice and Ollama servers, and one
builds a real contact sheet with ffmpeg.

What was measured on 2026-11-30 (RTX 3060 Laptop, 6 GB):

- Venice: every call, including the text model `zai-org-glm-5`, returned 402
  "Insufficient USD or Diem balance". The Venice route for the eyes has only
  been run against the fake server.
- `qwen3.5:4b` on the GPU: often failed with "CUDA error: an illegal memory
  access" while decoding the picture, or gave an empty reply. In one partial
  run, 15 of 54 clips got an answer. This is why `vision_gpu` is false.
- With the transcript in the prompt the model described the words, not the
  picture: it rated a black screen 8. So the transcript is no longer sent.
- `qwen3.5:4b` on the CPU, picture only: 8 of 8 test videos answered with
  valid JSON. Four made-up dead screens through `vision.look`: black 0,
  "Loading..." 0, "STARTING SOON" 0, one frozen real frame 3. Four real clips
  were rated 5 to 7. A look took 16.2 to 17.0 s on the real clips and 28 to
  57 s on the dead screens.
- `gemma4:e4b` (6.6 GB) was tried and removed: it rated most clips 5 and
  gave errors or empty replies on plain pictures.

Not verified:

- A full run of `process_media` with the local text model and the eyes
  together, and whether a look of about 17 s keeps up with live segments.
- The values 3 and 0.40 are guesses. A frozen frame got exactly 3, so it is
  not dropped.

Limits: candidates still come from speech, so action with nobody talking is
not found. The eyes rate how watchable the picture is, not whether it is on
topic.

### Eyes, second pass: cheap checks, action moments, yes/no questions (2026-12-01)

Three gaps from the first pass were closed.

- Dead pictures without a model. `signals.gray_frames` reads the file once at
  2 frames per second, 64 x 36 grayscale. `dead_picture` drops a moment when
  at least 90% of it is black or frozen. All four made-up dead screens (black,
  frozen frame, "Loading...", "STARTING SOON") were caught, each in under 1 s;
  12 real clips and 2 raw segments were not flagged. Reading a 60 s 720p
  segment took 2.3 to 2.4 s.
- Action moments. `pipeline.action_windows` proposes windows where the picture
  motion and the loudness jump while speech covers at most 30% of the window.
  Such a window has no words, so it is scored on loudness and motion
  (`weights.motion`, 0.25) and is clipped only when the vision model answers
  that a clear event is visible. Its title is what the model saw. No captions.
- Yes/no questions. The model no longer gives a number. It answers `dead`,
  `game`, `event`, `reaction` and, when `vision_topic` is set, `topic`.
  `vision.rating` turns that into 0-10: dead 0, off topic 2, otherwise 3
  plus 1.5 for game, 2.5 for event, 1.5 for reaction.
- A dropped moment also drops the candidates that overlap it by half or more.
  Before this, a run on a real segment dropped the best window and then
  clipped an overlapping one that was never looked at.
- Frames in the picture now fit inside 384 x 360. On a 16:9 recording the
  old size (640 x 360 per frame) took the CPU model 45 to 46 s per look; the
  new size took 18 to 19 s.

`pytest clipper/tests -q`: 121 passed.

Measured on 2026-12-01 with `qwen3.5:4b` on the CPU and `vision_topic: GTA 6`:

- 4 dead screens and 8 rendered clips spread over the score range: 12 of 12
  answered, 19 to 21 s per real clip. The three text-only dead screens were
  answered `dead`. The top-scored clip (0.792, a streamer watching another
  stream) was answered off topic, as were a black-hole explainer and a
  multi-person chat stream. The five Twitch clips were answered on topic.
- `process_media` on three raw 60 s segments with `llama3.2` for text and the
  eyes together: 37, 68 and 53 s per segment, no crash, 0 clips. All three
  best moments were dropped: one action window with no visible event and two
  speech windows answered off topic (people talking, a split screen).

Not verified:

- No action moment has become a clip yet, so that render path has only been
  run in unit tests.
- The topic answers were not checked by eye beyond the cases named above.
  The check is strict: people talking in a GTA 6 category stream are dropped.
  Set `vision_topic: null` to turn it off.
- At 37 to 68 s per 60 s segment one stream is near real time. Three streams
  at once have not been timed and will likely fall behind.
- The rating points and the 0.25 motion weight are guesses.

### What the top Shorts taught (2026-12-01)

A study of the 1,000 most viewed Shorts found among 1,173 large Shorts
channels (method, limits and every figure: `shorts-study/REPORT.md`, kept
outside this repo). Those Shorts are mostly family videos, so only their
structure was carried over, not their content.

| Measured on the top Shorts | Change here |
|---|---|
| Length: median 29 s, middle half 19 to 45 s | `clip_targets: [20, 29, 45]`. For each start, `candidate_windows` keeps the window nearest to each target. Before: 20, 37.5 and 55 s. |
| First shot change: median 2 s, inside 3 s for 67.3% | `hook_seconds: 2`. An action window now starts 2 s before its biggest movement instead of on a 5 s grid. Speech clips already start on the first word. |
| A new shot about every 2.3 s (median 4 changes per 10 s); one unbroken take in 5.9% | `punch_in: 1.08`, `punch_every: 3.0`. `edit.punch_times` switches the picture between normal and 8% zoomed in on a sentence start or pause, at least 3 s apart, or on a word start after 6 s of run-on speech. Captions are drawn after the zoom and do not move. |
| Vision sample of 35: the first frame shows the subject clearly in 27 (77.1%), the subject is big and central in 17 (48.6%), the end shows a different result in 5 (14.3%) | Three more yes/no questions for the eyes: `clear`, `opens`, `payoff`. |

The new questions and what a yes adds to the 0-10 picture rating:

- `clear` (+0.5): one scene fills the picture and its main subject is big,
  not a desktop, a browser page, small windows or a tiny figure.
- `opens` (+1.0): something is already happening in the first frame.
- `payoff` (+0.5): the last frames show a clearly different result than the
  first.

Dead (0) and off topic (2) still override everything. The log line now lists
the questions answered yes.

Measured on 2026-12-01 on real recordings. Clips went to a scratch folder,
not to `out`.

- Punch-ins: two 60 s Kick segments, each rendered with and without. Clips
  of 22.9 s and 20.4 s got 3 switches each. Render time 19.5 and 20.8 s with,
  17.5 and 19.5 s without. Checked on a frame sheet by eye: the zoom shows
  and the captions stay the same size.
- New questions: six real moments through `vision.look`, 31 to 34 s per look
  on the CPU with nothing else using the model. The first wording of `clear`
  and `opens` was answered yes for 5 of 5 moments, so it was rewritten to
  name what does not count. After that: `clear` yes for three shots of
  people filling the frame and no for a browser layout and two desktops;
  `opens` yes for 1 of 6; `payoff` yes for 0 of 6. A desktop that passed as
  off topic before is now answered `dead`. I looked at 2 of the 6 pictures
  myself.
- Whole pipeline on three segments, with another job sharing the vision
  model: 67, 113 and 60 s. One clip came out: 31.4 s, 8 punch-ins.
- That clip was a bug. The eyes had answered off topic for the best moment
  of the segment, and a second moment was then clipped without being looked
  at. Two causes, both fixed in `_apply_eyes`: the loop stopped at the first
  moment already dropped by the overlap rule, and a moment past the look
  limit kept its score. Now, once a look answers dead or off topic, moments
  of the same file past the look limit are dropped. Same segment again:
  0 clips, 45 s. `pytest clipper/tests -q`: 127 passed.

Not verified:

- Whether any of this raises views. The study shows what top Shorts look
  like, not what causes views, and those Shorts are not game clips.
- The points (0.5, 1.0, 0.5), the 8% zoom and the 3 s gap are choices, not
  measured optimums.
- `payoff` has not been answered yes on a real recording yet.
- The 2 s hook for action clips is covered by a unit test only. No action
  moment has become a clip yet.
- A look now takes 31 to 34 s on these moments. The four-question prompt
  measured 19 to 21 s on other clips, so live streams will fall further behind.

### Speed: the picture check moved to once a day (2026-12-01)

Before: every candidate was shown to the vision model while the stream was
recording. A look took 31 to 34 s on the CPU. In the live log (43 segments)
17 were skipped and the clipper ran a median of 147 s behind live.

Now, with `vision_when: judge`:

- A clip is rendered without a model look. Only the cheap dead-picture check
  runs. The picture the model would have seen is kept in `work/looks/` with
  the score at visual 0 and at visual 10 (`judge.py`).
- From `judge_at` (20:15) the clipper looks at the day's waiting clips, best
  score first, and rewrites each sidecar score. It stops once `judge_keep`
  (10) pass at `judge_pass_score` (0.5) or after `judge_max_looks` (40).
- Once 10 passed, clips nobody looked at get score 0, so an unseen clip never
  goes out ahead of a seen one. An action clip is never left unseen.
- Between `judge_at` and `publish_at` the clipper looks live again.
- `vision_when: live` is the old behaviour.

Measured on one 60 s Kick segment (720p) while the live clipper was also
running, `min_score` forced to 0 so a clip is always made:

| | Time for the segment |
|---|---|
| `vision_when: live` | 173.14 s |
| `vision_when: judge` | 77.19 s |

The two runs picked different moments, so this is one data point, not a fair
race. The judge's one look took 60 s in that run (the CPU was shared).

Graphics card encoder (`video_encoder: h264_nvenc`): three renders each of
the same 29 s window. The first pair ran cold; the other two:

| Encoder | Run 2 | Run 3 | File |
|---|---|---|---|
| libx264 | 11.73 s | 10.43 s | 7.31 MB |
| h264_nvenc | 11.52 s | 10.51 s | 11.42 MB |

No real gain: the time goes to the filters, face sampling and the loudness
pass, which run on the CPU. The file is 56% bigger. So the default stays
`libx264`; `h264_nvenc` and `auto` remain as options.

Not verified: a full day with the judge running at 20:15. If each look takes
60 s, 40 looks do not fit in the 45 minutes before 21:00. In deferred mode
more action clips are rendered (the live look used to drop most of them);
they score high before the look, so they can use up looks.

### Review page: keep or drop by hand (2026-12-01)

`python -m clipper review` serves a page at http://127.0.0.1:8765/ on this
computer only. It lists the clips of the last 24 hours that have no label,
best score first, plays the open one and takes Keep, Drop and Undo (keys K,
D, U; arrows move).

- Drop sets the sidecar score to 0, so the publisher passes the clip over.
- Keep sets it to 1, so your picks go out ahead of the model's.
- Undo puts back the score the clip had.
- A labelled clip is left alone by the daily picture check.
- Every label is saved in `work/labels.json` with the score before, the
  platform, the length, whether it was an action clip and the two score ends
  from `work/looks/`. These are the labels to test the scorer against later.

The server answers only requests whose Host and Origin are its own address,
takes labels as JSON only, and serves nothing but the page, the clip list
and the mp4 files in `out/`.

Checked in a browser against a copy of six clips in a temp folder: the list,
the player, K and D, the counts and the saved scores. Two faults found and
fixed there: two labels saved at the same moment collided on the labels
file, and a second key pressed before the first was saved landed on the
same clip. Not checked: the page on the real `out/` folder, since a label
there changes what gets published.

### Polish: hook title and caption keywords (2026-12-01)

- `hook_title`: the clip's title is shown in a dark box near the top for the
  first `hook_seconds` (2.0), then fades. The title now comes from the model
  before the render. No box when there is no title or it is just "Clip".
- `caption_keywords`: in the captions a number, a stressed word (a fixed
  list in `edit.STRESS`, English only) or a word said with "!" is green and
  grows while it is said. At most one word in three.

Checked: one real 720p Kick segment rendered with a hook in 9.97 s against
10.59 s without, and the frame at 1 s shows the box. That segment had no
keyword, so the green word was checked on a test frame instead. Not
measured: whether either change brings more views. In the Shorts study only
12 of 35 sampled top Shorts had words drawn over the picture.

## Game events: banners read by the daily judge (2026-12-01)

Two ideas were tried on 8 saved clip pictures with the local vision model.

- **Asking `payoff` from the first and last frame only: not used.** It said
  yes on 3 of 8. Checked by eye, 2 of those 3 were made up (a parked truck
  called "flipped over", a passing tanker called "crashing"). The six-frame
  question said no on all 8.
- **Reading a game banner: used, as its own question.** Added to the existing
  questions it found no banner on any of the 8 and turned the `topic` answer
  from yes to no on all 8, so it is not part of that prompt. Asked alone about
  one 768 px frame it got 8 of 8 right: 4 frames with WASTED, BUSTED, MISSION
  PASSED and MISSION FAILED drawn on, 4 without. Each answer took 16 to 39 s.
  One more real end frame with no banner was also answered correctly (33.6 s).

With `game_banners: true` the clipper saves one large frame from 0.5 s before
the end of each clip (`work/looks/<clip_id>.end.jpg`). The daily judge asks
the banner question only when it can change the result: the picture is
gameplay, no event was seen, and the judge has used less than half of the time
between `judge_at` and `publish_at`. A banner counts as an event, so the clip
gets the event points and an action clip is no longer dropped.

Limits: the banners in the test were drawn on, not real GTA 6 banners. Only
one frame is checked, so a banner that is gone 0.5 s before the end is missed.
Clips looked at live (between `judge_at` and `publish_at`) are not checked.
No clip labels existed yet, so nothing was checked against labels.

## Reliability: lag warning and keep-alive (2026-12-01)

- **Lag warning.** When a stream is more than `lag_warn_seconds` (120) behind
  live for `lag_warn_segments` (3) segments in a row, the log gets one line
  starting with `WARNING`, and one `caught up` line when it recovers. One slow
  segment is not reported. `lag_warn_segments: 0` turns it off.
- **Keep-alive.** `keepalive.ps1` starts `clipper watch` when no such process
  is running and does nothing otherwise. It keeps the last run's logs as
  `work/watch-live.prev.log` and notes each start in `work/keepalive.log`.
  It never starts the publisher. `keepalive.ps1 -Check` only reports.
  Checked by stopping the clipper: the first run started it, the second run
  started nothing.

To run it every 10 minutes and at logon (PowerShell, as the normal user):

    $a = New-ScheduledTaskAction -Execute powershell.exe -Argument '-NoProfile -WindowStyle Hidden -File "<path>\clipper\keepalive.ps1"'
    $t = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 10)
    Register-ScheduledTask -TaskName 'Clipper keep-alive' -Action $a -Trigger $t, (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME)

Remove it with `Unregister-ScheduledTask -TaskName 'Clipper keep-alive'`.
The task only catches a clipper that has stopped, not one that is running but
stuck.
