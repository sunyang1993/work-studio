<div align="center">

# Work Studio

**Personal & Multi-User 3D Digital Twin Command Center for AI Agents and Developer Workflows**

[![CI](https://github.com/sunyang1993/work-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/sunyang1993/work-studio/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/sunyang1993/work-studio?color=0ea5e9)](https://github.com/sunyang1993/work-studio/releases)
[![Python](https://img.shields.io/badge/Python-3.9%2B-3776ab?logo=python&logoColor=white)](https://www.python.org/)
[![Three.js](https://img.shields.io/badge/3D-Three.js%20WebGL-000000?logo=threedotjs)](https://threejs.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](LICENSE)

*Zero external Python dependencies · Single-file portable `zipapp` · Strictly read-only telemetry · SQLite multi-user isolation*

</div>

---

![Work Studio 3D Digital Twin Command Center](docs/images/hero-3d.png)

## Why Work Studio?

When you run multiple coding agents (**Codex**, **Orca**, **Paseo**, **Antigravity**, **Claude Code**) alongside **ZenTao**, **Feishu**, **Jenkins**, and **Email**, context switching breaks flow. **Work Studio** turns all of those signals into a single, calm, zero-scroll **3D Digital Twin Command Center** designed for all-day secondary-monitor use.

### Highlights

- **Interactive 3D Command Center (`Three.js WebGL`, bundled offline)**
  - Obsidian blueprint deck, rotating neural orchestrator core, fiber-optic data pulses, 4-module multi-agent server rack, and holographic mission wall.
  - Real `THREE.Raycaster` entity picking (hover telemetry tooltips + click-to-focus), camera presets (`全景 / 主核 / 机柜 / 俯视 / 巡航`), live event ticker, `3D / 2D` toggle, and adaptive `60 → 24 → 12 → 0fps` eco throttling.
- **Actionable Action Inbox & `⌘K` Command Palette**
  - Unified cross-source inbox (`阻塞中` with live wait timers, `今日聚焦 Top 3` pinning, `2h` snooze, 1-click resume command copy, and new-blocker desktop + audio alerts).
  - Press **`⌘K` / `Ctrl+K`** anywhere for instant cross-source search and keyboard commands.
- **Replay, 7-Day Trends & One-Click Reports**
  - 10-minute timeline replay (`全天` / `工作时段 08:00–20:00`) + cached **7-day trend view**.
  - One-click Markdown generator with **3 templates**: External Daily Report, Personal Retrospective (Obsidian-ready), and 7-Day Weekly Report.
- **Multi-User SQLite Platform & Multi-Machine Collector**
  - Built-in `sqlite3` WAL persistence, salted `PBKDF2-HMAC-SHA256` auth, `HttpOnly` sessions, brute-force rate limiting (`HTTP 429`), and Admin Security Audit Logs.
  - Strict per-user isolation for IMAP mailboxes (`IMAP4_SSL`, read-only) and multi-machine `POST /api/ingest` snapshots via `--collect`.

<details>
<summary>More Screenshots (Command Palette & Auth Screen)</summary>

| Global `⌘K` Command Palette | SQLite Multi-User Auth |
| :---: | :---: |
| ![Command Palette](docs/images/cmdk.png) | ![Login Screen](docs/images/login.png) |

</details>

---

## Quick Start

### 1. Build & Run Locally (macOS / Linux)

Requires **Python 3.9+** only (no `pip install`, no `npm install`):

```bash
git clone https://github.com/sunyang1993/work-studio.git
cd work-studio
bash build.sh

STUDIO_ADMIN_PASS="ChangeMe@2026" \
  python3 dist/WorkStudio --daemon --host 127.0.0.1 --port 18990
```

Open `http://127.0.0.1:18990/` and sign in with `admin` / your configured password.

### 2. Docker Deployment (Production Server)

```bash
cp .env.example .env
# Edit .env and set a strong STUDIO_ADMIN_PASS
docker compose up -d --build
```

Ready-to-use HTTPS reverse-proxy & service templates are included in [`deploy/`](deploy/):
- [`deploy/Caddyfile`](deploy/Caddyfile) — Automatic Let's Encrypt HTTPS + security headers
- [`deploy/nginx.conf`](deploy/nginx.conf) — Nginx TLS reverse proxy
- [`deploy/work-studio.service`](deploy/work-studio.service) — Linux `systemd` unit

### 3. Multi-Machine Collector Agent (`--collect`)

Sign in → open **账号** → copy your personal `ingestToken` (`wst_...`), then install the background collector on any Mac or Linux workstation:

```bash
# One-time verification push
python3 dist/WorkStudio --collect \
  --server https://studio.example.com \
  --token wst_your_token \
  --machine macbook-pro \
  --once

# Install as background service (auto-detects macOS launchd / Linux systemd --user)
bash scripts/install-collector.sh https://studio.example.com wst_your_token macbook-pro
```

Multiple machines reporting under the same user automatically merge by day in SQLite.

---

## Architecture

```text
┌────────────────────────────┐     POST /api/ingest (Bearer wst_...)     ┌──────────────────────────────┐
│  Mac / Linux Workstations  │ ────────────────────────────────────────▶ │  Work Studio Server (Python) │
│  WorkStudio --collect      │   Sanitized JSON telemetry (read-only)    │  • SQLite WAL (auth/audit)   │
└────────────────────────────┘                                           │  • Per-user IMAP4_SSL        │
                                                                         │  • Multi-machine merger      │
┌────────────────────────────┐     HTTPS (Caddy / Nginx) + HttpOnly      │  • Bundled Three.js WebGL UI │
│  Browser / Secondary Screen│ ◀───────────────────────────────────────▶ └──────────────────────────────┘
└────────────────────────────┘
```

## Configuration

See [`.env.example`](.env.example) for all supported environment variables (`STUDIO_DB_PATH`, `STUDIO_ADMIN_*`, `STUDIO_IMAP_*`, `STUDIO_ZENTAO_*`, `STUDIO_JENKINS_*`).

## Testing

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE) © 2026 sunyang1993
