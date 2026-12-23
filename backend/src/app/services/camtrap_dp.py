"""Camtrap DP export: a camera-trap data package that GBIF and other biodiversity databases read.

Camtrap DP 1.0.1 (https://camtrap-dp.tdwg.org) is a zip with ``datapackage.json`` and three CSV
tables: deployments, media and observations.

- One deployment per camera folder (the image's parent folder inside the collection).
- One media row per image. Image files are not copied into the zip: ``filePath`` is the path
  relative to the collection's folder, so the package can sit next to the images.
- One media-level observation per image with a prediction. Reviewed images are classified by a
  human (the reviewer), the rest by the machine (SpeciesNet, with its confidence).

Coordinates are rounded the same way as the WDX export, and ``coordinatePrecision`` says so.
"""

import csv
import hashlib
import io
import json
import mimetypes
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timezone
from pathlib import PurePath

from sqlmodel import Session, select

from app.models.collection import Collection
from app.models.item import Item
from app.models.prediction import Prediction
from app.models.review import ReviewRecord, ReviewStatus
from app.services.wdx import STUDIO_VERSION, parse_label, parse_offset

CAMTRAP_DP_VERSION = "1.0.1"
_BASE = f"https://raw.githubusercontent.com/tdwg/camtrap-dp/{CAMTRAP_DP_VERSION}"
PROFILE = f"{_BASE}/camtrap-dp-profile.json"

# Column order follows the Camtrap DP table schemas.
DEPLOYMENT_FIELDS = [
    "deploymentID",
    "locationID",
    "locationName",
    "latitude",
    "longitude",
    "coordinateUncertainty",
    "deploymentStart",
    "deploymentEnd",
    "setupBy",
    "cameraID",
    "cameraModel",
    "cameraDelay",
    "cameraHeight",
    "cameraDepth",
    "cameraTilt",
    "cameraHeading",
    "detectionDistance",
    "timestampIssues",
    "baitUse",
    "featureType",
    "habitat",
    "deploymentGroups",
    "deploymentTags",
    "deploymentComments",
]
MEDIA_FIELDS = [
    "mediaID",
    "deploymentID",
    "captureMethod",
    "timestamp",
    "filePath",
    "filePublic",
    "fileName",
    "fileMediatype",
    "exifData",
    "favorite",
    "mediaComments",
]
OBSERVATION_FIELDS = [
    "observationID",
    "deploymentID",
    "mediaID",
    "eventID",
    "eventStart",
    "eventEnd",
    "observationLevel",
    "observationType",
    "cameraSetupType",
    "scientificName",
    "count",
    "lifeStage",
    "sex",
    "behavior",
    "individualID",
    "individualPositionRadius",
    "individualPositionAngle",
    "individualSpeed",
    "bboxX",
    "bboxY",
    "bboxWidth",
    "bboxHeight",
    "classificationMethod",
    "classifiedBy",
    "classificationTimestamp",
    "classificationProbability",
    "observationTags",
    "observationComments",
]
TABLES = {
    "deployments": DEPLOYMENT_FIELDS,
    "media": MEDIA_FIELDS,
    "observations": OBSERVATION_FIELDS,
}

# Camtrap DP taxon ranks; anything else (such as "unranked") is left out of the coverage.
_RANKS = frozenset(
    {"kingdom", "phylum", "class", "order", "family", "genus", "species", "subspecies"}
)
_NOT_ANIMAL = {"blank": "blank", "human": "human", "vehicle": "vehicle"}
_UNCLASSIFIED = frozenset({"no_cv_result", "unknown", ""})
_HUMAN_REVIEW = frozenset({ReviewStatus.confirmed, ReviewStatus.overridden})


class NothingToExport(ValueError):
    """No image has both a capture time and a location, so there is no valid package."""


@dataclass
class CamtrapOptions:
    latitude: float | None = None  # used for camera folders without GPS in any image
    longitude: float | None = None
    round_coords: int = 2  # 2 decimals is about 1 km
    utc_offset: str | None = None  # camera clock offset such as "+05:30"; default: this machine's
    reviewed_only: bool = True
    contributor: str | None = None  # person or organisation publishing the package
    license: str | None = None  # one of LICENSES; GBIF asks for one before publishing
    created: datetime = field(default_factory=lambda: datetime.now(UTC))


# Licences GBIF accepts for occurrence data, as SPDX ids with their legal text.
LICENSES = {
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC-BY-NC-4.0": "https://creativecommons.org/licenses/by-nc/4.0/",
}


def classify(label: str | None) -> tuple[str, dict[str, str] | None]:
    """The Camtrap DP observationType for a label, and its taxon when it names one."""
    raw = (label or "").strip()
    common = raw.split(";")[-1].strip().lower() if ";" in raw else raw.lower()
    if common in _NOT_ANIMAL:
        return _NOT_ANIMAL[common], None
    if common in _UNCLASSIFIED:
        return "unclassified", None
    if common == "animal":
        return "animal", None
    return "animal", parse_label(raw)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", text.lower()).strip("-._") or "collection"


def _aware(value: datetime, tz: timezone) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=tz)


def _stamp(value: datetime, tz: timezone) -> str:
    return _aware(value, tz).isoformat(timespec="seconds")


def _relative_path(path: str, root: str) -> str:
    """Path of the image inside the collection folder, as Camtrap DP allows it.

    The profile's filePath pattern forbids a leading ".", "/" or "~" and ".." anywhere,
    so those are trimmed or collapsed; such paths then differ from the folder on disk.
    """
    p, r = PurePath(path), PurePath(root)
    try:
        rel = p.relative_to(r).as_posix()
    except ValueError:
        rel = p.name
    if ".." in rel.split("/"):
        rel = p.name
    rel = re.sub(r"\.{2,}", ".", rel).lstrip("./~")
    return rel or "unnamed"


def _camera(path: str, root: str) -> str:
    parent = PurePath(_relative_path(path, root)).parent.as_posix()
    return "" if parent == "." else parent


def _mediatype(filename: str) -> str:
    guessed = mimetypes.guess_type(filename)[0]
    return guessed if guessed and guessed.startswith("image/") else "image/jpeg"


def _bbox(bbox_json: str | None) -> list[float] | None:
    if not bbox_json:
        return None
    try:
        box = [float(v) for v in json.loads(bbox_json)]
    except (ValueError, TypeError):
        return None
    if len(box) != 4 or box[2] <= 0 or box[3] <= 0:
        return None
    return [round(min(1.0, max(0.0, v)), 4) for v in box]


def _csv(fields: list[str], rows: list[dict[str, object]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _cell(row.get(k)) for k in fields})
    return buf.getvalue()


def _cell(value: object) -> object:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def build_package(
    session: Session, collection_id: int, opt: CamtrapOptions
) -> tuple[dict[str, object], dict[str, list[dict[str, object]]], dict[str, int]]:
    """The datapackage.json descriptor, the three tables, and counts of skipped images."""
    col = session.get(Collection, collection_id)
    items = list(session.exec(select(Item).where(Item.collection_id == collection_id)).all())
    skipped = {"unreviewed": 0, "no_time": 0, "no_location": 0}
    if col is None or not items:
        raise NothingToExport("the collection has no images")
    ids = [i.id for i in items if i.id is not None]
    top: dict[int, Prediction] = {}
    for p in session.exec(
        select(Prediction).where(Prediction.item_id.in_(ids)).order_by(Prediction.confidence.desc())  # type: ignore[attr-defined]
    ).all():
        top.setdefault(p.item_id, p)
    in_ids = ReviewRecord.item_id.in_(ids)  # type: ignore[attr-defined]
    reviews = {r.item_id: r for r in session.exec(select(ReviewRecord).where(in_ids)).all()}
    tz = parse_offset(opt.utc_offset)

    # Group the images that can be exported by camera folder.
    by_camera: dict[str, list[Item]] = {}
    for item in items:
        review = reviews.get(item.id)  # type: ignore[arg-type]
        status = review.status if review else ReviewStatus.unreviewed
        if opt.reviewed_only and status == ReviewStatus.unreviewed:
            skipped["unreviewed"] += 1
            continue
        if item.captured_at is None:
            skipped["no_time"] += 1
            continue
        # A frame from a video clip belongs to the camera folder of its clip.
        source_path = item.clip_path or item.path
        by_camera.setdefault(_camera(source_path, col.source_folder), []).append(item)

    deployments: list[dict[str, object]] = []
    media: list[dict[str, object]] = []
    observations: list[dict[str, object]] = []
    points: list[tuple[float, float]] = []
    times: list[datetime] = []
    taxa: dict[str, dict[str, object]] = {}
    contributors: list[str] = []
    uncertainty = max(1, int(111_000 / (10**opt.round_coords)))

    for camera, cam_items in sorted(by_camera.items()):
        gps = [
            (float(i.latitude), float(i.longitude))
            for i in cam_items
            if i.latitude is not None and i.longitude is not None
        ]
        if gps:
            lat = sum(a for a, _ in gps) / len(gps)
            lon = sum(b for _, b in gps) / len(gps)
        elif opt.latitude is not None and opt.longitude is not None:
            lat, lon = opt.latitude, opt.longitude
        else:
            skipped["no_location"] += len(cam_items)
            continue
        lat, lon = round(lat, opt.round_coords), round(lon, opt.round_coords)
        points.append((lat, lon))
        key = hashlib.sha256(f"{col.source_folder}|{camera}".encode()).hexdigest()[:10]
        deployment_id = f"{_slug(camera or col.name)}-{key}"
        stamps = [_aware(i.captured_at, tz) for i in cam_items if i.captured_at is not None]
        times += stamps
        deployments.append(
            {
                "deploymentID": deployment_id,
                "locationID": camera or col.name,
                "locationName": camera or col.name,
                "latitude": lat,
                "longitude": lon,
                "coordinateUncertainty": uncertainty,
                # Studio does not know when the camera was set up, so the deployment spans
                # the first and last image.
                "deploymentStart": min(stamps).isoformat(timespec="seconds"),
                "deploymentEnd": max(stamps).isoformat(timespec="seconds"),
                "deploymentComments": "Start and end are the first and last image's time.",
            }
        )
        ordered = sorted(
            cam_items, key=lambda i: (_aware(i.captured_at or opt.created, tz), i.filename)
        )
        for item in ordered:
            if item.captured_at is None:
                continue
            stamp = _stamp(item.captured_at, tz)
            media_id = hashlib.sha256(f"{item.path}|{item.captured_at.isoformat()}".encode())
            mid = media_id.hexdigest()[:20]
            media.append(
                {
                    "mediaID": mid,
                    "deploymentID": deployment_id,
                    "timestamp": stamp,
                    "filePath": _relative_path(item.path, col.source_folder),
                    "filePublic": False,
                    "fileName": item.filename,
                    "fileMediatype": _mediatype(item.filename),
                    **(
                        {
                            "mediaComments": (
                                f"Frame at {item.clip_time or 0:.1f} s of video clip "
                                f"{_relative_path(item.clip_path, col.source_folder)}"
                            )
                        }
                        if item.clip_path
                        else {}
                    ),
                }
            )
            pred = top.get(item.id)  # type: ignore[arg-type]
            if pred is None:
                continue
            review = reviews.get(item.id)  # type: ignore[arg-type]
            status = review.status if review else ReviewStatus.unreviewed
            label = (
                review.override_label
                if review and status == ReviewStatus.overridden and review.override_label
                else pred.label
            )
            obs_type, taxon = classify(label)
            obs: dict[str, object] = {
                "observationID": f"{mid}-1",
                "deploymentID": deployment_id,
                "mediaID": mid,
                "eventStart": stamp,
                "eventEnd": stamp,
                "observationLevel": "media",
                "observationType": obs_type,
                "observationTags": f"reviewStatus:{status.value}",
            }
            if taxon and "scientificName" in taxon:
                name = taxon["scientificName"]
                obs["scientificName"] = name
                entry = taxa.setdefault(name, {"scientificName": name})
                if taxon.get("taxonRank") in _RANKS:
                    entry["taxonRank"] = taxon["taxonRank"]
                if taxon.get("vernacularName"):
                    entry["vernacularNames"] = {"eng": taxon["vernacularName"]}
            elif taxon and taxon.get("vernacularName"):
                obs["observationComments"] = f"Common name: {taxon['vernacularName']}"
            if review and review.reviewer_note:
                note = review.reviewer_note.strip()
                prev = obs.get("observationComments")
                obs["observationComments"] = f"{prev}. {note}" if prev else note
            if obs_type == "animal":
                box = _bbox(pred.bbox_json)
                if box:
                    obs["bboxX"], obs["bboxY"], obs["bboxWidth"], obs["bboxHeight"] = box
            if review and status in _HUMAN_REVIEW:
                obs["classificationMethod"] = "human"
                if review.reviewer_name:
                    obs["classifiedBy"] = review.reviewer_name
                    if review.reviewer_name not in contributors:
                        contributors.append(review.reviewer_name)
                obs["classificationTimestamp"] = _stamp(review.updated_at, UTC)
            else:
                obs["classificationMethod"] = "machine"
                obs["classifiedBy"] = f"SpeciesNet {pred.model_version or ''}".strip()
                obs["classificationProbability"] = round(float(pred.confidence), 4)
            observations.append(obs)

    if not media:
        raise NothingToExport(
            "no image has both a capture time and a location: add a latitude and longitude"
        )

    tables = {"deployments": deployments, "media": media, "observations": observations}
    descriptor = _descriptor(col, opt, points, times, taxa, contributors, skipped)
    return descriptor, tables, skipped


def _descriptor(
    col: Collection,
    opt: CamtrapOptions,
    points: list[tuple[float, float]],
    times: list[datetime],
    taxa: dict[str, dict[str, object]],
    reviewers: list[str],
    skipped: dict[str, int],
) -> dict[str, object]:
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    if len(points) == 1 or (min(lats) == max(lats) and min(lons) == max(lons)):
        spatial: dict[str, object] = {"type": "Point", "coordinates": [lons[0], lats[0]]}
    else:
        w, e, s, n = min(lons), max(lons), min(lats), max(lats)
        spatial = {
            "type": "Polygon",
            "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
        }
    names = [n for n in [(opt.contributor or "").strip(), *reviewers] if n]
    contributors = [
        {"title": n, "role": "contact" if i == 0 and opt.contributor else "contributor"}
        for i, n in enumerate(dict.fromkeys(names))
    ] or [{"title": "Unknown", "role": "contributor"}]
    left_out = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in skipped.items() if n)
    description = (
        f"Camera-trap images from the collection '{col.name}', classified by SpeciesNet and "
        "reviewed in SpeciesNet Studio. Media files are not included: media.filePath is "
        "relative to the collection's folder."
    )
    if left_out:
        description += f" Images left out: {left_out}."
    return {
        "profile": PROFILE,
        "name": _slug(col.name),
        "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"speciesnet-studio:{col.source_folder}")),
        "created": opt.created.isoformat(timespec="seconds"),
        "title": col.name,
        "description": description,
        "contributors": contributors,
        **(
            {"licenses": [{"name": opt.license, "path": LICENSES[opt.license], "scope": "data"}]}
            if opt.license
            else {}
        ),
        "sources": [
            {
                "title": "SpeciesNet Studio",
                "path": "https://github.com/arunrajiah/speciesnet-studio",
                "version": STUDIO_VERSION,
            }
        ],
        "project": {
            "title": col.name,
            # Studio does not know the study design; change these before publishing if needed.
            "samplingDesign": "opportunistic",
            "captureMethod": ["activityDetection"],
            "individualAnimals": False,
            "observationLevel": ["media"],
        },
        "coordinatePrecision": round(10**-opt.round_coords, opt.round_coords),
        "spatial": spatial,
        "temporal": {
            "start": min(times).date().isoformat(),
            "end": max(times).date().isoformat(),
        },
        "taxonomic": [taxa[k] for k in sorted(taxa)],
        "resources": [
            {
                "name": name,
                "path": f"{name}.csv",
                "profile": "tabular-data-resource",
                "format": "csv",
                "mediatype": "text/csv",
                "encoding": "utf-8",
                "schema": f"{_BASE}/{name}-table-schema.json",
            }
            for name in TABLES
        ],
    }


def to_zip(descriptor: dict[str, object], tables: dict[str, list[dict[str, object]]]) -> bytes:
    """The data package as a zip: datapackage.json plus one CSV per table."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("datapackage.json", json.dumps(descriptor, indent=2, ensure_ascii=False))
        for name, fields in TABLES.items():
            z.writestr(f"{name}.csv", _csv(fields, tables[name]))
    return buf.getvalue()
