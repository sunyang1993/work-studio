# Contributing to Work Studio

Contributions, bug reports, and feature ideas are welcome!

## Development Setup

Work Studio has **zero external Python or Node build dependencies** (requires Python 3.9+).

```bash
git clone https://github.com/sunyang1993/work-studio.git
cd work-studio

# Run unit tests
python3 -m unittest discover -s tests -v

# Build standalone zipapp
bash build.sh

# Run local dev server
STUDIO_ADMIN_PASS="Dev@2026" python3 dist/WorkStudio --daemon --host 127.0.0.1 --port 18990
```

## Project Structure

- `src/desktop.py` — HTTP server, auth middleware, per-user report/trend/ingest APIs
- `src/auth_db.py` — SQLite WAL schema, PBKDF2 auth, rate limiter, audit log, multi-machine merge
- `src/collector.py` — Standalone multi-machine telemetry collector (`--collect`)
- `src/imap_mail.py` — Cross-platform read-only `IMAP4_SSL` adapter
- `src/workspace.html` — Self-contained UI & Three.js WebGL 3D Command Center
- `deploy/` — Production Caddy, Nginx, and systemd templates
- `scripts/` — Background collector installer (`launchd` / `systemd`)
- `tests/` — Unit tests executed in GitHub Actions CI

## Pull Request Guidelines

- Keep zero external runtime dependencies in `src/`.
- Ensure `python3 -m unittest discover -s tests` and `bash build.sh` pass before opening a PR.
- Never commit personal credentials, `.db` files, or internal company URLs.
