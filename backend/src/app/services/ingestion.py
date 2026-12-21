import logging
import os
from datetime import UTC, datetime
from typing import Any

from PIL import Image
from PIL.ExifTags import GPSTAGS, TAGS
from sqlmodel import Session

from app.db import engine
from app.models.ingestion_progress import IngestionProgress
from app.models.item import Item
from app.services import video

logger = logging.getLogger(__name__)

_SUPPORTED = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
_GPS_IFD_TAG = 0x8825  # EXIF tag for the GPS sub-IFD

FRAMES_DIR = os.environ.get("FRAMES_DIR", "./data/frames")


def frames_dir_for(collection_id: int, frames_root: str | None = None) -> str:
    """Return the folder that holds the frames taken from a collection's video clips."""
    return os.path.join(frames_root or FRAMES_DIR, str(collection_id))


def get_progress(collection_id: int) -> dict[str, Any]:
    """Return ingestion progress for a collection from the database."""
    with Session(engine) as session:
        row = session.get(IngestionProgress, collection_id)
        if row is None:
            return {"processed": 0, "total": 0, "stage": "idle"}
        return {"processed": row.processed, "total": row.total, "stage": row.stage}


def _set_progress(
    session: Session, collection_id: int, processed: int, total: int, stage: str
) -> None:
    row = session.get(IngestionProgress, collection_id)
    if row is None:
        row = IngestionProgress(
            collection_id=collection_id,
            processed=processed,
            total=total,
            stage=stage,
        )
        session.add(row)
    else:
        row.processed = processed
        row.total = total
        row.stage = stage
        session.add(row)
    session.commit()


def _collect_paths(folder: str) -> list[str]:
    paths: list[str] = []
    for root, _, files in os.walk(folder):
        for fname in files:
            ext = os.path.splitext(fname)[1].lower()
            if ext in _SUPPORTED or ext in video.VIDEO_EXTS:
                paths.append(os.path.join(root, fname))
    return sorted(paths)


def _parse_exif(img: Image.Image) -> dict[str, Any]:
    data: dict[str, Any] = {}
    try:
        exif = img.getexif()
        if not exif:
            return data
        exif_tags: dict[str | int, Any] = {TAGS.get(k, k): v for k, v in exif.items()}

        # Datetime
        for tag in ("DateTimeOriginal", "DateTime"):
            if tag in exif_tags:
                try:
                    data["captured_at"] = datetime.strptime(
                        str(exif_tags[tag]), "%Y:%m:%d %H:%M:%S"
                    ).replace(tzinfo=UTC)
                    break
                except ValueError:
                    logger.debug("Could not parse EXIF datetime tag %s: %r", tag, exif_tags[tag])

        # GPS — use the public get_ifd() for the GPS sub-IFD
        gps_ifd = exif.get_ifd(_GPS_IFD_TAG)
        if gps_ifd:
            gps: dict[str | int, Any] = {GPSTAGS.get(k, k): v for k, v in gps_ifd.items()}
            lat = _dms_to_decimal(gps.get("GPSLatitude"), gps.get("GPSLatitudeRef"))
            lon = _dms_to_decimal(gps.get("GPSLongitude"), gps.get("GPSLongitudeRef"))
            if lat is not None:
                data["latitude"] = lat
            if lon is not None:
                data["longitude"] = lon
    except Exception:
        logger.debug("EXIF extraction failed", exc_info=True)
    return data


def _dms_to_decimal(dms: Any, ref: Any) -> float | None:
    if not dms or len(dms) != 3:
        return None
    try:
        degrees = float(dms[0])
        minutes = float(dms[1])
        seconds = float(dms[2])
        decimal = degrees + minutes / 60 + seconds / 3600
        if ref in ("S", "W"):
            decimal = -decimal
        return decimal
    except (TypeError, ValueError):
        return None


def _make_thumbnail(src_path: str, thumb_dir: str, filename: str) -> str | None:
    try:
        os.makedirs(thumb_dir, exist_ok=True)
        thumb_name = os.path.splitext(filename)[0] + "_thumb.jpg"
        thumb_path = os.path.join(thumb_dir, thumb_name)
        with Image.open(src_path) as img:
            img.thumbnail((300, 300))
            img.convert("RGB").save(thumb_path, "JPEG", quality=85)
        return thumb_path
    except Exception as exc:
        logger.warning("Thumbnail failed for %s: %s", src_path, exc)
        return None


def _video_items(
    collection_id: int, path: str, thumb_dir: str, frames_dir: str, can_decode: bool
) -> list[Item]:
    """Take frames from the clip at *path* and return one Item per frame."""
    if not can_decode:
        logger.warning("Skipping video %s: install ffmpeg to review video clips", path)
        return []
    try:
        info = video.probe(path)
    except Exception as exc:
        logger.warning("Could not read video %s: %s", path, exc)
        return []

    every, most = video.sampling_settings()
    frames = video.extract_frames(path, frames_dir, video.sample_times(info.duration, every, most))
    items: list[Item] = []
    for frame in frames:
        name = os.path.basename(frame.path)
        items.append(
            Item(
                collection_id=collection_id,
                filename=name,
                path=frame.path,
                captured_at=video.frame_captured_at(info, frame.time),
                width=info.width,
                height=info.height,
                thumbnail_path=_make_thumbnail(frame.path, thumb_dir, name),
                clip_path=path,
                clip_time=frame.time,
            )
        )
    if not items:
        logger.warning("No frames could be taken from video %s", path)
    return items


def walk_folder(
    collection_id: int, folder: str, thumb_dir: str, frames_root: str | None = None
) -> None:
    """Walk a folder, extract EXIF, generate thumbnails, and persist Item rows.

    Video clips are turned into a few still frames each (see ``services/video.py``),
    which are stored under the frames folder and added as items linked to their clip.
    """
    paths = _collect_paths(folder)
    total = len(paths)
    frames_dir = frames_dir_for(collection_id, frames_root)
    can_decode = video.ffmpeg_available()

    with Session(engine) as session:
        _set_progress(session, collection_id, processed=0, total=total, stage="scanning")

        for idx, path in enumerate(paths, 1):
            if video.is_video(path):
                for item in _video_items(collection_id, path, thumb_dir, frames_dir, can_decode):
                    session.add(item)
                _set_progress(session, collection_id, processed=idx, total=total, stage="ingesting")
                continue

            filename = os.path.basename(path)
            exif_data: dict[str, Any] = {}
            width = height = None
            thumb_path = None

            try:
                with Image.open(path) as img:
                    width, height = img.size
                    exif_data = _parse_exif(img)
                thumb_path = _make_thumbnail(path, thumb_dir, filename)
            except Exception as exc:
                logger.warning("Could not open %s: %s", path, exc)

            item = Item(
                collection_id=collection_id,
                filename=filename,
                path=path,
                captured_at=exif_data.get("captured_at"),
                latitude=exif_data.get("latitude"),
                longitude=exif_data.get("longitude"),
                width=width,
                height=height,
                thumbnail_path=thumb_path,
            )
            session.add(item)
            _set_progress(session, collection_id, processed=idx, total=total, stage="ingesting")

    with Session(engine) as session:
        _set_progress(session, collection_id, processed=total, total=total, stage="done")
