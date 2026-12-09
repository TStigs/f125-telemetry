# F1 Telemetry Hub

Real-time **F1 25 & F1 26** UDP telemetry ingestion engine, customizable live Pit Wall dashboard, and post-session race analysis lab — built with **FastAPI**, **SQLite (WAL + Alembic)**, and a **zero-dependency React 19 + TypeScript** frontend.

> Works with PlayStation 5, Xbox, and PC UDP telemetry broadcasts, plus a zero-DB-write offline replay engine for reviewing recorded `.f1udp.gz` sessions without a console running.

<!-- TODO: Add screenshots or a short screen recording GIF before publishing
![Live Pit Wall](docs/media/pitwall.png)
![Telemetry Lab](docs/media/telemetry-lab.png)
-->

## Purpose
This project's purpose is to source, clean, and analyze live telemetry data from a unique source, the F1 25 game. Currently, the project supports several live strategy suggestions and post-race analysis features. 

## Key Features

- **Dual F1 25 / F1 26 Binary UDP Parser:** Custom `ctypes` packet structs with automatic format detection, including 2026 regulation telemetry (Active Aero zones/modes, Overtake Mode, manual Boost mode, 20 Hz MGU-K/ICE kW, 22/24-car grids) and struct-size unit tests.
- **Privacy-First Local Storage & Opt-In Raw Capture:** Records all telemetry, analytics, and single-lap replays in a compact SQLite database (~2 MB/race). Optional lossless `.f1udp.gz` raw captures (~30–180 MB/race for full 24-car replay & offline re-ingestion) default **OFF** and are managed via the in-app **Storage & Replays** tab (disk usage, delete-with-session, download, orphan pruning, `.f1udp.gz` import).
- **Live Pit Wall (20 Hz SSE):** Customizable drag/grid layout with **15 interactive widgets** — **Live Strategy Advisor** (pit call, pit window, top 3 plans, undercut/overcut, SC/VSC discount), 2D track radar with pit-exit rejoin ghost, lap time vs. tyre wear degradation chart, weather evolution & rain crossover alerts, battle closing rates, fuel/ERS strategy console, timing tower, corner tyre wear/temps, pedal trace, car setup strip, and UDP packet diagnostics.
- **Public Read-Only Demo Mode (`F1_DEMO_MODE=1`):** Zero files written to visitor devices — auto-loops a curated shared live broadcast over SSE, locks all mutating API routes (`403`), keeps widget layout customization local in `localStorage`, and surfaces a dismissible guided Demo Tour banner.
- **Post-Session Performance & Strategy Lab:**
  - **What-If Strategy Simulator:** Deterministic fuel-corrected 1/2-stop ranker, interactive pit-lap slider, compound switcher, SC/VSC injection, and synthetic rain-shower crossover testing
  - **Hybrid Boost Optimizer (2D Track Map):** Auto-segmented full-throttle & braking harvest zones, physics `ms / 100 kJ` sensitivity (carry distance, Active Aero low drag, constant-power decay, MGU-K taper/clipping), empirical boosted vs. unboosted lap audit, Pure Lap Time vs. Attack/Defend modes, and wasted-boost hotspot flags
  - **Fuel-Corrected Race Pace vs. Rivals:** Clean-air vs. dirty-air (`<1.5s`) tagging and zero-fuel pace rankings
  - **Tyre Thermal & Wear-Balance Analyzer:** 4-corner surface vs. carcass heatmap, F/R & L/R wear bias, optimal temp bands, and 2D corner lateral-load stress outline
  - Distance-interpolated two-lap telemetry comparison (speed, throttle, brake, steering, gear, delta)
  - Tyre stint timelines, race position charts, penalty/safety-car event feeds, deterministic 0–100 race report cards, Season → Event → Session hierarchy, and CSV/JSON/Parquet exports
- **Flashback Protection:** Automatically truncates rewound telemetry frames (including already-flushed SQLite rows) when an in-game flashback occurs.
- **Zero-Dependency Custom Visualizations:** Only `react` and `react-dom` in frontend runtime dependencies — all SVG traces, track maps, stint timelines, and grid layouts are custom-built.

## Architecture

```text
F1 25 / F1 26 (PS5 / Xbox / PC)
  │  UDP Telemetry (default :20777)
  ▼
DirectTelemetryListener (backend/app/listener.py)
  ├──► RawCaptureWriter (.f1udp.gz lossless framed recordings)
  ├──► SQLite v3 (WAL mode, 23 tables, 3 SQL views, Alembic migrations)
  └──► In-memory 20 Hz snapshot state
         │
         ▼
FastAPI Server (backend/app/main.py)  ◄── CaptureReplayController (in-memory replay)
  ├──► GET /api/live/stream (SSE @ 20 Hz)
  └──► 50 REST endpoints (sessions, laps, compare, tracks, seasons, layouts, listener settings, exports)
         │
         ▼
React 19 + TypeScript + Vite SPA (frontend/)
  └──► Accessible from localhost or any tablet/phone on the same LAN
```

## Project Structure

```text
.
├── backend/
│   ├── alembic/              # Reversible schema migrations
│   ├── alembic.ini
│   ├── app/
│   │   ├── main.py           # FastAPI REST & SSE server
│   │   ├── listener.py       # F1 25/26 UDP parser, batch writer & live state
│   │   ├── models.py         # SQLAlchemy v3 relational schema
│   │   ├── views.py          # Analytical SQL views
│   │   ├── metrics.py        # Deterministic race & track rating formulas
│   │   ├── raw_capture.py    # .f1udp.gz binary capture reader/writer
│   │   ├── capture_replay.py # Isolated zero-DB-write capture replay
│   │   ├── reingest.py       # Offline CLI to replay captures into SQLite
│   │   ├── pitwall_defaults.py
│   │   ├── database.py       # Engine factory & SQLite WAL pragmas
│   │   └── init_db.py        # Migration bootstrap & reference data seeding
│   └── tests/                # Backend unittest suite
├── frontend/                 # React 19 + TypeScript + Vite SPA
├── scripts/                  # Standalone UDP connectivity & packet inspectors
├── docs/                     # Schema and UDP ingestion design notes
├── .env.example              # Environment variable reference
└── requirements.txt          # Python dependencies
```

## Quickstart

### Option A — Docker Compose (Recommended for Players)

Run a single container serving both the UI and API on `:8000` plus the UDP listener on `:20777/udp`, with local bind mounts at `./data/db` and `./data/captures` (raw `.f1udp.gz` capture recording is **OFF by default**):

```bash
docker compose up -d
# Optional (Docker Desktop bridge mode): display your Mac/PC LAN IP in the setup modal
F1_DISPLAY_HOST_IP=192.168.1.42 docker compose up -d
```

Open `http://localhost:8000` (or `http://<your-lan-ip>:8000` on a tablet/phone). In F1 25 / F1 26 set **UDP Broadcast Mode: `Off`** (unicast forwards cleanly through Docker Desktop NAT).

### Deploying the Read-Only Demo

Builds a self-contained static site into `frontend/dist-demo/` (with the looping Silverstone live replay, synced Strategy Advisor calls, Boost Optimizer, two-lap comparator, and What-If Strategy Simulator running entirely in the browser):

```bash
# 1. Build demo_bundle/ if you haven't already
.venv/bin/python scripts/build_demo_pack.py --skip-evicted

# 2. Build the static frontend bundle into frontend/dist-demo/
cd frontend && npm run build:demo && cd ..

# 3. Export compact JSON/CSV snapshots + looping live replay into frontend/dist-demo/demo-data/
.venv/bin/python scripts/export_static_demo.py

# Optional local preview
python3 -m http.server -d frontend/dist-demo 4173
```

Upload `frontend/dist-demo/` directly to **Cloudflare Pages** (Direct Upload — drag and drop the folder, unlimited static bandwidth, no card required) or publish it to **GitHub Pages** (relative `./` asset paths are enabled by default; override with `VITE_BASE_PATH` if needed).

### Alternative: Hosted Read-Only Demo Container (Fly.io / Docker)

```bash
# 1. Re-ingest curated sessions from demo_manifest.json into gitignored demo_bundle/
python scripts/build_demo_pack.py --skip-evicted

# 2. Deploy straight to Fly.io using its remote builder (uses fly.toml + Dockerfile.demo)
brew install flyctl
fly auth login
fly launch --copy-config --no-deploy --name <your-unique-app-name>
fly deploy --remote-only
```

*(Prefer local Docker instead? Run `docker build -f Dockerfile.demo -t f1-telemetry-demo . && docker run --rm -p 8000:8000 f1-telemetry-demo`.)*

### Option B — Local Development (Python + Vite)

### Prerequisites

- **Python 3.11+** (tested on Python 3.14)
- **Node.js 20+** and `npm`

### 1. Backend Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Start the API server (runs Alembic migrations and starts the UDP listener automatically)
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
```

Running without a console (offline / replay mode):

```bash
F1_DISABLE_LISTENER=1 uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

Interactive OpenAPI docs are available at `http://localhost:8000/docs`.

### 2. Frontend Setup

```bash
cd frontend
npm install
npm run dev -- --host
```

Open `http://localhost:5173` on the host machine, or `http://<your-lan-ip>:5173` from a tablet/phone on the same network for a second-screen Pit Wall.

## Connecting Your Console or PC (UDP Setup)

1. Make sure your game device (PS5, Xbox, or PC) and the machine running this backend are on the **same local network**.
2. Click **Connection Settings** in the app's top bar (or Pit Wall toolbar) — it auto-detects your host LAN IP with one-click copy buttons, shows live incoming packet status, and lets you customize & persist **Bind IP**, **UDP Port**, an optional **Allowed Console / Sender IP** filter, and raw capture recording directly in SQLite. *(Alternatively, verify packets from the CLI with the backend stopped: `python scripts/debug_udp.py --port 20777`.)*
3. In **F1 25 / F1 26** → **Settings → Telemetry Settings**:
   - **UDP Telemetry:** `On`
   - **UDP Broadcast Mode:** `Off` (unicast to your host IP is usually more reliable than broadcast)
   - **UDP IP Address:** `<your-host-lan-ip>`
   - **UDP Port:** `20777` (or match `F1_UDP_PORT` if you changed it)
   - **UDP Send Rate:** `20Hz` or `60Hz`
   - **UDP Format:** `2025` or `2026` (auto-detected)
4. Ensure your OS firewall allows inbound **UDP** traffic on your chosen port (default `20777`).

## Offline Utilities

- **Re-ingest raw captures into a fresh database:**
  ```bash
  python -m backend.app.reingest captures/*.f1udp.gz --db-url sqlite:///./rebuilt.db
  ```
- **Verify incoming raw UDP packets:**
  ```bash
  python scripts/debug_udp.py --port 20777 --duration 15
  ```
- **Reset database (dev only):**
  ```bash
  python -m backend.app.init_db --reset
  ```

## Configuration

All runtime settings are configured via environment variables — see [.env.example](.env.example) for the full list (`F1_UDP_HOST`, `F1_UDP_PORT`, `F1_DISABLE_LISTENER`, `F1_TELEMETRY_DB_URL`, `F1_TELEMETRY_CAPTURES_DIR`, `F1_RAW_CAPTURE_ENABLED`, `F1_CORS_ORIGINS`, `F1_ALLOW_DB_RESET`, `VITE_API_BASE`).

## Running Tests & Lint

```bash
# Backend unit tests (struct sizes, ingestion, migrations, replay, metrics)
python -m unittest discover -s backend/tests -v

# Frontend lint & production build
cd frontend
npm run lint
npm run build
```
