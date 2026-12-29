"""Read the Antigravity CLI saved-conversation index, never conversation bodies."""

import re
import subprocess
import time
from datetime import datetime

from display_text import label

_LIMIT = 150
_DAY = 24 * 60 * 60
_ROW = re.compile(
    r"(?P<id>[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12})\s+"
    r"\d+(?:\.\d+)?\s*[KMGT]?i?B\s+"
    r"(?P<modified>\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s+"
    r"(?P<status>[a-zA-Z_-]+)(?:\s+(?P<title>.*))?"
)


def _card(state, headline, detail, items=None):
    return dict(state=state, headline=headline, detail=detail, attention=0, items=items or [])


def _title(value, modified):
    text = label(value, 300)
    # The CLI can put command-like text or a placeholder in its TITLE column.
    if (not text or text.lower() in {"(untitled)", "(no title)", "(unknown)", "-"}
            or text.startswith(("/", "!", "$ ", "> ", "`"))
            or re.search(r"(?:^|\s|[:(])\.{0,2}/\S|\\|[\w.-]+/[\w.-]+/", text)):
        return f"会话记录 · {modified[5:]}"
    # Keep the first substantial clause. Check the entire source for private
    # data above before compacting it for a single-line card.
    short = re.sub(r"^(?:请帮我|麻烦帮我|帮我|请你)\s*", "", text)
    first = re.split(r"[。！？；]|[!?;]\s+", short, maxsplit=1)[0].strip()
    if len(first) < 4:
        first = short or text
    return label(first, 28)


def _parse_index(output, now):
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    unavailable = _card("error", "无法读取", "未取得有效的 AGY 会话索引")
    if not lines:
        return unavailable
    summary = re.fullmatch(r"Saved conversations:\s*(\d{1,9})(?:\s+\(total [^()]+\))?", lines[0])
    if lines[0] in {"No saved conversations.", "No saved conversations found."} or (
            summary and int(summary[1]) == 0):
        return _card("empty", "暂无记录", "AGY 暂无已保存的会话")
    if not summary or len(lines) < 3 or lines[1].split() != [
            "ID", "SIZE", "MODIFIED", "STATUS", "TITLE"]:
        return unavailable

    items = []
    partial = False
    for line in lines[2:]:
        row = _ROW.fullmatch(line)
        if not row:
            partial = True
            continue
        try:
            # AGY prints local file modification time at minute precision.
            stamp = datetime.strptime(row["modified"], "%Y-%m-%d %H:%M").timestamp()
        except (ValueError, OSError, OverflowError):
            partial = True
            continue
        if now < stamp:
            group, state = "other", "时间待核"
            partial = True
        elif now - stamp < _DAY:
            group, state = "recent", "最近更新"
        else:
            group, state = "older", "历史记录"
        meta = row["modified"] + (" · CLI 空闲" if row["status"].lower() == "idle" else " · CLI 记录")
        items.append(dict(title=_title(row["title"], row["modified"]), ref=row["id"][-6:],
                          meta=meta, at=round(stamp * 1000), group=group, state=state,
                          tone="ok" if group == "recent" else "muted", provider="Antigravity CLI"))
    if not items:
        return unavailable
    items.sort(key=lambda item: item["at"], reverse=True)
    partial |= len(items) != int(summary[1])
    recent = sum(item["group"] == "recent" for item in items)
    detail = f"AGY 保存记录 · 近 24 小时更新 {recent} 条"
    if partial:
        detail += " · 部分记录或时间待核"
    if len(items) > _LIMIT:
        detail += f" · 仅展示最近 {_LIMIT} 条"
    return _card("partial" if partial else "ok", f"{len(items)} 条会话", detail, items[:_LIMIT])


def antigravity():
    # --sort age puts the oldest sessions first. Limit only after reversing by date.
    try:
        result = subprocess.run(
            ["/opt/homebrew/bin/agy", "conversations", "list", "--sort", "age", "--limit", "0"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            shell=False, timeout=5, encoding="utf-8")
    except subprocess.TimeoutExpired:
        return _card("error", "读取超时", "稍后刷新 AGY 会话索引")
    except OSError:
        return _card("error", "客户端不可用", "请检查 AGY 命令行工具是否已安装")
    except UnicodeError:
        return _card("error", "无法读取", "AGY 会话索引编码异常")
    if result.returncode:
        return _card("error", "无法读取", "AGY 会话索引暂不可用")
    return _parse_index(result.stdout, time.time())
