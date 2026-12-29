"""Work Studio Multi-Machine Collector Agent (Zero-dependency, read-only).

Collects sanitized local activity (Codex / Mac desktop / Orca / Paseo / Antigravity / Claude)
and pushes aggregated JSON snapshots to a remote Work Studio server via POST /api/ingest.
Never uploads raw conversation text, window titles, or credentials.
"""
import argparse
import json
import os
import platform
import socket
import sys
import time
import urllib.error
import urllib.request

from agents import claude, orca, paseo
from codex_card import codex
from gravity import antigravity
from today import Today, local_day, now_ms


def _safe_card(fn):
    try:
        card = dict(fn())
    except Exception:
        return None
    card["checked"] = now_ms()
    if "items" in card:
        card["items"] = [{k: v for k, v in it.items() if k != "copyId"} for it in card["items"]]
    return card


def build_payload(collector, machine, include_agents=True):
    today = local_day(now_ms())
    act = collector.collect(today)
    svcs = {}
    if act:
        svcs["codex"] = dict(codex(act, None), checked=act.get("at", now_ms()))
    if include_agents:
        for name, fn in (("orca", orca), ("paseo", paseo), ("antigravity", antigravity), ("claude", claude)):
            c = _safe_card(fn)
            if c and c.get("state") not in ("error", "empty"):
                svcs[name] = c
    return dict(
        day=today,
        machine=machine,
        platform=platform.system().lower(),
        reportedAt=now_ms(),
        activity=act,
        services=svcs,
    )


def push_once(server_url, token, machine, collector, timeout=15):
    endpoint = server_url.rstrip("/") + "/api/ingest"
    payload = build_payload(collector, machine)
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=raw,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {token}",
            "X-Studio-Machine": machine,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="WorkStudio --collect", description="Push sanitized local activity to Work Studio server")
    parser.add_argument("--server", default=os.environ.get("STUDIO_SERVER", ""), help="Server base URL, e.g. https://studio.example.com")
    parser.add_argument("--token", default=os.environ.get("STUDIO_INGEST_TOKEN", ""), help="Per-user ingest token (wst_...)")
    parser.add_argument("--machine", default=os.environ.get("STUDIO_MACHINE", socket.gethostname()), help="Machine label")
    parser.add_argument("--interval", type=int, default=int(os.environ.get("STUDIO_INTERVAL", "30")), help="Push interval in seconds (default 30)")
    parser.add_argument("--once", action="store_true", help="Push once and exit")
    args = parser.parse_args(argv)

    if not args.server or not args.token:
        raise SystemExit("Missing --server or --token (or STUDIO_SERVER / STUDIO_INGEST_TOKEN).")

    interval = max(10, args.interval)
    collector = Today()
    backoff = interval

    while True:
        try:
            code, body = push_once(args.server, args.token, args.machine, collector)
            print(f"[collector] {time.strftime('%H:%M:%S')} pushed ({code}) {body}", flush=True)
            backoff = interval
            if args.once:
                return 0
        except urllib.error.HTTPError as exc:
            msg = exc.read().decode("utf-8", errors="replace")[:160]
            print(f"[collector] HTTP {exc.code}: {msg}", file=sys.stderr, flush=True)
            if args.once:
                return 1
            backoff = min(300, backoff * 2)
        except Exception as exc:
            print(f"[collector] error: {exc}", file=sys.stderr, flush=True)
            if args.once:
                return 1
            backoff = min(300, backoff * 2)
        time.sleep(backoff)


if __name__ == "__main__":
    raise SystemExit(main())
