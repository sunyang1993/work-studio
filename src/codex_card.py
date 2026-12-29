"""Project the selected day's sanitized Codex events into a read-only service card."""
from collections import Counter
from dataclasses import dataclass

from display_text import label
from today import local_day, session_uuid


_RECENT_MS = 10 * 60 * 1000
_ACTIONS = ("ask", "aborted", "started", "finished", "reply", "tool")
_ROLES = ("主会话", "子代理")


@dataclass
class _Session:
    role: int
    calls: int = 0
    at: int = -1
    action: str = ""
    signal_at: int = -1
    signal: str = ""

    def add(self, at, action, call):
        self.calls += int(bool(call) or action == "tool")
        if at >= self.at:
            self.at, self.action = at, action
        # Match model.mjs activityAt: tool activity alone never clears a question
        # or interruption. Preserve the source order for events in the same ms.
        if action != "tool" and at >= self.signal_at:
            self.signal_at, self.signal = at, action

    def status(self, recent_since):
        if self.signal == "ask":
            return "attention", "warn", "待回复"
        if self.signal == "aborted":
            return "attention", "warn", "中断待核实"
        if self.action == "finished":
            return "done", "ok", "回合已结束"
        if recent_since is not None and self.at >= recent_since:
            return "recent", "live", "近 10 分钟活跃"
        return "other", "muted", "较早活动"


def codex(activity, copy_ids=None):
    """Use Today.collect's day and capture time, never a live process or wall clock."""
    now = activity["at"]
    current = activity["day"] == local_day(now)
    recent_since = now - _RECENT_MS if current else None
    ai = activity.get("summary", {}).get("ai", {})
    incomplete = bool(ai.get("errors"))
    sessions = {}
    for event in activity["events"]:
        if not isinstance(event, (list, tuple)) or len(event) != 5:
            incomplete = True
            continue
        at, sid, role, action, call = event
        if (type(at) is not int or at < 0 or type(sid) is not int or sid <= 0
                or type(role) is not int or role not in (0, 1)
                or action not in _ACTIONS or call not in (0, 1)):
            incomplete = True
            continue
        if at > now:
            continue
        if sid not in sessions:
            sessions[sid] = _Session(role)
        sessions[sid].add(at, action, call)

    if not sessions:
        if incomplete:
            return dict(state="error", headline="未获取有效会话", detail="Codex 记录读取不完整",
                        attention=0, items=[])
        return dict(state="empty", headline="暂无会话", detail="所选日期没有 Codex 活动记录",
                    attention=0, items=[])

    titles = activity.get("titles", {})
    items = []
    groups = Counter()
    main = 0
    for sid, session in sessions.items():
        role = session.role
        main += int(role == 0)
        group, tone, state = session.status(recent_since)
        groups[group] += 1
        title = label(titles.get(sid, titles.get(str(sid))), 52)
        item = dict(
            title=title or f"未命名{_ROLES[role]}", ref=f"{_ROLES[role]} {sid:04d}",
            meta=f"{session.calls} 次工具调用", at=session.at, sessionId=sid,
            attentionAt=session.signal_at if group == "attention" else None,
            role=role, calls=session.calls, provider="Codex", group=group, tone=tone, state=state,
            source=activity.get("kinds",{}).get(sid, "sub" if role else "main"),
        )
        parent = activity.get("parents", {}).get(sid)
        if role == 1 and type(parent) is int and parent != sid and parent in sessions:
            item["parentId"] = parent
        identifier = session_uuid((copy_ids or {}).get(sid))
        if identifier:
            item["copyId"] = identifier
        items.append(item)
    rank = {"attention": 0, "recent": 1, "done": 2, "other": 2}
    items.sort(key=lambda item: (rank[item["group"]], -item["at"], item["sessionId"]))
    headline = f"{main} 个主会话 · {len(items) - main} 个子代理"
    detail = f"{groups['attention']} 个待处理"
    if current:
        detail += f" · 近 10 分钟活跃 {groups['recent']}"
    detail += f" · 回合已结束 {groups['done']}"
    if incomplete:
        detail += " · 部分记录读取失败"
    return dict(state="partial" if incomplete else "ok", headline=headline, detail=detail,
                attention=groups["attention"], items=items)
