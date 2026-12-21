"""Sample still frames from camera-trap video clips.

Many camera traps record short clips instead of (or as well as) photos. Image
classifiers such as SpeciesNet work on still images, so each clip is turned into a
handful of JPEG frames, spread evenly through the clip. Each frame is then stored as an
ordinary image of the collection, with a link back to its clip, so it can be run
through the detector and reviewed like any other photo, and a whole clip can be
reviewed at once.

Decoding uses the ``ffmpeg`` and ``ffprobe`` command-line tools. When they are not
installed, clips are skipped and a warning is logged.
"""

import hashlib
import json
import logging
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".m4v", ".mts", ".wmv"}

DEFAULT_EVERY_SECONDS = 2.0
DEFAULT_MAX_FRAMES = 10

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _run(cmd: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(list(cmd), capture_output=True, text=True, check=True, timeout=120)


def is_video(path: str) -> bool:
    """Return True when *path* has a video file extension."""
    return os.path.splitext(path)[1].lower() in VIDEO_EXTS


def ffmpeg_available() -> bool:
    """Return True when both ffmpeg and ffprobe are on the PATH."""
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def sampling_settings() -> tuple[float, int]:
    """Return (seconds between frames, most frames per clip) from the environment."""
    try:
        every = float(os.environ.get("VIDEO_FRAME_EVERY_SECONDS", DEFAULT_EVERY_SECONDS))
    except ValueError:
        every = DEFAULT_EVERY_SECONDS
    try:
        most = int(os.environ.get("VIDEO_MAX_FRAMES", DEFAULT_MAX_FRAMES))
    except ValueError:
        most = DEFAULT_MAX_FRAMES
    return (every if every > 0 else DEFAULT_EVERY_SECONDS), max(1, most)


@dataclass(frozen=True)
class VideoInfo:
    duration: float | None
    width: int | None
    height: int | None
    created_at: datetime | None


@dataclass(frozen=True)
class SampledFrame:
    time: float
    path: str


def _parse_created(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def parse_probe(data: dict[str, Any]) -> VideoInfo:
    """Read duration, size and creation time from ``ffprobe -print_format json`` output."""
    fmt = data.get("format") or {}
    streams = [s for s in data.get("streams") or [] if s.get("codec_type") == "video"]
    stream = streams[0] if streams else {}

    duration: float | None = None
    for source in (fmt.get("duration"), stream.get("duration")):
        if not isinstance(source, str | int | float):
            continue
        try:
            duration = float(source)
            break
        except ValueError:
            continue

    created = _parse_created((fmt.get("tags") or {}).get("creation_time")) or _parse_created(
        (stream.get("tags") or {}).get("creation_time")
    )
    width = stream.get("width")
    height = stream.get("height")
    return VideoInfo(
        duration=duration if duration and duration > 0 else None,
        width=width if isinstance(width, int) else None,
        height=height if isinstance(height, int) else None,
        created_at=created,
    )


def probe(path: str, run: Runner = _run) -> VideoInfo:
    """Return what ffprobe knows about the clip at *path*."""
    out = run(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            path,
        ]
    )
    return parse_probe(json.loads(out.stdout or "{}"))


def sample_times(duration: float | None, every_seconds: float, max_frames: int) -> list[float]:
    """Return the times, in seconds, at which to take frames from a clip.

    Frames are taken every *every_seconds*, starting half an interval in so the first
    frame is not the clip's often dark opening frame. Long clips are thinned to
    *max_frames* frames spread over the whole clip. A clip of unknown length gives
    one frame at the start.
    """
    if not duration:
        return [0.0]
    times: list[float] = []
    t = min(every_seconds / 2, duration / 2)
    while t < duration:
        times.append(round(t, 3))
        t += every_seconds
    if len(times) > max_frames:
        if max_frames == 1:
            return [round(duration / 2, 3)]
        step = (len(times) - 1) / (max_frames - 1)
        times = [times[round(i * step)] for i in range(max_frames)]
    return times


def frame_basename(video_path: str, index: int) -> str:
    """Return a file name for a frame that no other clip in any folder will share.

    Predictions are matched to images by file name, so frames from two clips that are
    both called ``CLIP0001.AVI`` must not clash.
    """
    stem = os.path.splitext(os.path.basename(video_path))[0]
    digest = hashlib.sha256(os.path.abspath(video_path).encode()).hexdigest()[:8]
    return f"{stem}_{digest}_f{index:02d}.jpg"


def extract_frames(
    video_path: str,
    out_dir: str,
    times: Sequence[float],
    run: Runner = _run,
) -> list[SampledFrame]:
    """Write one JPEG per time in *times* into *out_dir*; skip frames that fail."""
    os.makedirs(out_dir, exist_ok=True)
    frames: list[SampledFrame] = []
    for index, t in enumerate(times, 1):
        out_path = os.path.join(out_dir, frame_basename(video_path, index))
        try:
            run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-ss",
                    f"{t:.3f}",
                    "-i",
                    video_path,
                    "-frames:v",
                    "1",
                    "-q:v",
                    "2",
                    out_path,
                ]
            )
        except (subprocess.SubprocessError, OSError) as exc:
            logger.warning("Could not take frame at %.1fs from %s: %s", t, video_path, exc)
            continue
        if os.path.exists(out_path):
            frames.append(SampledFrame(time=t, path=out_path))
    return frames


def frame_captured_at(info: VideoInfo, time: float) -> datetime | None:
    """Return the moment a frame was recorded, when the clip's start time is known."""
    if info.created_at is None:
        return None
    return info.created_at + timedelta(seconds=time)
