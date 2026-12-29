"""Read-only, privacy-filtered adapters. Only display labels and status metadata reach the UI."""

import json
import os
import re
import stat
import subprocess
from datetime import datetime
from pathlib import Path

from display_text import label as display_label
from today import session_uuid

_LIMIT = 150
_TAIL = 128 * 1024
_PROVIDERS = {"claude": "Claude Code", "claude-code": "Claude Code", "codex": "Codex",
              "gemini": "Gemini", "opencode": "OpenCode"}
_ORCA = {"working": ("运行中", "live", "running"), "blocked": ("待处理", "warn", "attention"),
         "waiting": ("待回复", "warn", "attention"), "done": ("已完成", "ok", "done")}
_PASEO = {"idle": ("空闲", "muted", "idle"), "closed": ("已关闭", "muted", "done"),
          "running": ("运行中", "live", "running")}


def _card(state, headline, detail, attention=0, items=None):
    return dict(state=state, headline=headline, detail=detail,
                attention=attention, items=items or [])


def _timestamp(value):
    try:
        if isinstance(value, str):
            # Python 3.9 does not yet accept the UTC "Z" suffix.
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        if type(value) in (int, float):
            return datetime.fromtimestamp(value / 1000).timestamp()
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    return None


def _time_label(stamp):
    if stamp is None:
        return "更新时间未知"
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")


def _provider(value, default):
    if not isinstance(value, str):
        return default
    # Some clients return a provider/model pair, e.g. shared-codex/gpt-6-sol.
    key = value.partition("/")[0].lower().removeprefix("shared-")
    return _PROVIDERS.get(key, default)


def _ref(identifier):
    if isinstance(identifier, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{0,154}[a-zA-Z0-9]{6}", identifier):
        return identifier[-6:]
    return ""


def _session_labels(row, is_orca):
    if is_orca:
        provider = _provider(row.get("agent"), "Orca")
        ref = _ref(row.get("orcaSessionId"))
    else:
        provider = _provider(row.get("provider"), "Paseo")
        ref = _ref(row.get("id")) or _ref(row.get("shortId"))
    title = display_label(row.get("title" if is_orca else "name"))
    if re.search(r"(?:^|\s|[:(])(?:\.{0,2}/|[a-zA-Z]:/)\S|\\|[\w.-]+/[\w.-]+/", title):
        title = ""
    workspace = display_label(row.get("workspace"), limit=32)
    if "/" in workspace or "\\" in workspace:
        workspace = ""
    fields = dict(title=title or workspace or f"{provider} 会话",
                  workspace=workspace, provider=provider, ref=ref)
    identifier = session_uuid(row.get("orcaSessionId" if is_orca else "id"))
    if identifier:
        fields["copyId"] = identifier
    return fields


def _sessions(rows, is_orca, truncated):
    if not isinstance(rows, list):
        raise ValueError
    entries = []
    incomplete = False
    for row in rows:
        if not isinstance(row, dict):
            incomplete = True
            continue
        if is_orca:
            status, mapping = row.get("state"), _ORCA
        else:
            if row.get("archivedAt"):
                continue
            status, mapping = row.get("status"), _PASEO
        label, tone, group = mapping.get(status if isinstance(status, str) else "",
                                         ("未知", "muted", "other"))
        waiting = row.get("waitingOn")
        if not is_orca and status != "closed" and type(waiting) is int and waiting > 0:
            label, tone, group = "待处理", "warn", "attention"
        stamp = _timestamp(row.get("updatedAt"))
        incomplete |= label == "未知" or stamp is None
        item = dict(**_session_labels(row, is_orca), meta=_time_label(stamp),
                    at=round(stamp * 1000) if stamp is not None else None,
                    state=label, tone=tone, group=group)
        entries.append(({"warn": 0, "live": 1}.get(tone, 2), -(stamp or 0), item))
    if not entries and not truncated and not incomplete:
        return _card("empty", "暂无会话", "未发现会话" if is_orca else "未发现未归档会话")
    entries.sort(key=lambda entry: entry[:2])
    attention = sum(rank == 0 for rank, _, _ in entries)
    running = sum(rank == 1 for rank, _, _ in entries)
    detail = f"共 {len(entries)} 个会话 · {attention} 个待处理"
    if truncated:
        detail += " · 仅统计已返回部分"
    if incomplete:
        detail += " · 部分信息缺失"
    if len(entries) > _LIMIT:
        detail += f" · 优先展示 {_LIMIT} 个"
    state = "partial" if truncated or incomplete else "ok"
    headline = f"{running} 个运行中" if entries else "未获取有效会话"
    return _card(state, headline, detail, attention, [e[2] for e in entries[:_LIMIT]])


def _read_cli(argv, is_orca):
    # Finder-launched processes may have a minimal PATH even when the CLI
    # uses /usr/bin/env node. Never invoke the login shell or start a daemon.
    env = os.environ.copy()
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + env.get("PATH", os.defpath)
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, shell=False, timeout=5, env=env)
        if result.returncode:
            return _card("error", "无法读取", "请检查客户端连接")
        data = json.loads(result.stdout)
        if is_orca:
            if not isinstance(data, dict) or data.get("ok") is not True:
                raise ValueError
            payload = data.get("result")
            if not isinstance(payload, dict):
                raise ValueError
            return _sessions(payload.get("agents"), True, bool(payload.get("truncated")))
        return _sessions(data, False, False)
    except subprocess.TimeoutExpired:
        return _card("error", "读取超时", "稍后刷新重试")
    except OSError:
        return _card("error", "客户端不可用", "请检查命令行工具是否已安装")
    except (ValueError, RecursionError):
        return _card("error", "无法读取", "未取得有效的会话列表")


def orca():
    return _read_cli(["/opt/homebrew/bin/orca", "agent", "list", "--environment",
                      "local", "--json"], True)


def paseo():
    return _read_cli([str(Path.home() / ".local/bin/paseo"), "ls", "--global", "--json"], False)


def _last_turn(path):
    """Return only the last turn's timestamp, role and tool count in a bounded tail."""
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - _TAIL))
        lines = stream.read(_TAIL).splitlines()
    for raw in reversed(lines):
        try:
            record = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if not isinstance(record, dict) or record.get("type") not in ("user", "assistant"):
            continue
        stamp = _timestamp(record.get("timestamp"))
        message = record.get("message")
        if stamp is None or not isinstance(message, dict):
            continue
        role = message.get("role", record["type"])
        if role == "user":
            return stamp, "用户记录"
        if role == "assistant":
            content = message.get("content")
            tools = sum(isinstance(block, dict) and block.get("type") == "tool_use"
                        for block in content) if isinstance(content, list) else 0
            return stamp, f"助手记录 · {tools} 次工具调用"
    return None


def _logs(root):
    # Explicit depth prevents traversing unrelated metadata or linked directories.
    for project in root.iterdir():
        if project.is_symlink() or not project.is_dir():
            continue
        for path in project.iterdir():
            if path.is_symlink():
                continue
            if path.suffix == ".jsonl":
                yield path, "主会话"
            elif path.is_dir():
                folder = path / "subagents"
                if not folder.is_symlink() and folder.is_dir():
                    for child in folder.glob("*.jsonl"):
                        yield child, "子代理"


def claude():
    root = Path.home() / ".claude/projects"
    files, entries = [], []
    incomplete = False
    try:
        if not root.exists():
            return _card("empty", "暂无记录", "未发现 Claude Code 本地历史")
        for path, kind in _logs(root):
            try:
                info = path.lstat()
            except OSError:
                incomplete = True
                continue
            if stat.S_ISREG(info.st_mode):
                files.append((info.st_mtime, path, kind))
    except OSError:
        return _card("error", "无法读取", "请检查本地历史目录的访问权限")
    for _, path, kind in sorted(files, reverse=True)[:_LIMIT]:
        try:
            turn = _last_turn(path)
        except OSError:
            turn = None
        if turn is None:
            incomplete = True
            continue
        stamp, label = turn
        entries.append((stamp, kind, label))
    if not entries:
        if incomplete:
            return _card("partial", "未找到可读记录", "部分文件不可读或尾部无有效记录")
        return _card("empty", "暂无记录", "未发现 Claude Code 本地历史")
    entries.sort(reverse=True)
    items = [dict(title=f"{kind} · {_time_label(stamp)}", meta=f"{_time_label(stamp)} · {label}",
                  provider="Claude Code", workspace="", ref="", at=round(stamp * 1000),
                  state="历史", tone="muted", group="other")
             for stamp, kind, label in entries]
    detail = f"最近 {_time_label(entries[0][0])} · 仅历史记录，在线状态未知"
    if incomplete:
        detail += " · 部分记录不可读"
    if len(files) > _LIMIT:
        detail += f" · 仅查最近 {_LIMIT} 个文件"
    return _card("partial" if incomplete else "ok", f"{len(items)} 条记录", detail, items=items)
