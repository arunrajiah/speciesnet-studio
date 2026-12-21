from collections import Counter
from pathlib import PurePath

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.db import get_session
from app.models.collection import Collection
from app.models.item import Item
from app.routers.items import list_items
from app.services.sequences import (
    DEFAULT_GAP_SECONDS,
    MAX_GAP_SECONDS,
    Frame,
    group_sequences,
)

router = APIRouter(prefix="/api", tags=["sequences"])


NOT_ANIMAL = ("blank", "human", "vehicle")


def _common(label: str) -> str:
    """Common name of a SpeciesNet label ("uuid;class;...;leopard" or plain "leopard")."""
    return label.rsplit(";", 1)[-1].strip().lower()


def _summary_label(rows: list[dict[str, object]]) -> tuple[str | None, float | None]:
    """Most common top label in a sequence, ignoring blanks while any animal is seen."""
    labels = [r["top_label"] for r in rows if isinstance(r["top_label"], str)]
    if not labels:
        return None, None
    animals = [lb for lb in labels if _common(lb) not in NOT_ANIMAL]
    pool = animals or labels
    counts = Counter(pool)
    best_conf: dict[str, float] = {}
    for r in rows:
        lb, conf = r["top_label"], r["top_confidence"]
        if isinstance(lb, str) and isinstance(conf, float):
            best_conf[lb] = max(best_conf.get(lb, 0.0), conf)
    label = max(counts, key=lambda lb: (counts[lb], best_conf.get(lb, 0.0), lb))
    return label, best_conf.get(label)


@router.get("/collections/{collection_id}/sequences")
def list_sequences(
    collection_id: int,
    gap_seconds: int = DEFAULT_GAP_SECONDS,
    label: str | None = None,
    min_conf: float | None = None,
    max_conf: float | None = None,
    status: str | None = None,
    q: str | None = None,
    captured_after: str | None = None,
    captured_before: str | None = None,
    session: Session = Depends(get_session),
) -> list[dict[str, object]]:
    """Return the collection's images grouped into bursts from the same camera.

    Frames from a video clip come back as one sequence per clip, with ``clip`` set to
    the clip's file name.

    Takes the same filters as the items list. A sequence is returned, with all of its
    images, when at least one of its images matches the filters, so a burst is never
    split by a filter.
    """
    if not (1 <= gap_seconds <= MAX_GAP_SECONDS):
        raise HTTPException(
            status_code=422, detail=f"gap_seconds must be between 1 and {MAX_GAP_SECONDS}"
        )
    collection = session.get(Collection, collection_id)
    if collection is None:
        raise HTTPException(status_code=404, detail="Collection not found")

    all_rows = list_items(collection_id=collection_id, session=session)
    if not all_rows:
        return []
    filtered = list_items(
        collection_id=collection_id,
        label=label,
        min_conf=min_conf,
        max_conf=max_conf,
        status=status,
        q=q,
        captured_after=captured_after,
        captured_before=captured_before,
        session=session,
    )
    matching = {r["id"] for r in filtered}
    row_by_id = {r["id"]: r for r in all_rows}

    items = session.exec(select(Item).where(Item.collection_id == collection_id)).all()
    frames = [
        Frame(i.id, i.path, i.captured_at, i.clip_path, i.clip_time)
        for i in items
        if i.id is not None
    ]

    result: list[dict[str, object]] = []
    for seq in group_sequences(frames, collection.source_folder, gap_seconds):
        if not any(i in matching for i in seq.item_ids):
            continue
        rows = [row_by_id[i] for i in seq.item_ids]
        top_label, top_confidence = _summary_label(rows)
        statuses = {r["review_status"] for r in rows}
        cover = max(
            rows,
            key=lambda r: (
                r["top_label"] == top_label,
                r["top_confidence"] if isinstance(r["top_confidence"], float) else -1.0,
            ),
        )
        result.append(
            {
                "id": seq.id,
                "camera": seq.camera,
                "clip": PurePath(seq.clip_path).name if seq.clip_path else None,
                "start": seq.start.isoformat() if seq.start else None,
                "end": seq.end.isoformat() if seq.end else None,
                "item_count": len(rows),
                "top_label": top_label,
                "top_confidence": top_confidence,
                "review_status": statuses.pop() if len(statuses) == 1 else "mixed",
                "cover_id": cover["id"],
                "items": rows,
            }
        )
    return result
