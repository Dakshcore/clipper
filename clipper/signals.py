"""Stage 2b: cheap signals - audio loudness and chat message rate."""
import subprocess

import numpy as np

SR = 16000


def loudness_per_second(path) -> np.ndarray:
    """RMS level in dB for each second of audio."""
    p = subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path),
         "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    out = []
    while True:
        buf = p.stdout.read(SR * 2)
        if not buf:
            break
        x = np.frombuffer(buf[: len(buf) // 2 * 2], dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
        out.append(20 * np.log10(max(rms, 1.0) / 32768.0))
    p.wait()
    return np.array(out, dtype=np.float32)


def loudness_score(db: np.ndarray, start: float, end: float) -> float:
    """0..1: how far the loud parts of the window sit above the file's median."""
    if len(db) == 0:
        return 0.0
    win = db[int(start): max(int(start) + 1, int(np.ceil(end)))]
    if len(win) == 0:
        return 0.0
    spike = float(np.percentile(win, 95) - np.median(db))
    return float(np.clip(spike / 12.0, 0.0, 1.0))


def chat_score(times: list, start: float, end: float):
    """0..1 for chat rate in the window against the overall rate.
    None when chat was not readable or too thin to mean anything."""
    if not times or len(times) < 5:
        return None
    span = max(times) - min(times)
    if span <= 0 or end <= start:
        return None
    base = len(times) / span
    n = sum(1 for t in times if start <= t <= end)
    rate = n / (end - start)
    return float(np.clip((rate / base - 1.0) / 2.0, 0.0, 1.0))


# ---------- picture: cheap checks without a model ----------

FPS = 2                    # frames per second read for the picture checks
GW, GH = 64, 36            # each frame is shrunk to this, grayscale


def gray_frames(path, start: float = None, end: float = None) -> np.ndarray:
    """Small grayscale frames, FPS per second, shape (n, GH, GW). Empty on error."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}", "-t", f"{max(0.1, end - start):.3f}"]
    cmd += ["-i", str(path), "-an", "-vf", f"fps={FPS},scale={GW}:{GH},format=gray",
            "-f", "rawvideo", "-"]
    try:
        raw = subprocess.run(cmd, capture_output=True, timeout=1800).stdout
    except (OSError, subprocess.TimeoutExpired):
        raw = b""
    n = len(raw) // (GW * GH)
    return np.frombuffer(raw[: n * GW * GH], dtype=np.uint8).reshape(n, GH, GW)


def frame_change(frames: np.ndarray) -> np.ndarray:
    """Mean absolute change (0..255) from each frame to the next."""
    if len(frames) < 2:
        return np.zeros(0, dtype=np.float32)
    f = frames.astype(np.int16)
    return np.abs(f[1:] - f[:-1]).mean(axis=(1, 2)).astype(np.float32)


def dead_picture(frames: np.ndarray, start: float = 0.0, end: float = None):
    """'black' or 'frozen' when nearly the whole window is that, else None.
    `frames` covers the file from 0 at FPS; start/end pick the window."""
    win = frames[int(start * FPS): None if end is None else int(np.ceil(end * FPS))]
    if len(win) < 4:
        return None
    if float(np.mean(win.mean(axis=(1, 2)) < 16.0)) >= 0.9:
        return "black"
    if float(np.mean(frame_change(win) < 0.05)) >= 0.9:
        return "frozen"
    return None


def motion_per_second(frames: np.ndarray) -> np.ndarray:
    """Biggest frame-to-frame change inside each second of the file."""
    ch = frame_change(frames)
    n = int(np.ceil(len(ch) / FPS))
    return np.array([ch[i * FPS: (i + 1) * FPS].max() for i in range(n)], dtype=np.float32)


def motion_score(motion: np.ndarray, start: float, end: float) -> float:
    """0..1: how much more the picture moves in the window than in the file
    as a whole. A file that moves the same all the way through scores 0."""
    win = motion[int(start): max(int(start) + 1, int(np.ceil(end)))]
    if len(win) == 0:
        return 0.0
    base = float(np.median(motion))
    return float(np.clip((float(np.mean(win)) - base) / max(4.0, base), 0.0, 1.0))
