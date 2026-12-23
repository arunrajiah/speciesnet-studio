"""Camtrap DP export: tables, descriptor and the download endpoint."""

import csv
import io
import json
import re
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine
from test_wdx import CHITAL, LEOPARD

from app.db import get_session
from app.main import create_app
from app.models.collection import Collection
from app.models.item import Item
from app.models.prediction import Prediction
from app.models.review import ReviewRecord, ReviewStatus
from app.services.camtrap_dp import (
    DEPLOYMENT_FIELDS,
    MEDIA_FIELDS,
    OBSERVATION_FIELDS,
    PROFILE,
    CamtrapOptions,
    NothingToExport,
    _relative_path,
    build_package,
    classify,
    to_zip,
)

CREATED = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)


def _seed(session: Session) -> int:
    """Two camera folders: cam07 has GPS on one image, cam09 has none."""
    col = Collection(name="Kabini survey", source_folder="/data/kabini")
    session.add(col)
    session.commit()
    session.refresh(col)
    assert col.id is not None
    rows = [
        # (path, label, confidence, status, override, gps, note)
        ("cam07/a.jpg", LEOPARD, 0.93, ReviewStatus.confirmed, None, (11.58123, 76.54321), "pug"),
        ("cam07/b.jpg", LEOPARD, 0.61, ReviewStatus.overridden, CHITAL, None, None),
        ("cam07/c.jpg", CHITAL, 0.88, ReviewStatus.flagged, None, None, None),
        ("cam07/d.jpg", CHITAL, 0.97, None, None, None, None),
        ("cam09/e.JPG", "f1f2;;;;;;human", 0.99, ReviewStatus.confirmed, None, None, None),
        ("cam09/f.png", "f3f4;;;;;;blank", 0.99, ReviewStatus.confirmed, None, None, None),
        ("cam09/g.tif", "elephant", 0.80, ReviewStatus.overridden, "elephant", None, None),
    ]
    for i, (rel, label, conf, status, override, gps, note) in enumerate(rows):
        item = Item(
            collection_id=col.id,
            filename=rel.split("/")[-1],
            path=f"/data/kabini/{rel}",
            captured_at=datetime(2026, 9, 14 + i // 4, 5, 40 + i),
            latitude=gps[0] if gps else None,
            longitude=gps[1] if gps else None,
        )
        session.add(item)
        session.commit()
        session.refresh(item)
        session.add(
            Prediction(
                item_id=item.id,
                label=label,
                confidence=conf,
                bbox_json="[0.41, 0.33, 0.22, 0.29]",
                model_version="4.0.1a",
            )
        )
        if status is not None:
            session.add(
                ReviewRecord(
                    item_id=item.id,
                    status=status,
                    override_label=override,
                    reviewer_note=note,
                    reviewer_name="Ranger A",
                    updated_at=datetime(2026, 9, 20, 10, 0),
                )
            )
        session.commit()
    return col.id


def _opt(**kw: object) -> CamtrapOptions:
    base: dict[str, object] = {
        "latitude": 11.9,
        "longitude": 76.2,
        "utc_offset": "+05:30",
        "created": CREATED,
    }
    base.update(kw)
    return CamtrapOptions(**base)  # type: ignore[arg-type]


def test_classify() -> None:
    assert classify(LEOPARD) == (
        "animal",
        {"scientificName": "Panthera pardus", "taxonRank": "species", "vernacularName": "leopard"},
    )
    assert classify("f1f2;;;;;;human") == ("human", None)
    assert classify("blank") == ("blank", None)
    assert classify("vehicle") == ("vehicle", None)
    assert classify("x;;;;;;animal") == ("animal", None)
    assert classify("no_cv_result") == ("unclassified", None)
    assert classify(None) == ("unclassified", None)


def test_reviewed_images_by_camera_folder(session: Session) -> None:
    col_id = _seed(session)
    descriptor, tables, skipped = build_package(session, col_id, _opt())

    assert skipped == {"unreviewed": 1, "no_time": 0, "no_location": 0}
    deps = {d["locationName"]: d for d in tables["deployments"]}
    assert set(deps) == {"cam07", "cam09"}
    # cam07 uses the GPS of its image, rounded; cam09 has none, so it takes the given location.
    assert (deps["cam07"]["latitude"], deps["cam07"]["longitude"]) == (11.58, 76.54)
    assert (deps["cam09"]["latitude"], deps["cam09"]["longitude"]) == (11.9, 76.2)
    assert deps["cam07"]["coordinateUncertainty"] == 1110
    assert deps["cam07"]["deploymentStart"] == "2026-09-14T05:40:00+05:30"
    assert deps["cam07"]["deploymentEnd"] == "2026-09-14T05:42:00+05:30"

    media = {m["fileName"]: m for m in tables["media"]}
    assert set(media) == {"a.jpg", "b.jpg", "c.jpg", "e.JPG", "f.png", "g.tif"}
    assert media["a.jpg"]["filePath"] == "cam07/a.jpg"
    assert media["a.jpg"]["filePublic"] is False
    assert media["f.png"]["fileMediatype"] == "image/png"
    assert media["g.tif"]["fileMediatype"] == "image/tiff"
    assert media["e.JPG"]["fileMediatype"] == "image/jpeg"

    obs = {o["mediaID"]: o for o in tables["observations"]}
    by_file = {m["fileName"]: obs[m["mediaID"]] for m in tables["media"]}  # type: ignore[index]
    a, b, c = by_file["a.jpg"], by_file["b.jpg"], by_file["c.jpg"]
    assert a["observationType"] == "animal"
    assert a["scientificName"] == "Panthera pardus"
    assert a["classificationMethod"] == "human"
    assert a["classifiedBy"] == "Ranger A"
    assert a["classificationTimestamp"] == "2026-09-20T10:00:00+00:00"
    assert "classificationProbability" not in a
    assert a["observationComments"] == "pug"
    assert (a["bboxX"], a["bboxY"], a["bboxWidth"], a["bboxHeight"]) == (0.41, 0.33, 0.22, 0.29)
    assert a["eventStart"] == a["eventEnd"] == "2026-09-14T05:40:00+05:30"
    assert a["observationLevel"] == "media"
    # An override is the reviewer's identification.
    assert b["scientificName"] == "Axis axis"
    assert b["classificationMethod"] == "human"
    # A flagged image keeps the machine's identification and says it was flagged.
    assert c["classificationMethod"] == "machine"
    assert c["classifiedBy"] == "SpeciesNet 4.0.1a"
    assert c["classificationProbability"] == 0.88
    assert c["observationTags"] == "reviewStatus:flagged"
    assert by_file["e.JPG"]["observationType"] == "human"
    assert "bboxX" not in by_file["e.JPG"]
    assert by_file["f.png"]["observationType"] == "blank"
    # A free-text common name has no scientific name; it is kept as a comment.
    g = by_file["g.tif"]
    assert g["observationType"] == "animal"
    assert "scientificName" not in g
    assert g["observationComments"] == "Common name: elephant"

    assert descriptor["profile"] == PROFILE
    assert descriptor["coordinatePrecision"] == 0.01
    assert descriptor["temporal"] == {"start": "2026-09-14", "end": "2026-09-15"}
    assert descriptor["taxonomic"] == [
        {
            "scientificName": "Axis axis",
            "taxonRank": "species",
            "vernacularNames": {"eng": "chital"},
        },
        {
            "scientificName": "Panthera pardus",
            "taxonRank": "species",
            "vernacularNames": {"eng": "leopard"},
        },
    ]
    assert descriptor["contributors"] == [{"title": "Ranger A", "role": "contributor"}]
    assert descriptor["spatial"]["type"] == "Polygon"  # type: ignore[index]
    project = descriptor["project"]
    assert isinstance(project, dict)
    assert project["observationLevel"] == ["media"]
    assert [r["name"] for r in descriptor["resources"]] == [  # type: ignore[attr-defined]
        "deployments",
        "media",
        "observations",
    ]


def test_unreviewed_included_as_machine(session: Session) -> None:
    col_id = _seed(session)
    _, tables, skipped = build_package(session, col_id, _opt(reviewed_only=False))
    assert skipped["unreviewed"] == 0
    assert len(tables["media"]) == 7
    d = next(o for o in tables["observations"] if o["observationTags"] == "reviewStatus:unreviewed")
    assert d["classificationMethod"] == "machine"
    assert d["classificationProbability"] == 0.97


def test_contributor_comes_first(session: Session) -> None:
    col_id = _seed(session)
    descriptor, _, _ = build_package(session, col_id, _opt(contributor="Kabini Trust"))
    assert descriptor["contributors"] == [
        {"title": "Kabini Trust", "role": "contact"},
        {"title": "Ranger A", "role": "contributor"},
    ]


def test_folder_without_location_is_left_out(session: Session) -> None:
    col_id = _seed(session)
    descriptor, tables, skipped = build_package(
        session, col_id, _opt(latitude=None, longitude=None)
    )
    assert skipped["no_location"] == 3
    assert {d["locationName"] for d in tables["deployments"]} == {"cam07"}
    assert descriptor["spatial"] == {"type": "Point", "coordinates": [76.54, 11.58]}
    assert "3 no location" in str(descriptor["description"])


def test_nothing_to_export(session: Session) -> None:
    col = Collection(name="empty", source_folder="/tmp")
    session.add(col)
    session.commit()
    session.refresh(col)
    assert col.id is not None
    with pytest.raises(NothingToExport):
        build_package(session, col.id, _opt())
    session.add(Item(collection_id=col.id, filename="x.jpg", path="/tmp/x.jpg"))
    session.commit()
    with pytest.raises(NothingToExport):
        build_package(session, col.id, _opt(reviewed_only=False))


def _read(data: bytes) -> tuple[dict[str, object], dict[str, list[dict[str, str]]]]:
    z = zipfile.ZipFile(io.BytesIO(data))
    assert sorted(z.namelist()) == [
        "datapackage.json",
        "deployments.csv",
        "media.csv",
        "observations.csv",
    ]
    descriptor = json.loads(z.read("datapackage.json"))
    tables = {
        name: list(csv.DictReader(io.StringIO(z.read(f"{name}.csv").decode())))
        for name in ("deployments", "media", "observations")
    }
    return descriptor, tables


def test_zip_columns_follow_the_schemas(session: Session) -> None:
    col_id = _seed(session)
    descriptor, tables, _ = build_package(session, col_id, _opt())
    _, read = _read(to_zip(descriptor, tables))
    for name, fields in (
        ("deployments", DEPLOYMENT_FIELDS),
        ("media", MEDIA_FIELDS),
        ("observations", OBSERVATION_FIELDS),
    ):
        assert list(read[name][0].keys()) == fields
    assert read["media"][0]["filePublic"] == "false"
    # Every observation points at a media row and a deployment in the package.
    media_ids = {m["mediaID"] for m in read["media"]}
    dep_ids = {d["deploymentID"] for d in read["deployments"]}
    for o in read["observations"]:
        assert o["mediaID"] in media_ids
        assert o["deploymentID"] in dep_ids


@pytest.fixture()
def client_and_session() -> Iterator[tuple[TestClient, Session]]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    app = create_app()

    def override() -> Iterator[Session]:
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = override
    with Session(engine) as s:
        yield TestClient(app), s


def test_export_endpoint(client_and_session: tuple[TestClient, Session]) -> None:
    c, s = client_and_session
    col_id = _seed(s)
    res = c.get(
        f"/api/collections/{col_id}/export",
        params={
            "format": "camtrap-dp",
            "latitude": 11.9,
            "longitude": 76.2,
            "utc_offset": "+05:30",
            "contributor": "Kabini Trust",
        },
    )
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/zip"
    assert "camtrap_dp.zip" in res.headers["content-disposition"]
    assert res.headers["x-export-skipped"] == "unreviewed=1,no_time=0,no_location=0"
    descriptor, tables = _read(res.content)
    assert descriptor["title"] == "Kabini survey"
    assert len(tables["media"]) == 6

    empty = c.get(
        f"/api/collections/{col_id}/export", params={"format": "camtrap-dp", "round_coords": 9}
    )
    assert empty.status_code == 400


def test_relative_path_matches_the_profile() -> None:
    pattern = re.compile(r"^(?=^[^./~])(^((?!\.{2}).)*$).*$")  # media.filePath, 1.0.1
    root = "/data/kabini"
    cases = {
        "/data/kabini/cam1/IMG_1.JPG": "cam1/IMG_1.JPG",
        "/data/kabini/.cam1/IMG_1.JPG": "cam1/IMG_1.JPG",
        "/data/kabini/~cam/IMG_1.JPG": "cam/IMG_1.JPG",
        "/data/kabini/cam2/img..1.jpg": "cam2/img.1.jpg",
        "/elsewhere/IMG_9.JPG": "IMG_9.JPG",
        "/data/kabini/../x/.IMG.JPG": "IMG.JPG",
    }
    for path, want in cases.items():
        got = _relative_path(path, root)
        assert got == want, path
        assert pattern.match(got), got


def test_license(session: Session) -> None:
    col_id = _seed(session)
    descriptor, _, _ = build_package(session, col_id, _opt())
    assert "licenses" not in descriptor
    descriptor, _, _ = build_package(session, col_id, _opt(license="CC0-1.0"))
    assert descriptor["licenses"] == [
        {
            "name": "CC0-1.0",
            "path": "https://creativecommons.org/publicdomain/zero/1.0/",
            "scope": "data",
        }
    ]


def test_export_endpoint_rejects_unknown_license(
    client_and_session: tuple[TestClient, Session],
) -> None:
    c, s = client_and_session
    col_id = _seed(s)
    res = c.get(
        f"/api/collections/{col_id}/export",
        params={"format": "camtrap-dp", "latitude": 11.9, "longitude": 76.2, "license": "MIT"},
    )
    assert res.status_code == 400


def test_video_frames_belong_to_their_clips_camera(session: Session) -> None:
    """A frame from a clip is filed under the clip's camera folder, with a note."""
    col_id = _seed(session)
    frame = Item(
        collection_id=col_id,
        filename="CLIP0001_abcd1234_f01.jpg",
        path=f"/data/frames/{col_id}/CLIP0001_abcd1234_f01.jpg",
        captured_at=datetime(2026, 9, 16, 6, 0, 1),
        clip_path="/data/kabini/cam09/CLIP0001.AVI",
        clip_time=1.0,
    )
    session.add(frame)
    session.commit()
    session.refresh(frame)
    session.add(Prediction(item_id=frame.id, label=LEOPARD, confidence=0.9))
    session.add(ReviewRecord(item_id=frame.id, status=ReviewStatus.confirmed))
    session.commit()

    _, tables, _ = build_package(session, col_id, _opt())
    row = next(m for m in tables["media"] if m["fileName"] == frame.filename)
    deployment = next(d for d in tables["deployments"] if d["deploymentID"] == row["deploymentID"])
    assert deployment["locationName"] == "cam09"
    assert row["filePath"] == frame.filename
    assert row["mediaComments"] == "Frame at 1.0 s of video clip cam09/CLIP0001.AVI"
