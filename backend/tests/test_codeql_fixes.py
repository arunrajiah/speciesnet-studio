"""Endpoint checks for sending WDX events and the predictions import path check."""

import json
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine
from sqlmodel.pool import StaticPool

from app.db import get_session
from app.main import create_app
from app.models.collection import Collection
from app.services import wdx
from app.services.results_parser import resolve_inside
from app.services.wdx import check_endpoint


def _fake_dns(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    def fake(host: str, port: object, *a: object, **k: object) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


@pytest.mark.parametrize(
    "url",
    [
        "https://wlnw.org/api/v1/events",
        "http://localhost:3100/api/v1/events",
        "http://127.0.0.1:3000/api/v1/events",
        "http://[::1]:3000/api/v1/events",
    ],
)
def test_endpoint_allowed(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    _fake_dns(monkeypatch, "104.21.1.1")
    assert check_endpoint(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://wlnw.org/api/v1/events",
        "ftp://wlnw.org/x",
        "file:///etc/passwd",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/api/v1/events",
        "https://192.168.1.1/",
        "https://[fd00::1]/",
        "https://user:pw@wlnw.org/api/v1/events",
        "http://localhost.evil.example/",
        "http://localhost@evil.example/",
        "https:///nohost",
        "not a url",
    ],
)
def test_endpoint_refused(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    _fake_dns(monkeypatch, "104.21.1.1")
    with pytest.raises(ValueError):
        check_endpoint(url)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "169.254.169.254", "100.64.0.1"])
def test_endpoint_refused_when_dns_points_inside(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _fake_dns(monkeypatch, address)
    with pytest.raises(ValueError, match="private or local"):
        check_endpoint("https://rebind.example/api/v1/events")
    # The syntax-only check used when saving settings does not look the host up.
    assert check_endpoint("https://rebind.example/api/v1/events", resolve=False)


def test_send_checks_endpoint_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_dns(monkeypatch, "169.254.169.254")

    def no_network(*a: object, **k: object) -> None:
        raise AssertionError("request must not be made")

    monkeypatch.setattr(wdx._opener, "open", no_network)
    with pytest.raises(ValueError):
        wdx.send([{"eventId": "x"}], "https://metadata.example/", "key")


@pytest.fixture()
def client_and_session(tmp_path: Path):  # type: ignore[no-untyped-def]
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        app = create_app()
        app.dependency_overrides[get_session] = lambda: session
        yield TestClient(app), session


def test_settings_refuse_hostile_endpoint(client_and_session) -> None:  # type: ignore[no-untyped-def]
    c, _ = client_and_session
    for bad in ("http://localhost.evil.example/", "https://169.254.169.254/", "file:///etc/passwd"):
        res = c.put("/api/settings/wildnetwork", json={"endpoint": bad})
        assert res.status_code == 400, bad
    ok = c.put("/api/settings/wildnetwork", json={"endpoint": "https://wlnw.org/api/v1/events"})
    assert ok.status_code == 200


def test_resolve_inside(tmp_path: Path) -> None:
    root = tmp_path / "photos"
    root.mkdir()
    inside = root / "predictions.json"
    inside.write_text("{}")
    assert resolve_inside(str(inside), [str(root)]) == str(inside.resolve())
    outside = tmp_path / "secret.json"
    outside.write_text("{}")
    for bad in (str(outside), str(root / ".." / "secret.json"), "/etc/passwd"):
        with pytest.raises(ValueError):
            resolve_inside(bad, [str(root)])
    # A sibling folder that shares the prefix is still outside.
    (tmp_path / "photos-other").mkdir()
    with pytest.raises(ValueError):
        resolve_inside(str(tmp_path / "photos-other" / "p.json"), [str(root)])
    # A symlink inside the folder that points outside is refused.
    link = root / "link.json"
    link.symlink_to(outside)
    with pytest.raises(ValueError):
        resolve_inside(str(link), [str(root)])


def test_import_predictions_path_checked(client_and_session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    c, s = client_and_session
    folder = tmp_path / "camera"
    folder.mkdir()
    col = Collection(name="c", source_folder=str(folder))
    s.add(col)
    s.commit()
    s.refresh(col)
    outside = tmp_path / "elsewhere.json"
    outside.write_text(json.dumps({"predictions": []}))
    res = c.post(
        f"/api/collections/{col.id}/import-predictions", json={"predictions_path": str(outside)}
    )
    assert res.status_code == 422 and "inside" in res.json()["detail"]
    good = folder / "predictions.json"
    good.write_text(json.dumps({"predictions": []}))
    res = c.post(
        f"/api/collections/{col.id}/import-predictions", json={"predictions_path": str(good)}
    )
    assert res.status_code == 200, res.text
