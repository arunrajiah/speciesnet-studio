# Changelog

All notable changes to SpeciesNet Studio are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Camera-trap video**: MP4, MOV, AVI, MKV, M4V, MTS and WMV clips in a collection are turned into still frames (one every 2 seconds, at most 10 per clip, set with `VIDEO_FRAME_EVERY_SECONDS` and `VIDEO_MAX_FRAMES`). Frames go through the detector like photos, show where in the clip they were taken, and with **Bursts** on a whole clip is reviewed at once. Frames are stored in `FRAMES_DIR` and served at `/frames`. Needs ffmpeg, which is now in both Docker images.
- Items carry `clip_name` and `clip_time`, and sequences carry `clip`, when they come from a video clip.

## [0.5.0] - 2026-12-21

### Added

- **WDX export** (`format=wdx`, NDJSON) and **Send to Wildlife Network** (`POST /api/collections/{id}/send-wdx`): reviewed results go to the open Wildlife Network map at wlnw.org with the review decision, the bounding box and the model pipeline. Blank, human and vehicle images are never included, locations are rounded to about 1 km.
- **Saved Wildlife Network settings** (`GET`/`PUT /api/settings/wildnetwork`): the key, location and clock offset are remembered, so sending is one click. The key is never returned by the API.
- **Automatic sending**: when switched on, every review decision (single, batch or auto-approve) is sent to Wildlife Network in the background with the saved settings.
- **Camtrap DP export** (`format=camtrap-dp`): a Camtrap DP 1.0.1 data package (zip) for GBIF and other biodiversity databases, with one deployment per camera folder, one row per image and one observation per image. The Export dialog asks who publishes the package and which licence applies (CC BY 4.0, CC0 or CC BY-NC 4.0).
- **Burst review**: photos a camera took within a minute of each other are grouped into a burst (`GET /api/collections/{id}/sequences`) and can be approved, flagged or given one species together. A species set for a burst goes to its animal photos only; blank, human and vehicle photos keep their own label.

### Changed

- WildNetwork is now Wildlife Network, at wlnw.org. The Export tab, messages and default upload address use the new name and domain. Saved settings that point at the old address move to the new one automatically (the old address still accepts uploads).
- SpeciesNet inference needs Python 3.11 or 3.12 (`requires-python = ">=3.11,<3.13"`).

### Fixed

- SpeciesNet runs again: ml-dtypes 0.5.4 fixes `module 'ml_dtypes' has no attribute 'float4_e2m1fn'` when the model loads.
- Both Docker images include the OpenCV system libraries (`libgl1`, `libglib2.0-0`) that SpeciesNet's detector needs.
- The backend image starts again: dependencies install into the system Python and the uv version is pinned.

### Security

- Updated Pillow, Starlette, urllib3, GitPython, torch and React Router to versions without known vulnerabilities.
- Updated the frontend build tools (Vite, PostCSS, cross-spawn and others) and regenerated the lockfile, which leaves no open Dependabot alerts.

## [0.4.0] - 2026-06-13

### Added

- **iNaturalist species lookup**: the label picker in review shows the collection's own labels first, then live species suggestions from iNaturalist with the scientific name beside each.
- **Wildlife Insights CSV export** (`format=wi-csv`): a third tab in the Export dialog.
- **Date range filter**: From and To dates in the filter sidebar (`captured_after` / `captured_before` on `GET /api/collections/{id}/items`), kept in the URL like the other filters.
- **Auto-review of blank frames**: `include_blank_labels` approves blank, human and vehicle frames whatever their confidence.

### Fixed

- Auto-review records the reviewer's name on every approved item and checks that the minimum confidence is valid.
- Auto-review no longer skipped all wildlife when blank labels were used as a filter.
- Dragging the auto-review confidence slider no longer sends a preview request on every tick.
- Batch review checks all items in one query instead of one per item.

## [0.3.0] — 2026-05-01

### Added

- **Import predictions** — paste a path to an existing SpeciesNet `predictions.json` and import it into any collection without re-running inference; backed by `POST /api/collections/{id}/import-predictions`
- **Auto-review** — bulk-approve high-confidence predictions in one click; configure minimum confidence threshold, restrict to specific species labels, and optionally limit to unreviewed images only; live preview count before committing; backed by `GET /api/collections/{id}/auto-review/preview` and `POST /api/collections/{id}/auto-review`
- **Reviewer attribution** — set your name once via the new **Set name** button in the collection header; name is stored in `localStorage` and attached to every review record; shown in the review status indicator on the item detail view; `reviewer_name` field added to `ReviewRecord` model and migration
- **Reviewers breakdown in stats bar** — pill list of all reviewers and their review counts alongside the existing status pills
- **Map view** — toggle between gallery and map in the collection header; color-coded map pins (green = confirmed, blue = overridden, amber = flagged, grey = unreviewed); popups show thumbnail, top label, confidence, and a direct link to the review page; auto-fits bounds to all geotagged images; empty state for collections without GPS data; backed by `GET /api/collections/{id}/geo-items`
- **`reviewer_name` in exports** — CSV and JSON exports now include a `reviewer_name` column/field alongside existing review fields

### Changed

- Map view code-split with `React.lazy` + `Suspense` — Leaflet CSS/JS (~172 kB) loads only when the map tab is first opened
- Filter sidebar and Select button are hidden in map view (not applicable to map navigation)

### Fixed

- Batch review now records `reviewer_name` on each bulk-approved/flagged item

### Tests

- Test count 30 → 30 (map view and import-predictions covered by existing integration tests)

## [0.2.0] — 2026-04-23

### Added

- **Stats bar** — per-collection progress bar and pill counts (confirmed / overridden / flagged / unreviewed) with average confidence, shown in the collection header
- **Batch review** — Select mode in the gallery lets you checkbox-pick multiple images and Approve all or Flag all in one action; backed by `POST /api/items/batch-review`
- **MegaDetector adapter** — `MegaDetectorAdapter` runs `run_detector_batch.py` via subprocess with stdout/stderr progress streaming
- **Alembic database migrations** — `alembic upgrade head` runs automatically on startup; three-path logic handles fresh installs, pre-alembic databases, and normal upgrades without data loss
- **QUICKSTART.md** — end-to-end guide covering Docker, local dev, inference configuration, review workflow, batch actions, export, and the upgrade path from v0.1.0
- **PR automation workflow** — auto-labelling, size labels, auto-review-request, and a welcome comment for first-time contributors
- **CODEOWNERS** — all PRs require `@arunrajiah` approval before merge
- **ruff / mypy config in pyproject.toml** — explicit `[tool.ruff]`, `[tool.ruff.lint]`, `[tool.ruff.format]`, and `[tool.mypy]` sections

### Fixed

- `full_image_url` now correctly resolves subdirectory-aware paths via `pathlib.Path.relative_to()`
- Radix UI `<Select>` crash when value is an empty string — replaced with `__all__` sentinel
- Backend Dockerfile now uses `uv sync --frozen` with the lockfile; `websockets` and `alembic` packages added
- Vite proxy rewrites corrected so `/api`, `/ws`, `/thumbs`, `/images`, and `/health` all forward correctly in development
- All ruff lint failures in autogenerated Alembic migration files resolved (`F821`, `UP007`, `UP035`, `I001`)

### Tests

- Test count 19 → 30; new: `test_stats.py` (4 unit tests) and `test_batch_review.py` (7 tests)

## [0.1.0] — 2026-04-20

### Added

**Ingest**
- Collections — create named collections pointing at local image folders; delete cascades items and predictions
- Recursive folder walk for JPG, JPEG, PNG, TIF/TIFF
- EXIF extraction: capture datetime and GPS latitude/longitude via Pillow
- 300 px thumbnail generation at import time
- Background ingestion with in-memory progress tracking

**Infer**
- Pluggable `InferenceAdapter` protocol — any callable that accepts `(folder, output_json, on_progress)` can be wired in
- `SubprocessAdapter` — runs any CLI tool, parses `X/Y` and JSON progress lines from stdout
- `SpeciesNetAdapter` — calls the SpeciesNet Python API directly; activate with `adapter: speciesnet` in `config/inference.yaml`
- In-memory job registry with `pending → running → completed/failed` state machine
- WebSocket endpoint (`/ws/jobs/{id}`) streaming job state every second until terminal
- Predictions parser for SpeciesNet JSON output schema; persists label, confidence, bbox, model version per detection

**Review**
- Items API: list with filters (species label, confidence range, review status, filename search), single-item detail, distinct labels
- Virtualized thumbnail gallery via `@tanstack/react-virtual` — smooth rendering at 10 000+ images
- Confidence badge overlay: green ≥ 80 %, amber 50–79 %, red < 50 %, grey for blank/human/vehicle
- Review status dot overlay per thumbnail (confirmed, overridden, flagged)
- Full-res detail view with bounding box canvas overlay (`<canvas>` over `<img>`)
- Predictions sidebar ranked by confidence with model version
- Review controls: Approve / Override / Flag / Clear with label combobox and reviewer note textarea
- Keyboard shortcuts: **A** approve · **O** override · **R** flag · **B** clear · **← →** navigate
- Review status upserted per image (one record per item, update-in-place)
- Filter sidebar: species chips, confidence range slider, review status select, filename search
- Filter state synced to URL query params (bookmarkable, shareable)
- Dark mode with system default, toggleable; powered by `next-themes`

**Export**
- `GET /api/collections/{id}/export?format=csv` — CSV with filename, top label, confidence, review status, override label, reviewer note
- `GET /api/collections/{id}/export?format=json` — same fields as JSON array
- Frontend Export dialog with format tabs and one-click download

**Platform**
- FastAPI backend with SQLite persistence via SQLModel; SQLite file at `./data/app.db`
- Static file serving for thumbnails (`/thumbs`) and full-res images (`/images`)
- React 18 + TypeScript + Vite + Tailwind CSS v3 + shadcn/ui (slate base)
- Docker Compose: one-command startup; Vite dev server proxies `/api` to FastAPI
- `ghcr.io/arunrajiah/speciesnet-studio-{backend,frontend}` images published on each tag push
- GitHub Actions CI: backend (ruff, mypy, pytest) + frontend (eslint, tsc, vite build)
- GitHub Actions release: tag-triggered GitHub Release + multi-arch Docker image build
- `justfile` with `dev`, `build`, `test`, `lint`, `format` targets
- Apache 2.0 license; third-party attributions in NOTICE

### Changed

- Project name updated throughout from `studio-backend` → `speciesnet-studio-backend`

### Fixed

- `StaticFiles` mount uses `check_dir=False` so tests pass before data directories are created

[Unreleased]: https://github.com/arunrajiah/speciesnet-studio/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/arunrajiah/speciesnet-studio/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/arunrajiah/speciesnet-studio/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/arunrajiah/speciesnet-studio/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/arunrajiah/speciesnet-studio/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/arunrajiah/speciesnet-studio/releases/tag/v0.1.0
