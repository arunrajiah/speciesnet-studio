"""Tests for grouping camera-trap bursts into sequences."""

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlmodel import Session

from app.models.collection import Collection
from app.models.item import Item
from app.models.prediction import Prediction
from app.models.review import ReviewRecord, ReviewStatus
from app.routers.sequences import _summary_label, list_sequences
from app.services.sequences import Frame, camera_of, group_sequences

T0 = datetime(2026, 3, 1, 6, 0, 0)


def _f(item_id: int, path: str, seconds: int | None) -> Frame:
    return Frame(item_id, path, None if seconds is None else T0 + timedelta(seconds=seconds))


# ── service ───────────────────────────────────────────────────────────────────


def test_camera_of() -> None:
    assert camera_of("/data/site/cam07/a.jpg", "/data/site") == "cam07"
    assert camera_of("/data/site/north/cam07/a.jpg", "/data/site") == "north/cam07"
    assert camera_of("/data/site/a.jpg", "/data/site") == "."
    assert camera_of("/elsewhere/cam09/a.jpg", "/data/site") == "cam09"


def test_group_splits_on_gap() -> None:
    frames = [
        _f(1, "/s/cam1/a.jpg", 0),
        _f(2, "/s/cam1/b.jpg", 2),
        _f(3, "/s/cam1/c.jpg", 50),  # 48 s after b: same burst
        _f(4, "/s/cam1/d.jpg", 200),  # 150 s after c: new burst
    ]
    seqs = group_sequences(frames, "/s", gap_seconds=60)
    assert [s.item_ids for s in seqs] == [[1, 2, 3], [4]]
    assert seqs[0].id == "seq-1"
    assert seqs[0].start == T0
    assert seqs[0].end == T0 + timedelta(seconds=50)


def test_group_uses_gap_setting() -> None:
    frames = [_f(1, "/s/cam1/a.jpg", 0), _f(2, "/s/cam1/b.jpg", 90)]
    assert len(group_sequences(frames, "/s", gap_seconds=60)) == 2
    assert len(group_sequences(frames, "/s", gap_seconds=120)) == 1


def test_group_keeps_cameras_apart_and_sorts_by_time() -> None:
    frames = [
        _f(1, "/s/cam2/a.jpg", 10),
        _f(2, "/s/cam1/a.jpg", 0),
        _f(3, "/s/cam1/b.jpg", 5),
        _f(4, "/s/cam2/b.jpg", 12),
    ]
    seqs = group_sequences(frames, "/s", gap_seconds=60)
    assert [(s.camera, s.item_ids) for s in seqs] == [("cam1", [2, 3]), ("cam2", [1, 4])]


def test_group_orders_frames_by_time_not_id() -> None:
    frames = [_f(5, "/s/cam1/x.jpg", 3), _f(6, "/s/cam1/y.jpg", 1)]
    assert group_sequences(frames, "/s")[0].item_ids == [6, 5]


def test_undated_frames_stand_alone_and_come_last() -> None:
    frames = [
        _f(1, "/s/cam1/a.jpg", None),
        _f(2, "/s/cam1/b.jpg", 0),
        _f(3, "/s/cam1/c.jpg", None),
    ]
    seqs = group_sequences(frames, "/s")
    assert [s.item_ids for s in seqs] == [[2], [1], [3]]
    assert seqs[1].start is None


def test_group_empty() -> None:
    assert group_sequences([], "/s") == []


# ── endpoint ──────────────────────────────────────────────────────────────────


def _seed(session: Session) -> int:
    col = Collection(name="bursts", source_folder="/data/site")
    session.add(col)
    session.commit()
    session.refresh(col)
    assert col.id is not None

    rows = [
        # (file, seconds, label, confidence, review)
        ("cam07/a.jpg", 0, "blank", 0.95, ReviewStatus.confirmed),
        ("cam07/b.jpg", 3, "leopard", 0.71, ReviewStatus.confirmed),
        ("cam07/c.jpg", 6, "leopard", 0.92, ReviewStatus.confirmed),
        ("cam07/d.jpg", 9, "chital", 0.60, ReviewStatus.confirmed),
        ("cam07/e.jpg", 900, "chital", 0.88, None),
        ("cam09/f.jpg", 1, "human", 0.99, ReviewStatus.flagged),
    ]
    for name, secs, label, conf, status in rows:
        item = Item(
            collection_id=col.id,
            filename=name.split("/")[-1],
            path=f"/data/site/{name}",
            captured_at=T0 + timedelta(seconds=secs),
        )
        session.add(item)
        session.commit()
        session.refresh(item)
        assert item.id is not None
        session.add(Prediction(item_id=item.id, label=label, confidence=conf))
        if status is not None:
            session.add(ReviewRecord(item_id=item.id, status=status))
        session.commit()
    return col.id


def test_list_sequences_summary(session: Session) -> None:
    col_id = _seed(session)
    seqs = list_sequences(collection_id=col_id, session=session)

    assert [(s["camera"], s["item_count"]) for s in seqs] == [
        ("cam07", 4),
        ("cam09", 1),
        ("cam07", 1),
    ]
    burst = seqs[0]
    # Two leopard frames beat one blank and one chital, and the cover is the
    # most confident leopard frame.
    assert burst["top_label"] == "leopard"
    assert burst["top_confidence"] == 0.92
    assert burst["review_status"] == "confirmed"
    items = burst["items"]
    assert isinstance(items, list)
    assert [r["filename"] for r in items] == ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]
    assert burst["cover_id"] == items[2]["id"]
    assert burst["start"] == T0.isoformat()
    assert items[0]["captured_at"] == T0.isoformat()

    assert seqs[1]["top_label"] == "human"
    assert seqs[1]["review_status"] == "flagged"
    assert seqs[2]["review_status"] == "unreviewed"


def test_list_sequences_mixed_status(session: Session) -> None:
    col_id = _seed(session)
    seqs = list_sequences(collection_id=col_id, gap_seconds=3600, session=session)
    cam07 = next(s for s in seqs if s["camera"] == "cam07")
    assert cam07["item_count"] == 5
    assert cam07["review_status"] == "mixed"


def test_filter_keeps_whole_burst(session: Session) -> None:
    """A filter that matches one frame still returns the whole burst."""
    col_id = _seed(session)
    seqs = list_sequences(collection_id=col_id, label="chital", session=session)
    assert [s["item_count"] for s in seqs] == [4, 1]

    seqs = list_sequences(collection_id=col_id, status="unreviewed", session=session)
    assert [s["item_count"] for s in seqs] == [1]


def test_list_sequences_errors(session: Session) -> None:
    with pytest.raises(HTTPException) as exc:
        list_sequences(collection_id=999, session=session)
    assert exc.value.status_code == 404

    col_id = _seed(session)
    for bad in (0, 3601):
        with pytest.raises(HTTPException) as exc:
            list_sequences(collection_id=col_id, gap_seconds=bad, session=session)
        assert exc.value.status_code == 422


def test_list_sequences_empty_collection(session: Session) -> None:
    col = Collection(name="empty", source_folder="/x")
    session.add(col)
    session.commit()
    session.refresh(col)
    assert col.id is not None
    assert list_sequences(collection_id=col.id, session=session) == []


def test_summary_label_reads_full_speciesnet_labels() -> None:
    blank = "f3f4;;;;;;blank"
    leopard = "a1b2;mammalia;carnivora;felidae;panthera;pardus;leopard"
    rows: list[dict[str, object]] = [
        {"top_label": blank, "top_confidence": 0.97},
        {"top_label": blank, "top_confidence": 0.96},
        {"top_label": blank, "top_confidence": 0.95},
        {"top_label": leopard, "top_confidence": 0.80},
    ]
    assert _summary_label(rows) == (leopard, 0.80)
