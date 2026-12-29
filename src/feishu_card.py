"""Summarize today's Feishu activity without exposing messages or contact identities."""
from datetime import datetime, timedelta, timezone
import json
import re
from pathlib import Path
import subprocess
from threading import Lock
import time

from display_text import label


_CLI = "/opt/homebrew/bin/lark-cli"
_ZONE = timezone(timedelta(hours=8))
_LIMIT = 50
_QUERY_LOCK = Lock()
_NEXT_SEARCH = 0.0
_SEARCH_GAP = 1.1
_DIRECTIONS = {"mention": "提及我", "sent": "我发出"}
_PROJECTION = (
    '{has_more:.data.has_more, messages: [.data.messages[] | '
    '{chat_type,chat_id,create_time,deleted,message_id,'
    'chat_name:(if .chat_type == "group" then .chat_name else null end)}]}'
)


class _Unavailable(Exception):
    """Only static, safe user-facing reasons are allowed here."""


def _response(raw):
    """Only accept one JSON object. Never select a second identity from mixed output."""
    text = raw.decode("utf-8-sig").strip()
    start = text.index("{")
    response, end = json.JSONDecoder().raw_decode(text, start)
    for extra in (text[:start], text[end:]):
        notice = extra.strip().casefold()
        if not notice:
            continue
        if ("{" in notice or "}" in notice or not any(marker in notice for marker in
                ("update available", "new version", "lark-cli update", "有新版本", "可更新", "可升级"))):
            raise ValueError
    return response


def _rate_limited(error):
    # Inspect only a bounded error excerpt; never return the CLI's text.
    for raw in (error.stdout, error.stderr):
        if not raw:
            continue
        text = raw[:4096]
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        if re.search(r"""\btoo many (?:requests|calls|api calls)\b|(?:^|[:'"])\s*too many\s*(?:$|['"])"""
                     r"""|\brate[_ -]?limit(?:ed|ing| exceeded)?\b|(?:http|status(?:_code)?)[" :=]+429\b"""
                     r"|限流|频率受限|(?:请求|访问|查询)(?:过于|过)?频繁", text, re.I):
            return True
    return False


def _cli(deadline, *args):
    remaining = min(10.0, deadline - time.monotonic())
    if remaining <= 0:
        raise _Unavailable("查询超时")
    try:
        result = subprocess.run([_CLI, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, shell=False, check=True, timeout=remaining)
        response = _response(result.stdout)
    except subprocess.TimeoutExpired:
        raise _Unavailable("查询超时") from None
    except subprocess.CalledProcessError as exc:
        if _rate_limited(exc):
            raise _Unavailable("查询频率受限，请稍后重试") from None
        raise _Unavailable("查询失败，请稍后重试") from None
    except OSError:
        raise _Unavailable("本机飞书 CLI 不可用") from None
    except (ValueError, RecursionError):
        raise _Unavailable("返回格式异常") from None
    if not isinstance(response, dict):
        raise _Unavailable("返回格式异常")
    return response


def _configured_account():
    path = Path.home() / "Library/Application Support/Work Studio/sources.json"
    try:
        expected = json.loads(path.read_text(encoding="utf-8"))["feishu"]
        app, user = expected["appId"], expected["openId"]
        if not all(isinstance(v, str) and v.strip() and not v.startswith("-") for v in (app, user)):
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise _Unavailable("未配置有效的飞书个人身份") from None
    aliases = expected.get("aliases")
    return app, user, aliases if isinstance(aliases, dict) else {}


def _identity(deadline, app, user):
    info = _cli(deadline, "whoami")
    owner = info.get("onBehalfOf")
    if (info.get("brand") != "feishu" or info.get("identity") != "user"
            or info.get("appId") != app or not isinstance(owner, dict) or owner.get("openId") != user):
        raise _Unavailable("飞书应用或个人身份不匹配")
    status = info.get("tokenStatus")
    if status not in ("ready", "needs_refresh"):
        raise _Unavailable("飞书个人授权不可用")
    return status


def _search(deadline, start, user, direction):
    # Both filters use the same endpoint. Space starts, not completions, even
    # across adjacent dashboard refreshes. The caller holds _QUERY_LOCK.
    global _NEXT_SEARCH
    now = time.monotonic()
    if max(now, _NEXT_SEARCH) >= deadline:
        raise _Unavailable("查询超时")
    if now < _NEXT_SEARCH:
        time.sleep(_NEXT_SEARCH - now)
    _NEXT_SEARCH = time.monotonic() + _SEARCH_GAP
    query = ["--is-at-me"] if direction == "mention" else ["--sender", user]
    response = _cli(deadline, "im", "+messages-search", "--as", "user", *query,
                    "--start", start.isoformat(), "--no-reactions", "--page-size", str(_LIMIT),
                    "--json", "--jq", _PROJECTION)
    rows, more = response.get("messages"), response.get("has_more")
    if type(more) is not bool or not isinstance(rows, list):
        raise _Unavailable("返回格式异常")
    chats, seen = {}, set()
    for row in rows[:_LIMIT]:
        if not isinstance(row, dict) or type(row.get("deleted")) is not bool:
            raise _Unavailable("结果字段不完整")
        if row["deleted"]:
            continue
        chat, message, kind = row.get("chat_id"), row.get("message_id"), row.get("chat_type")
        if kind not in ("group", "p2p") or not all(isinstance(v, str) and v for v in (chat, message)):
            raise _Unavailable("缺少会话或消息标识")
        try:
            created = datetime.fromisoformat(row["create_time"])
            if created.tzinfo is None:
                created = created.replace(tzinfo=_ZONE)
            if created.astimezone(_ZONE).date() != start.date() or message in seen:
                continue
            at = int(created.timestamp() * 1000)
        except (ValueError, KeyError, TypeError, OverflowError, OSError):
            raise _Unavailable("消息时间格式异常") from None
        seen.add(message)
        item = chats.setdefault(chat, dict(group=direction, state=_DIRECTIONS[direction], count=0,
                                           tone="live" if direction == "mention" else "ok", at=-1))
        item["count"] += 1
        if at > item["at"]:
            item["at"] = at
            item["meta"] = "群聊" if kind == "group" else "单聊"
            item["title"] = label(row.get("chat_name")) if kind == "group" else ""
    return chats, len(seen), more or len(rows) > _LIMIT


def _error(reason):
    return dict(state="error", headline="飞书暂不可用", detail=reason, attention=0, items=[])


def feishu():
    """Read at most one page per direction under a single ten-second budget."""
    deadline = time.monotonic() + 10
    start = datetime.now(_ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    batches, counts, issues = {}, {}, []
    truncated = False
    if not _QUERY_LOCK.acquire(timeout=max(0, deadline - time.monotonic())):
        return _error("查询超时")
    try:
        app, user, aliases = _configured_account()
        status = _identity(deadline, app, user)
        for key in ("mention", "sent"):
            # The first read can renew the existing grant. Verify it before
            # displaying anything or querying the second direction.
            if key == "sent" and status == "needs_refresh" and _identity(deadline, app, user) != "ready":
                return _error("飞书个人授权尚未恢复")
            try:
                chats, count, more = _search(deadline, start, user, key)
            except _Unavailable as exc:
                issues.append(("提及" if key == "mention" else "已发") + str(exc))
                continue
            batches[key] = chats
            counts[key] = ("至少 " if more else "") + str(count)
            truncated |= more
    except _Unavailable as exc:
        return _error(str(exc))
    finally:
        _QUERY_LOCK.release()
    if not batches:
        return _error(" · ".join(issues))

    # Chat links are live-only. Never export message IDs or infer an exact message link.
    ids = sorted({chat for chats in batches.values() for chat in chats})
    numbers = {chat: index for index, chat in enumerate(ids, 1)}
    items = []
    for chats in batches.values():
        for chat, item in chats.items():
            if re.fullmatch(r"oc_[0-9a-f]{32}", chat):
                item["url"] = "https://applink.feishu.cn/client/chat/open?openChatId=" + chat
                if item["meta"] == "单聊":
                    alias = label(aliases.get(chat), 28)
                    if not re.search(r"(?:oc_|ou_|om_|[\\/])", alias):
                        item["title"] = alias
            if not item["title"]:
                item["title"] = f"{item['meta']} {numbers[chat]:02d}"
            item["ref"] = f"{item.pop('count')} 条消息"
            items.append(item)
    items.sort(key=lambda item: -item["at"])
    headline = f"{counts['mention']} 条提及" if "mention" in counts else "提及暂不可用"
    detail = []
    if "sent" in counts:
        detail.append(f"今日已发 {counts['sent']} 条（已列 {len(batches['sent'])} 组）")
    if issues:
        detail.append(f"已查到 {len(ids)} 个会话")
    else:
        scope = "已见" if truncated else "共"
        detail.append(f"两类去重{scope} {len(ids)} 个会话")
    if truncated:
        issues.append("每类仅取首批 50 条，顺序不保证")
    return dict(state="partial" if issues else "ok" if items else "empty",
                headline=headline, detail=" · ".join(detail + issues), attention=0, items=items)
