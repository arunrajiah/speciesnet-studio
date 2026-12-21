import asyncio
import json
import logging
import os
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, WebSocket
from sqlmodel import Session

from app.adapters.speciesnet_adapter import SpeciesNetAdapter
from app.adapters.subprocess_adapter import SubprocessAdapter
from app.config import load_config
from app.db import engine, get_session
from app.repositories.collections import get_collection
from app.services.ingestion import frames_dir_for
from app.services.jobs import create_job, get_job, update_job
from app.services.results_parser import parse_predictions_json, persist_predictions

PREDICTIONS_DIR = os.environ.get("PREDICTIONS_DIR", "./data/predictions")

logger = logging.getLogger(__name__)

router = APIRouter(tags=["inference"])


def _has_images(folder: str) -> bool:
    """Return True when *folder* exists and holds at least one JPEG."""
    if not os.path.isdir(folder):
        return False
    return any(name.lower().endswith(".jpg") for name in os.listdir(folder))


def _run_inference_task(job_id: str, collection_id: int, folder: str) -> None:
    """Background task: run adapter, parse results, persist predictions."""
    update_job(job_id, status="running", stage="starting")
    os.makedirs(PREDICTIONS_DIR, exist_ok=True)
    output_json = os.path.join(PREDICTIONS_DIR, f"job_{job_id}.json")

    config = load_config()
    _DEFAULT_CMD = ["echo", "configure me — see config/inference.yaml"]
    if config.get("adapter") == "speciesnet":
        adapter: SubprocessAdapter | SpeciesNetAdapter = SpeciesNetAdapter(
            model_name=config.get("speciesnet_model"),
            country=config.get("speciesnet_country"),
            geofence=bool(config.get("speciesnet_geofence", True)),
        )
    elif config.get("adapter_command") == _DEFAULT_CMD:
        update_job(
            job_id,
            status="failed",
            error=(
                "Inference is not configured. "
                "Open config/inference.yaml and set adapter: speciesnet "
                "(requires: uv pip install 'speciesnet-studio-backend[speciesnet]') "
                "or configure a subprocess adapter. "
                "See QUICKSTART.md for step-by-step instructions."
            ),
            finished_at=datetime.now(UTC).isoformat(),
        )
        return
    else:
        adapter = SubprocessAdapter(config.get("adapter_command", ["echo", "no-op"]))

    def on_progress(progress: dict[str, object]) -> None:
        update_job(
            job_id,
            stage="inferring",
            current=progress.get("current", 0),
            total=progress.get("total", 0),
        )

    # Frames taken from video clips live outside the source folder, so they get a
    # second pass of the same adapter.
    frames_dir = frames_dir_for(collection_id)
    passes = [(folder, output_json)]
    if _has_images(frames_dir):
        passes.append((frames_dir, os.path.join(PREDICTIONS_DIR, f"job_{job_id}_frames.json")))

    try:
        for pass_folder, pass_json in passes:
            # Write an empty predictions file so the parser has something to read
            # even if the adapter doesn't write one (e.g. the placeholder echo command)
            if not os.path.exists(pass_json):
                with open(pass_json, "w") as fh:
                    json.dump({"predictions": []}, fh)

            adapter.run(pass_folder, pass_json, on_progress)

            update_job(job_id, stage="parsing")
            parsed = parse_predictions_json(pass_json)

            update_job(job_id, stage="persisting")
            with Session(engine) as session:
                persist_predictions(session, collection_id, parsed)

        update_job(
            job_id,
            status="completed",
            stage="done",
            finished_at=datetime.now(UTC).isoformat(),
        )
    except Exception as exc:
        logger.exception("Inference job %s failed", job_id)
        update_job(
            job_id,
            status="failed",
            error=str(exc),
            finished_at=datetime.now(UTC).isoformat(),
        )


@router.post("/api/collections/{collection_id}/inference")
def start_inference(
    collection_id: int,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
) -> dict[str, str]:
    """Kick off an inference job for a collection."""
    col = get_collection(session, collection_id)
    if col is None:
        raise HTTPException(status_code=404, detail="Collection not found")

    job_id = create_job()
    background_tasks.add_task(_run_inference_task, job_id, collection_id, col.source_folder)
    return {"job_id": job_id}


@router.get("/api/jobs/{job_id}")
def get_job_status(job_id: str) -> dict[str, object]:
    """Return the current state of a job."""
    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.websocket("/ws/jobs/{job_id}")
async def job_progress_ws(websocket: WebSocket, job_id: str) -> None:
    """Stream job state over WebSocket until the job reaches a terminal state."""
    await websocket.accept()
    try:
        while True:
            job = get_job(job_id)
            if job is None:
                await websocket.send_json({"error": "job not found"})
                break
            await websocket.send_json(job)
            if job.get("status") in ("completed", "failed"):
                break
            await asyncio.sleep(1)
    except Exception:
        logger.exception("WebSocket error for job %s", job_id)
    finally:
        await websocket.close()
