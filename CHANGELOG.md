# Changelog

All notable changes to **Work Studio** are documented in this file.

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
