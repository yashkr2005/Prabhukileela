"""ffmpeg / file helpers."""
from __future__ import annotations

import contextlib
import logging
import re
import shutil
import subprocess
import time
import wave
from pathlib import Path
from typing import Callable, TypeVar

import requests

log = logging.getLogger(__name__)
T = TypeVar("T")
_FFMPEG: str | None = None


def ffmpeg_bin() -> str:
    global _FFMPEG
    if _FFMPEG:
        return _FFMPEG
    exe = shutil.which("ffmpeg")
    if not exe:
        try:  # optional pip-installed static build
            import imageio_ffmpeg  # type: ignore

            exe = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:  # noqa: BLE001
            exe = None
    if not exe:
        raise RuntimeError(
            "ffmpeg not found. Install it (macOS: `brew install ffmpeg`, Ubuntu: `sudo apt install ffmpeg`) "
            "or `pip install imageio-ffmpeg`."
        )
    _FFMPEG = exe
    return exe


def run_ffmpeg(args: list[str], cwd: Path | None = None, desc: str = "ffmpeg") -> None:
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args]
    log.debug("%s: %s", desc, " ".join(cmd))
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{desc} failed:\n{proc.stderr[-4000:]}")


def media_duration(path: Path) -> float:
    path = Path(path)
    if path.suffix.lower() == ".wav":
        with contextlib.closing(wave.open(str(path))) as w:
            return w.getnframes() / float(w.getframerate())
    probe = shutil.which("ffprobe")
    if probe:
        out = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True,
        )
        if out.returncode == 0 and out.stdout.strip():
            return float(out.stdout.strip())
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr)
    if not m:
        raise RuntimeError(f"Could not read duration of {path}")
    h, mnt, s = m.groups()
    return int(h) * 3600 + int(mnt) * 60 + float(s)


def to_wav(src: Path, dst: Path, rate: int = 48000, channels: int = 1) -> Path:
    run_ffmpeg(["-i", str(src), "-ac", str(channels), "-ar", str(rate), "-c:a", "pcm_s16le", str(dst)],
               desc=f"to_wav {Path(src).name}")
    return dst


def extract_frame(video: Path, t: float, out: Path) -> Path:
    run_ffmpeg(["-ss", f"{max(t, 0):.3f}", "-i", str(video), "-frames:v", "1", "-q:v", "2", str(out)],
               desc=f"frame {Path(video).name}@{t:.2f}")
    return out


def retry(fn: Callable[[], T], attempts: int = 3, delay: float = 5.0, what: str = "call",
          give_up: tuple[type[BaseException], ...] = ()) -> T:
    """Calls fn up to `attempts` times; an exception of a `give_up` type is raised at once (retrying can't help)."""
    last: Exception | None = None
    for i in range(1, attempts + 1):
        try:
            return fn()
        except give_up:
            raise
        except Exception as e:  # noqa: BLE001
            last = e
            if i < attempts:
                wait = delay * (2 ** (i - 1))
                log.warning("%s failed (attempt %d/%d): %s, retrying in %.0fs", what, i, attempts, e, wait)
                time.sleep(wait)
    assert last is not None
    raise last


def download(url: str, dest: Path, attempts: int = 4) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")

    def _get() -> Path:
        with requests.get(url, stream=True, timeout=180) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    f.write(chunk)
        tmp.replace(dest)
        return dest

    return retry(_get, attempts=attempts, delay=3, what=f"download {dest.name}")
