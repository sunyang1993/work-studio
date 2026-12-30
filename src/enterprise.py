"""Read-only local integrations. Never return API or CLI payloads to the UI."""
import json
import os
import re
import runpy
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote

from display_text import label

_ZT = os.environ.get("STUDIO_ZENTAO_URL", "").rstrip("/")
_ACCOUNT = os.environ.get("STUDIO_ZENTAO_ACCOUNT", "")
_PROFILE = f"{_ACCOUNT}@{_ZT}"
_PREFIX = os.environ.get("JENKINS_JOB_PREFIX", "")
_JENKINS = os.environ.get("STUDIO_JENKINS_URL", "")
_JOBS = "jobs[name,inQueue,lastBuild[number,building,result,timestamp,actions[causes[userId]]]]"
_CST = timezone(timedelta(hours=8))
_TYPES = {
    "bugs": ("bug", "Bug", "title", {"active": "活跃"}),
    "stories": ("story", "需求", "title", {"active": "激活"}),
    "tasks": ("task", "任务", "name", {"doing": "进行中", "wait": "未开始"}),
}


def _error(source, detail):
    return dict(state="error", headline=f"{source} 暂不可用", detail=detail,
                attention=0, items=[])


def _cli(deadline, *args):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    command = [str(Path.home() / ".local/bin/zentao"), *args, "--quiet", "--format=json"]
    proc = subprocess.run(command, shell=False, check=True, timeout=min(7, remaining),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL)
    response = json.loads(proc.stdout)
    if not isinstance(response, dict) or response.get("ok") is not True:
        raise ValueError
    return response


def _assigned(kind, title_field, deadline):
    """Read a bounded sequence; never count duplicate pages as new work."""
    rows = {}
    total = None
    for page in range(1, 21):
        payload = _cli(deadline, "--profile", _PROFILE, "my", kind,
                       f"--fields=id,status,assignedTo,pri,{title_field},lastEditedDate",
                       "--page-size=50", f"--page={page}")
        data, meta = payload["data"], payload["meta"]
        if not isinstance(data, list) or not isinstance(meta, dict):
            raise ValueError
        if page == 1:
            total = meta["total"]
        if (type(total) is not int or total < 0 or meta["total"] != total
                or meta.get("page", page) != page or type(meta["hasMore"]) is not bool):
            raise ValueError
        for row in data:
            if not isinstance(row, dict) or row.get("assignedTo") != _ACCOUNT:
                raise PermissionError
            number = row["id"]
            if type(number) is not int or number <= 0 or number in rows:
                raise ValueError
            rows[number] = row
        if not meta["hasMore"] and len(rows) == total:
            return rows.values()
        if not data or not meta["hasMore"] or len(rows) >= total:
            break
    raise ValueError


def _work_fields(row, title):
    """Use only a single explicit environment and the tracker-provided edit time."""
    fields = {}
    environment = row.get("environment")
    if type(environment) in (str, int) and re.fullmatch(r"[1-9]\d{1,2}", str(environment)):
        fields["environment"] = str(environment)
    else:
        matches = re.findall(r"环境(?:号)?\s*[:：#]?\s*([1-9][0-9]{1,2})(?![\d./、-])"
                             r"|(?<![\d#./、-])([1-9][0-9]{1,2})\s*号?环境", title)
        numbers = {a or b for a, b in matches}
        if len(numbers) == 1:
            fields["environment"] = numbers.pop()
    edited = row.get("lastEditedDate")
    if isinstance(edited, str) and 16 <= len(edited) <= 35:
        try:
            changed = datetime.fromisoformat(edited.replace("Z", "+00:00"))
            if changed.tzinfo is None:
                changed = changed.replace(tzinfo=_CST)
            if changed.year > 1970:
                fields["at"] = int(changed.timestamp() * 1000)
        except (ValueError, OverflowError, OSError):
            pass
    return fields


def zentao():
    """Only count active bugs/stories and waiting or ongoing tasks assigned to me."""
    deadline = time.monotonic() + 18
    try:
        profile = _cli(deadline, "profile", "show", _PROFILE)["data"]
        if not isinstance(profile, dict) or any(profile.get(k) != v for k, v in (
                ("server", _ZT), ("account", _ACCOUNT), ("key", _PROFILE))):
            raise PermissionError
        entries, counts, gaps = [], [], []
        for kind, (module, category, title_field, states) in _TYPES.items():
            try:
                rows = _assigned(kind, title_field, deadline)
            except PermissionError:
                raise
            except (TimeoutError, subprocess.TimeoutExpired):
                gaps.append(category + "查询超时")
                continue
            except (OSError, subprocess.CalledProcessError, KeyError, TypeError, ValueError):
                gaps.append(category + "数据不完整")
                continue
            active = [r for r in rows if r.get("status") in states]
            counts.append(f"{category} {len(active)}")
            for row in active:
                number, pri = row["id"], row.get("pri")
                priority = int(pri) if type(pri) in (int, str) and str(pri) in ("1", "2", "3", "4") else 5
                raw = row.get(title_field)
                title = label(raw) if isinstance(raw, str) else ""
                item = dict(title=title or f"{category}标题未显示", ref=f"{category} #{number}",
                            group=module, state=states[row["status"]],
                            meta=f"P{priority}" if priority < 5 else "未设优先级",
                            tone="warn" if priority <= 2 else "live",
                            url=f"{_ZT}/{module}-view-{number}.html")
                item.update(_work_fields(row, title))
                entries.append((priority, -number, item))
        if not counts:
            return _error("禅道", " · ".join(gaps))
        entries.sort(key=lambda entry: entry[:2])
        if len(entries) > 50:
            counts.append("列出前 50 项")
        return dict(state="partial" if gaps else ("ok" if entries else "empty"),
                    headline=("已查到 " if gaps else "") + f"{len(entries)} 项待处理",
                    detail="指派给我 · " + " · ".join(counts + gaps),
                    attention=len(entries), items=[item for _, _, item in entries[:50]])
    except PermissionError:
        return _error("禅道", "账号、站点或指派人不匹配，已停止读取")
    except (TimeoutError, subprocess.TimeoutExpired):
        return _error("禅道", "核验个人配置超时")
    except (OSError, subprocess.CalledProcessError, KeyError, TypeError, ValueError):
        return _error("禅道", "无法核验本机禅道 CLI 和个人配置")


_RESULTS = {"SUCCESS": ("成功", "ok"), "FAILURE": ("失败", "bad"),
            "UNSTABLE": ("不稳定", "warn"), "ABORTED": ("已中止", "muted"),
            "NOT_BUILT": ("未构建", "muted")}


def _started_by_me(build):
    # Jenkins exposes direct triggers separately from upstream builds and queue entries.
    actions = build.get("actions")
    if not isinstance(actions, list):
        return False
    for action in actions:
        causes = action.get("causes") if isinstance(action, dict) else None
        if isinstance(causes, list) and any(
                isinstance(cause, dict) and cause.get("_class") == "hudson.model.Cause$UserIdCause"
                and cause.get("userId") == "CJ0204" for cause in causes):
            return True
    return False


def _job(job, now):
    name = job["name"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise ValueError
    title = name.removeprefix(_PREFIX) if _PREFIX else name
    url = f"{_JENKINS}job/{name}/"
    queued, build = job["inQueue"], job["lastBuild"]
    if type(queued) is not bool:
        raise ValueError
    if build is None:
        return (1 if queued else 3, 0, False, queued,
                dict(title=title, ref="", at=None, group="running" if queued else "other",
                     state="排队中" if queued else "暂无构建",
                     meta="暂无构建记录", tone="live" if queued else "muted", url=url))
    number, stamp, running = build["number"], build["timestamp"], build["building"]
    if (type(number) is not int or number <= 0 or type(stamp) is not int
            or stamp <= 0 or type(running) is not bool):
        raise ValueError
    state, tone = ("构建中", "live") if running else _RESULTS[build["result"]]
    active = running or queued
    failed = not active and build["result"] == "FAILURE" and 0 <= now - stamp <= 86400000
    when = datetime.fromtimestamp(stamp / 1000, _CST).strftime("%m-%d %H:%M")
    group = "running" if active else {"FAILURE": "failed", "SUCCESS": "success"}.get(build["result"], "other")
    item = dict(title=title, ref=f"#{number}", group=group, at=stamp, state=state, tone=tone,
                meta=when + (" · 另有排队" if queued else ""), url=f"{url}{number}/")
    if _started_by_me(build):
        item["mine"] = True
    if queued and not running:
        item["queued"] = True
    rank = 0 if failed else 1 if active else 2 if group == "failed" else 3
    return (rank, -stamp, failed, active, item)


def jenkins():
    """Query only fixed read endpoints through the local supervisor's no-redirect client."""
    try:
        api = runpy.run_path(str(Path.home() / ".codex/tools/jenkins-supervisor.py"))
        auth = api["get_jenkins_credentials"]()
        if not auth or auth[0] != "CJ0204":
            return _error("Jenkins", "本机未配置预期的 Jenkins 账号")
        who = json.loads(api["_request"](
            _JENKINS + "whoAmI/api/json?tree=name,authenticated,anonymous", auth, 5))
        if (who.get("name") != "CJ0204" or who.get("authenticated") is not True
                or who.get("anonymous") is not False):
            return _error("Jenkins", "当前 Jenkins 身份不匹配")
        jobs = json.loads(api["_request"](_JENKINS + "api/json?tree=" + quote(_JOBS), auth, 7))["jobs"]
        if not isinstance(jobs, list):
            raise ValueError
        entries, gaps, now = [], 0, time.time() * 1000
        for job in jobs:
            try:
                if not _PREFIX or job["name"].startswith(_PREFIX):
                    entries.append(_job(job, now))
            except (KeyError, AttributeError, TypeError, ValueError, OSError, OverflowError):
                gaps += 1
        if gaps and not entries:
            return _error("Jenkins", "任务数据不完整")
        entries.sort(key=lambda entry: entry[:2])
        failed = sum(entry[2] for entry in entries)
        active = sum(entry[3] for entry in entries)
        failures = sum(entry[-1]["group"] == "failed" for entry in entries)
        detail = f"运行或排队 {active} · 失败 {failures}（其中近 24 小时 {failed}）"
        if gaps:
            detail += f" · 缺少 {gaps} 项"
        if len(entries) > 50:
            detail += " · 列出前 50 项"
        return dict(state="partial" if gaps else ("ok" if entries else "empty"),
                    headline=f"{len(entries)} 个团队任务", detail=detail,
                    attention=failed, items=[entry[-1] for entry in entries[:50]])
    except HTTPError as exc:
        return _error("Jenkins", f"只读请求失败（HTTP {exc.code}）")
    except (TimeoutError, subprocess.TimeoutExpired):
        return _error("Jenkins", "只读查询超时")
    except URLError as exc:
        return _error("Jenkins", "只读查询超时" if isinstance(exc.reason, TimeoutError)
                      else "无法连接到 Jenkins")
    except (OSError, KeyError, ValueError, AttributeError, TypeError, ImportError):
        return _error("Jenkins", "无法读取本机监督器或服务响应")
