# Security Policy

## Architectural Guarantees

- **Read-Only Telemetry**: Work Studio only reads aggregated metadata (event counts, timestamps, subject headers, task statuses). It never uploads raw conversation content, email bodies, attachments, or keystrokes.
- **Password Storage**: User passwords are hashed with salted `PBKDF2-HMAC-SHA256` (200,000 iterations) in a `0600`-permissioned SQLite database.
- **Brute-Force Protection**: Login endpoints enforce per-IP + username rate limiting (5 failures in 5 minutes → 5-minute `HTTP 429` lockout).
- **Strict Per-User Isolation**: Non-host member accounts are strictly isolated to their own SQLite IMAP config and personal `ingestToken` snapshots.
- **Strict CSP**: All assets (including `three.min.js`) are served locally with zero third-party CDN requests.

## Production Deployment Checklist

1. Always override `STUDIO_ADMIN_PASS` before first boot (or change the password immediately after login).
2. Always place Work Studio behind HTTPS (`deploy/Caddyfile` or `deploy/nginx.conf`) when exposing beyond `127.0.0.1`.
3. Keep `studio.db` and `.env` restricted to `chmod 600`.

## Reporting a Vulnerability

Please open a private security advisory on GitHub or contact the maintainer directly rather than posting exploit details in public issues.
