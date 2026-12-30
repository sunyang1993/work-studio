# Changelog

All notable changes to **Work Studio** are documented in this file.

## [v0.7.2] - 2026-12-30
### Added
- **Codex Read-Only Session Peek (`快览`)**: Added `GET /api/codex-peek?id=<uuid>` (tail-reads only the last 512KB of the matching local `rollout-*.jsonl` without persisting/uploading) and `#codexPeekDialog` showing the session's `cwd`, originator, and recent messages, pending questions, or tool calls.
- **One-Click Terminal Resume (`打开↗` / `在终端恢复 ↗`)**: Added `POST /api/open-codex` (local-host users only, strict canonical UUID validation) that launches **iTerm2** (falling back to macOS **Terminal.app**) in a new tab running `cd "<cwd>" && codex resume <uuid>`.

## [v0.7.1] - 2026-12-30
### Added
- **Unified Cross-Module Navigation Bus (`StudioBus`)**: Standardized click-through intents (`focusZone`, `focusService`, `traceEntity`, `resetView`) linking the Signal Bar, 3D Digital Twin, Inspector, Timeline, and Command Palette.
- **Cross-Source Entity Trace (`⛓ N`)**: Automatically indexes `#ticket`, `owner/repo`, and module tokens across all 10 data sources; items linked across ≥2 sources display a `⛓ N` trace button to drill down in `⌘K` Trace Mode.
- **3D Bidirectional Hover Highlight & `◎` Focus**: Hovering signal pills or inbox tasks highlights the corresponding 3D module and accelerates its fiber-optic conduit; clicking `◎` smoothly focuses the 3D camera on that module.
- **Clickable 3D Live Ticker**: Clicking the live telemetry ticker at the bottom of the 3D canvas jumps directly to the reported blocker, Codex session, build failure, or service.
- **7-Day Peak Slot Jump & Full-Chain Node Filter**: Clicking a past day in 7-day trend automatically selects its peak-activity 10-minute slot; multi-machine node filtering now cascades into Codex modals, `⌘K` ranking, and the 3D HUD status bar (`Esc` resets view).

## [v0.7.0] - 2026-12-30
### Added
- **Data Source Configuration Center (Zero-Code UI Setup)**: New **配置中心** modal lets any open-source or team user configure their own **GitHub**, **ZenTao (REST API v1)**, and **Jenkins (Basic Auth REST API)** directly in the browser—no code edits, CLI tools, or environment variables required.
- **GitHub Integration (10th Data Source)**: Built-in zero-dependency GitHub REST API v3 adapter tracking PRs awaiting your review (surfaced in Blockers), assigned Issues/PRs, and recent GitHub Actions CI runs for monitored repos.
- **Per-User SQLite Integration Isolation**: New `user_integrations` table stores credentials isolated per user with secret masking (`hasSecret`), live credential verification on save, strict `http/https` URL validation (SSRF protection), and audit log entries.

## [v0.6.1] - 2026-12-30
### Added
- **Background 7-Day Trend Cache Warmup**: Daemon thread pre-warms the previous 6 days of `trend_cache` ~1.5s after boot so first clicks on **近 7 天** or **一键周报** respond in `<50ms`.
- **Single-Source On-Demand Refresh**: Added `GET /refresh-source?name=<source>` endpoint and a **刷新** button inside every service detail modal header.
- **Local Markdown Report Archive**: Added `POST /api/save-report` (local-host users only, strictly sandboxed inside `Path.home()`) with a remembered directory input in the Daily/Weekly Report modal for 1-click Obsidian/local Markdown archiving.
- **24h `NEW` Badges & Daily Done Archive**: Newly updated items (within 24h) get a cyan `NEW` badge and sort first; hover `✓` marks items done into a collapsible **今日已处理** archive and automatically feeds them into both daily report templates.
- **Multi-Machine Node Filter & Offline Alert**: Machine node pills turn red (`离线 Xm`) if silent for `≥5m`; clicking a pill filters the task list by `[<machine>]`.
### Changed
- Merged standalone **账号** button into the clickable user chip (`管理员 ▾`) to declutter the top bar.
- Unified 4-level 3D semantic status colors across sub-agent cluster halo, comms relay prisms, and mission wall borders.

## [v0.6.0] - 2026-12-30
### Added
- **Global Command Palette (`⌘K` / `Ctrl+K`)**: Instant cross-source search across all 9 integrations plus keyboard-driven quick commands.
- **Dual-Template Daily Report & One-Click Weekly Report**: Switch between External Summary, Personal Retrospective, and 7-Day Weekly Report with Markdown copy/export.
- **3D Live Telemetry Ticker**: Single-line real-time event ticker at the bottom of the 3D viewport.
- **Blocker Wait Timers & Daily Focus Top 3**: Live wait duration badges (`已等 Xm`, urgent highlight at `≥ 10m`) and per-day Top 3 task pinning.
- **Online Machine Node Pills**: Displays reporting machines from multi-machine Collector Agent in the signal bar.
### Changed
- Decluttered 3D viewport controls from 7 buttons down to 3 compact controls (`视角▾`, `3D/2D`, `动画`).

## [v0.5.9] - 2026-12-29
### Added
- **Multi-Machine Collector Agent (`--collect`)**: Zero-dependency read-only collector with `scripts/install-collector.sh` for macOS `launchd` and Linux `systemd --user`.
- **Multi-Machine Snapshot Merging**: SQLite `machine_snapshots` merges activity bins, events, and services across multiple machines per user.
- **Login Brute-Force Rate Limiting**: 5 failed attempts in 5 minutes triggers a 5-minute `HTTP 429` lockout (`Retry-After`).
- **SQLite Security Audit Log**: Tracks logins, lockouts, password changes, user CRUD, and machine ingests; viewable in the Admin panel.
- **Production HTTPS Deployment Templates**: Added `deploy/Caddyfile`, `deploy/nginx.conf`, and `deploy/work-studio.service`.

## [v0.5.8] - 2026-12-29
### Added
- **Multi-User SQLite Platform**: Built-in `sqlite3` WAL persistence, salted `PBKDF2-HMAC-SHA256` authentication, `HttpOnly` session cookies, Admin User Management UI, and strict per-user data/IMAP isolation.

## [v0.5.7] - 2026-12-28
### Added
- **Blocking Alerts & Quick Actions**: New-blocker desktop notifications + Web Audio chime, 2-hour task snooze, and 1-click resume command copy.
- **One-Click Daily Report & 7-Day Trend**: Cached `/trend` endpoint with interactive 7-day bar view.

## [v0.5.6] - 2026-12-28
### Added
- **Cross-Platform IMAP Mail Adapter**: Read-only `IMAP4_SSL` inbox with 3-tier credential storage (env/Docker Secret, macOS Keychain, `0600` file) and `--daemon` persistent server mode.

## [v0.5.5] - 2026-12-28
### Added
- **3D Raycasting & Multi-Agent Rack**: Interactive 3D entity hover tooltips, click-to-focus, 4-module server rack (Orca / Paseo / Jenkins / Antigravity), and adaptive `60/24/12/0fps` eco throttling.

## [v0.5.4] - 2026-12-28
### Added
- **High-Tech 3D Digital Twin Command Center**: Upgraded to bundled Three.js WebGL with obsidian blueprint deck, rotating neural core, fiber-optic data pulses, and dark/light theme toggle.
