"""Read-only Codex session peek and local terminal resume helper.

Strictly validates canonical UUIDs, reads only the tail of local rollout JSONL
files (never persisted or uploaded), and launches iTerm2 / Terminal.app safely
on macOS for local-host users.
"""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys


_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
_TAIL_BYTES = 512 * 1024


class CodexActionError(Exception):
    """Safe, user-facing error for Codex peek/resume actions."""


def validate_uuid(sid):
    s = (sid or "").strip()
    if not _UUID_RE.fullmatch(s):
        raise CodexActionError("无效的 Codex 会话 ID 格式")
    return s


def find_session_file(sid, home=None):
    sid = validate_uuid(sid)
    root = (Path.home() if home is None else Path(home)) / ".codex/sessions"
    if not root.is_dir():
        raise CodexActionError("未找到本机 ~/.codex/sessions 目录")
    matches = [p for p in root.rglob(f"*{sid}*.jsonl") if p.is_file()]
    if not matches:
        raise CodexActionError("未在本机找到该会话对应的 rollout 日志文件")
    matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0]


def _extract_text(content):
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if isinstance(item, dict):
            t = item.get("text")
            if isinstance(t, str) and t.strip():
                parts.append(t.strip())
    return "\n".join(parts).strip()


def _clean_snippet(text, limit=260):
    t = re.sub(r"\s+", " ", (text or "")).strip()
    if not t:
        return ""
    # Skip boilerplate XML/system wrappers
    if t.startswith("<environment_context>") or t.startswith("<INSTRUCTIONS>") or t.startswith("# AGENTS.md"):
        return ""
    if len(t) > limit:
        return t[: limit - 1] + "…"
    return t


def peek_session(sid, home=None):
    path = find_session_file(sid, home=home)
    meta = {"cwd": "", "originator": "", "source": "", "cliVersion": ""}
    try:
        with path.open("rb") as f:
            for _ in range(24):
                line = f.readline()
                if not line:
                    break
                if b'"session_meta"' not in line[:200]:
                    continue
                obj = json.loads(line.decode("utf-8", "replace"))
                if obj.get("type") == "session_meta":
                    p = obj.get("payload") or {}
                    meta["cwd"] = str(p.get("cwd") or "")
                    meta["originator"] = str(p.get("originator") or "")
                    src = p.get("source")
                    meta["source"] = "subagent" if isinstance(src, dict) and "subagent" in src else str(src or "")
                    meta["cliVersion"] = str(p.get("cli_version") or "")
                    break

        size = path.stat().st_size
        with path.open("rb") as f:
            if size > _TAIL_BYTES:
                f.seek(size - _TAIL_BYTES)
                f.readline()  # discard partial first line
            raw_tail = f.read()
    except OSError as exc:
        raise CodexActionError(f"无法读取会话日志：{exc.strerror or '权限不足'}") from None

    events = []
    for raw in raw_tail.splitlines():
        if not raw.strip():
            continue
        if b'"response_item"' not in raw[:180] and b'"event_msg"' not in raw[:180]:
            continue
        try:
            obj = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        ts = str(obj.get("timestamp") or "")
        p = obj.get("payload") or {}
        if not isinstance(p, dict):
            continue
        typ = obj.get("type")
        if typ == "response_item":
            pt = p.get("type")
            if pt == "message" and p.get("role") in ("user", "assistant"):
                txt = _clean_snippet(_extract_text(p.get("content")))
                if txt:
                    events.append({"at": ts, "kind": "message", "role": p["role"], "text": txt})
            elif pt in ("function_call", "custom_tool_call"):
                name = str(p.get("name") or "").rsplit(".", 1)[-1]
                if name in ("request_user_input", "request_user_input_async"):
                    qtxt = ""
                    try:
                        args = json.loads(p.get("arguments") or "{}")
                        qs = args.get("questions") or []
                        if isinstance(qs, list) and qs:
                            qtxt = " / ".join(str(q.get("question") or "") for q in qs if isinstance(q, dict))
                        elif isinstance(args.get("prompt"), str):
                            qtxt = args["prompt"]
                    except ValueError:
                        pass
                    events.append({
                        "at": ts,
                        "kind": "ask",
                        "role": "assistant",
                        "text": _clean_snippet(qtxt or "等待用户输入回应"),
                    })
                elif name:
                    events.append({"at": ts, "kind": "tool", "role": "tool", "text": f"调用工具：{name}"})
        elif typ == "event_msg":
            pt = p.get("type")
            if pt == "turn_aborted":
                events.append({"at": ts, "kind": "aborted", "role": "system", "text": "本轮回合被中断，待核实"})
            elif pt == "task_complete":
                events.append({"at": ts, "kind": "finished", "role": "system", "text": "本轮回合已结束"})

    # Keep last 10 events, collapsing consecutive tool calls so messages & questions stand out
    compact = []
    for ev in events:
        if ev["kind"] == "tool" and compact and compact[-1]["kind"] == "tool":
            compact[-1] = ev
        else:
            compact.append(ev)

    cwd = meta["cwd"]
    return {
        "id": sid,
        "cwd": cwd,
        "originator": meta["originator"],
        "source": meta["source"],
        "file": path.name,
        "command": f"cd {shlex.quote(cwd)} && codex resume {sid}" if cwd else f"codex resume {sid}",
        "events": compact[-8:],
    }


def _escape_applescript(text):
    return text.replace("\\", "\\\\").replace('"', '\\"')


def open_in_terminal(sid, home=None):
    sid = validate_uuid(sid)
    cwd = ""
    try:
        info = peek_session(sid, home=home)
        cwd = info.get("cwd") or ""
    except CodexActionError:
        cwd = ""
    if not cwd or not Path(cwd).is_dir():
        cwd = str(Path.home())

    codex_bin = shutil.which("codex") or str(Path.home() / ".local/bin/codex")
    if not Path(codex_bin).exists():
        codex_bin = "codex"
    cmd = f"cd {shlex.quote(cwd)} && {shlex.quote(codex_bin)} resume {sid}"

    if sys.platform != "darwin":
        return {"ok": False, "terminal": "none", "cwd": cwd, "command": cmd, "detail": "仅 macOS 支持自动唤起终端，请复制命令手动运行"}

    esc_cmd = _escape_applescript(cmd)
    has_iterm = Path("/Applications/iTerm.app").exists() or (Path.home() / "Applications/iTerm.app").exists()
    if has_iterm:
        script = (
            'tell application "iTerm"\n'
            '  activate\n'
            '  if (count of windows) = 0 then\n'
            f'    create window with default profile command "{esc_cmd}"\n'
            '  else\n'
            '    tell current window\n'
            f'      create tab with default profile command "{esc_cmd}"\n'
            '    end tell\n'
            '  end if\n'
            'end tell'
        )
        term_name = "iTerm2"
    else:
        script = (
            'tell application "Terminal"\n'
            '  activate\n'
            f'  do script "{esc_cmd}"\n'
            'end tell'
        )
        term_name = "Terminal"

    proc = subprocess.run(
        ["/usr/bin/osascript", "-e", script],
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=8,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise CodexActionError(f"唤起 {term_name} 失败：{err or '请检查系统自动化权限'}")
    return {"ok": True, "terminal": term_name, "cwd": cwd, "command": cmd}
