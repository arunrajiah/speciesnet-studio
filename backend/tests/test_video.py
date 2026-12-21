"""Tests for camera-trap video clips: frame sampling, ingestion and grouping by clip."""

import os
import shutil
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.models.collection import Collection
from app.models.item import Item
from app.models.prediction import Prediction
from app.services import video
from app.services.sequences import Frame, group_sequences

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg is not installed",
)


def _make_clip(path: Path, seconds: int = 6) -> None:
    """Write a small test clip with ffmpeg's built-in test pattern."""
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={seconds}:size=160x120:rate=10",
            "-metadata",
            "creation_time=2026-03-01T06:00:00Z",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
        timeout=60,
    )


# ── sampling ──────────────────────────────────────────────────────────────────


def test_sample_times_every_interval() -> None:
    assert video.sample_times(10.0, 2.0, 10) == [1.0, 3.0, 5.0, 7.0, 9.0]


def test_sample_times_thins_long_clips() -> None:
    times = video.sample_times(60.0, 2.0, 4)
    assert len(times) == 4
    assert times[0] == 1.0
    assert times[-1] == 59.0
    assert times == sorted(times)


def test_sample_times_short_and_unknown() -> None:
    assert video.sample_times(0.8, 2.0, 10) == [0.4]
    assert video.sample_times(None, 2.0, 10) == [0.0]
    assert video.sample_times(30.0, 2.0, 1) == [15.0]


def test_sampling_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDEO_FRAME_EVERY_SECONDS", "5")
    monkeypatch.setenv("VIDEO_MAX_FRAMES", "3")
    assert video.sampling_settings() == (5.0, 3)
    monkeypatch.setenv("VIDEO_FRAME_EVERY_SECONDS", "nonsense")
    monkeypatch.setenv("VIDEO_MAX_FRAMES", "0")
    assert video.sampling_settings() == (video.DEFAULT_EVERY_SECONDS, 1)


def test_is_video() -> None:
    assert video.is_video("/x/CLIP0001.AVI")
    assert video.is_video("/x/clip.mp4")
    assert not video.is_video("/x/photo.jpg")


def test_frame_names_differ_between_clips_with_the_same_name() -> None:
    a = video.frame_basename("/site/cam07/CLIP0001.AVI", 1)
    b = video.frame_basename("/site/cam09/CLIP0001.AVI", 1)
    assert a != b
    assert a.startswith("CLIP0001_") and a.endswith("_f01.jpg")


def test_parse_probe() -> None:
    info = video.parse_probe(
        {
            "format": {"duration": "12.48", "tags": {"creation_time": "2026-03-01T06:00:00Z"}},
            "streams": [
                {"codec_type": "audio"},
                {"codec_type": "video", "width": 1920, "height": 1080},
            ],
        }
    )
    assert info.duration == pytest.approx(12.48)
    assert (info.width, info.height) == (1920, 1080)
    assert info.created_at == datetime(2026, 3, 1, 6, 0, tzinfo=UTC)
    assert video.frame_captured_at(info, 2.5) == datetime(2026, 3, 1, 6, 0, 2, 500000, tzinfo=UTC)


def test_parse_probe_missing_fields() -> None:
    info = video.parse_probe({"format": {"duration": "N/A"}, "streams": []})
    assert info == video.VideoInfo(duration=None, width=None, height=None, created_at=None)
    assert video.frame_captured_at(info, 1.0) is None


def test_extract_frames_skips_failures(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: Sequence[str]) -> "subprocess.CompletedProcess[str]":
        calls.append(list(cmd))
        if "3.000" in cmd:
            raise subprocess.CalledProcessError(1, list(cmd))
        Path(cmd[-1]).write_bytes(b"jpeg")
        return subprocess.CompletedProcess(list(cmd), 0, "", "")

    frames = video.extract_frames("/site/cam1/c.mp4", str(tmp_path), [1.0, 3.0, 5.0], fake_run)
    assert [f.time for f in frames] == [1.0, 5.0]
    assert all(os.path.exists(f.path) for f in frames)
    assert len(calls) == 3


# ── real ffmpeg ───────────────────────────────────────────────────────────────


@needs_ffmpeg
def test_probe_and_extract_real_clip(tmp_path: Path) -> None:
    clip = tmp_path / "CLIP0001.mp4"
    _make_clip(clip, seconds=6)

    info = video.probe(str(clip))
    assert info.duration == pytest.approx(6.0, abs=0.2)
    assert (info.width, info.height) == (160, 120)
    assert info.created_at == datetime(2026, 3, 1, 6, 0, tzinfo=UTC)

    times = video.sample_times(info.duration, 2.0, 10)
    frames = video.extract_frames(str(clip), str(tmp_path / "frames"), times)
    assert [f.time for f in frames] == [1.0, 3.0, 5.0]
    for frame in frames:
        assert Path(frame.path).stat().st_size > 0


@needs_ffmpeg
def test_walk_folder_ingests_clip_frames(session: Session, tmp_path: Path) -> None:
    import app.services.ingestion as ingestion_module

    source = tmp_path / "site"
    (source / "cam07").mkdir(parents=True)
    _make_clip(source / "cam07" / "CLIP0001.mp4", seconds=6)

    collection = Collection(name="video", source_folder=str(source))
    session.add(collection)
    session.commit()
    session.refresh(collection)
    assert collection.id is not None

    original_engine = ingestion_module.engine
    ingestion_module.engine = session.get_bind()  # type: ignore[assignment]
    try:
        ingestion_module.walk_folder(
            collection.id, str(source), str(tmp_path / "thumbs"), str(tmp_path / "frames")
        )
    finally:
        ingestion_module.engine = original_engine

    items = list(session.exec(select(Item).where(Item.collection_id == collection.id)).all())
    assert len(items) == 3
    assert {i.clip_path for i in items} == {str(source / "cam07" / "CLIP0001.mp4")}
    assert sorted(i.clip_time or 0 for i in items) == [1.0, 3.0, 5.0]
    for item in items:
        assert item.path.startswith(str(tmp_path / "frames" / str(collection.id)))
        assert item.thumbnail_path and os.path.exists(item.thumbnail_path)
        assert (item.width, item.height) == (160, 120)
    assert min(i.captured_at for i in items if i.captured_at) == datetime(2026, 3, 1, 6, 0, 1)


def test_walk_folder_skips_clips_without_ffmpeg(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.ingestion as ingestion_module

    (tmp_path / "CLIP0001.AVI").write_bytes(b"not really a video")
    collection = Collection(name="no-ffmpeg", source_folder=str(tmp_path))
    session.add(collection)
    session.commit()
    session.refresh(collection)
    assert collection.id is not None

    monkeypatch.setattr(ingestion_module.video, "ffmpeg_available", lambda: False)
    monkeypatch.setattr(ingestion_module, "engine", session.get_bind())
    ingestion_module.walk_folder(collection.id, str(tmp_path), str(tmp_path / "thumbs"))

    assert list(session.exec(select(Item)).all()) == []
    assert ingestion_module.get_progress(collection.id)["stage"] == "done"


# ── grouping and API ──────────────────────────────────────────────────────────


def test_group_sequences_one_per_clip() -> None:
    t = datetime(2026, 3, 1, 6, 0)
    frames = [
        Frame(1, "/s/cam1/a.jpg", t),
        Frame(2, "/data/frames/1/c_f02.jpg", None, "/s/cam1/CLIP1.AVI", 3.0),
        Frame(3, "/data/frames/1/c_f01.jpg", None, "/s/cam1/CLIP1.AVI", 1.0),
        Frame(4, "/data/frames/1/d_f01.jpg", None, "/s/cam1/CLIP2.AVI", 1.0),
    ]
    seqs = group_sequences(frames, "/s")
    clips = {s.clip_path: s for s in seqs if s.clip_path}
    assert clips["/s/cam1/CLIP1.AVI"].item_ids == [3, 2]
    assert clips["/s/cam1/CLIP1.AVI"].camera == "cam1"
    assert clips["/s/cam1/CLIP2.AVI"].item_ids == [4]
    assert [s.item_ids for s in seqs if not s.clip_path] == [[1]]


def test_items_and_sequences_report_clips(session: Session) -> None:
    from app.routers.items import get_item, list_items
    from app.routers.sequences import list_sequences

    col = Collection(name="clips", source_folder="/site")
    session.add(col)
    session.commit()
    session.refresh(col)
    assert col.id is not None
    for idx, (label, conf) in enumerate([("leopard", 0.6), ("leopard", 0.9)], 1):
        item = Item(
            collection_id=col.id,
            filename=f"CLIP1_abcd_f0{idx}.jpg",
            path=f"/data/frames/{col.id}/CLIP1_abcd_f0{idx}.jpg",
            clip_path="/site/cam07/CLIP1.AVI",
            clip_time=idx * 2 - 1.0,
        )
        session.add(item)
        session.commit()
        session.refresh(item)
        assert item.id is not None
        session.add(Prediction(item_id=item.id, label=label, confidence=conf))
        session.commit()

    rows = list_items(collection_id=col.id, session=session)
    assert {r["clip_name"] for r in rows} == {"CLIP1.AVI"}
    assert sorted(r["clip_time"] for r in rows) == [1.0, 3.0]  # type: ignore[type-var]

    first_id = rows[0]["id"]
    assert isinstance(first_id, int)
    detail = get_item(first_id, session=session)
    assert detail["clip_name"] == "CLIP1.AVI"

    seqs = list_sequences(collection_id=col.id, session=session)
    assert len(seqs) == 1
    assert seqs[0]["clip"] == "CLIP1.AVI"
    assert seqs[0]["camera"] == "cam07"
    assert seqs[0]["item_count"] == 2
    assert seqs[0]["top_label"] == "leopard"
