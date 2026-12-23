"""Group camera-trap bursts into sequences.

Camera traps usually fire several photos in quick succession when an animal walks past.
Reviewing them one by one is slow, so we group photos from the same camera that were
taken close together in time into a *sequence* that can be reviewed in one go.

A camera is the folder an image sits in, relative to the collection's source folder.
Within a camera, photos are sorted by capture time and a new sequence starts whenever
the gap to the previous photo is longer than ``gap_seconds``. Photos without a capture
time cannot be grouped, so each one becomes a sequence of its own.

Frames taken from a video clip always form one sequence per clip, in clip order,
whatever their capture times, so a clip can be reviewed in one go.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePath

DEFAULT_GAP_SECONDS = 60
MAX_GAP_SECONDS = 3600


@dataclass(frozen=True)
class Frame:
    """The parts of an image that grouping needs."""

    item_id: int
    path: str
    captured_at: datetime | None
    clip_path: str | None = None
    clip_time: float | None = None


@dataclass
class Sequence:
    """Photos from one camera taken close together, in capture order."""

    camera: str
    frames: list[Frame] = field(default_factory=list)
    clip_path: str | None = None

    @property
    def id(self) -> str:
        """Stable while the collection's images stay the same."""
        return f"seq-{self.frames[0].item_id}"

    @property
    def start(self) -> datetime | None:
        return self.frames[0].captured_at

    @property
    def end(self) -> datetime | None:
        return self.frames[-1].captured_at

    @property
    def item_ids(self) -> list[int]:
        return [f.item_id for f in self.frames]


def camera_of(path: str, source_folder: str) -> str:
    """Return the camera folder for *path*, relative to *source_folder*.

    Images directly in the source folder belong to the camera ``"."``.
    """
    parent = PurePath(path).parent
    try:
        rel = parent.relative_to(PurePath(source_folder))
    except ValueError:
        return parent.name or "."
    return rel.as_posix() or "."


def _sort_key(seq: Sequence) -> tuple[bool, datetime, str, int]:
    start = seq.start
    # Sequences with a time come first, oldest first; undated ones keep file order.
    return (start is None, start or datetime.min, seq.camera, seq.frames[0].item_id)


def group_sequences(
    frames: Iterable[Frame],
    source_folder: str,
    gap_seconds: int = DEFAULT_GAP_SECONDS,
) -> list[Sequence]:
    """Group *frames* into sequences, ordered by start time and then camera."""
    by_camera: dict[str, list[Frame]] = {}
    by_clip: dict[str, list[Frame]] = {}
    for frame in frames:
        if frame.clip_path:
            by_clip.setdefault(frame.clip_path, []).append(frame)
        else:
            by_camera.setdefault(camera_of(frame.path, source_folder), []).append(frame)

    sequences: list[Sequence] = []
    for clip_path, clip_frames in by_clip.items():
        ordered = sorted(clip_frames, key=lambda f: (f.clip_time or 0.0, f.item_id))
        sequences.append(
            Sequence(
                camera=camera_of(clip_path, source_folder), frames=ordered, clip_path=clip_path
            )
        )
    for camera, cam_frames in by_camera.items():
        dated = sorted(
            (f for f in cam_frames if f.captured_at is not None),
            key=lambda f: (f.captured_at or datetime.min, f.item_id),
        )
        current: Sequence | None = None
        for frame in dated:
            assert frame.captured_at is not None
            prev = current.frames[-1].captured_at if current else None
            if (
                current is None
                or prev is None
                or (frame.captured_at - prev).total_seconds() > gap_seconds
            ):
                current = Sequence(camera=camera)
                sequences.append(current)
            current.frames.append(frame)

        for frame in sorted(cam_frames, key=lambda f: f.item_id):
            if frame.captured_at is None:
                sequences.append(Sequence(camera=camera, frames=[frame]))

    return sorted(sequences, key=_sort_key)
