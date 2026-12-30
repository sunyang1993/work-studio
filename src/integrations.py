"""Zero-dependency direct HTTP adapters for GitHub, ZenTao, and Jenkins.

Allows any open-source or multi-user Work Studio deployment to configure
per-user credentials directly in the UI without local CLI tools.
"""
import base64
from datetime import datetime, timedelta, timezone
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from display_text import label


_CST = timezone(timedelta(hours=8))
_JOBS_TREE = "jobs[name,inQueue,lastBuild[number,building,result,timestamp,actions[causes[userId]]]]"
_JENKINS_RESULTS = {
    "SUCCESS": ("成功", "ok"),
    "FAILURE": ("失败", "bad"),
    "UNSTABLE": ("不稳定", "warn"),
    "ABORTED": ("已中止", "muted"),
    "NOT_BUILT": ("未构建", "muted"),
}


class IntegrationError(Exception):
    """Safe, user-facing integration configuration or fetch error."""


def _now_ms():
    return int(time.time() * 1000)


def _clean_base_url(raw):
    u = (raw or "").strip().rstrip("/")
    parsed = urlsplit(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise IntegrationError("站点地址必须以 http:// 或 https:// 开头")
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def _http_json(url, *, headers=None, data=None, timeout=8):
    req = Request(url, data=data, headers=headers or {})
    if data is not None and "Content-Type" not in (headers or {}):
        req.add_header("Content-Type", "application/json")
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2 * 1024 * 1024)
    return json.loads(raw.decode("utf-8"))


def _parse_iso_ms(text):
    if not isinstance(text, str) or len(text) < 10:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_CST)
        if dt.year > 1970:
            return int(dt.timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _card_error(source, detail):
    return dict(state="error", headline=f"{source} 暂不可用", detail=detail,
                attention=0, items=[], checked=_now_ms())


# ---------------------------------------------------------------------------
# GitHub REST API v3 Adapter
# ---------------------------------------------------------------------------
def github_from_env():
    token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if not token:
        return dict(
            state="empty",
            headline="未配置",
            detail="点击顶部「配置中心」绑定 GitHub Token，即可追踪 PR 评审与 Issues",
            attention=0,
            items=[],
            checked=_now_ms(),
        )
    repos = (os.environ.get("GITHUB_REPOS") or "").strip()
    try:
        return fetch_github({"token": token, "repos": repos})
    except IntegrationError as exc:
        return _card_error("GitHub", str(exc))


def fetch_github(cfg):
    token = (cfg.get("token") or "").strip()
    if not token:
        raise IntegrationError("请填写 GitHub Personal Access Token")
    api_base = _clean_base_url(cfg.get("apiUrl") or "https://api.github.com")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "WorkStudio/0.7.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        me = _http_json(f"{api_base}/user", headers=headers, timeout=8)
        login = (me.get("login") or "").strip()
        if not login:
            raise IntegrationError("无法识别 GitHub 登录身份")
    except HTTPError as exc:
        if exc.code in (401, 403):
            raise IntegrationError("GitHub Token 无效或权限不足（需至少 repo / read:user 权限）") from None
        raise IntegrationError(f"GitHub 接口错误（HTTP {exc.code}）") from None
    except (URLError, TimeoutError, OSError, ValueError):
        raise IntegrationError("无法连接 GitHub API，请检查网络或代理设置") from None

    items = []
    seen_urls = set()
    review_cnt = 0
    assigned_cnt = 0
    ci_fail_cnt = 0

    def _add_search(q, group, state_lbl, tone):
        nonlocal review_cnt, assigned_cnt
        try:
            url = f"{api_base}/search/issues?q={quote(q)}&sort=updated&order=desc&per_page=20"
            data = _http_json(url, headers=headers, timeout=8)
            for row in data.get("items") or []:
                html_url = row.get("html_url") or ""
                if html_url in seen_urls:
                    continue
                seen_urls.add(html_url)
                repo_url = row.get("repository_url") or ""
                repo_name = "/".join(repo_url.rstrip("/").split("/")[-2:]) if "/" in repo_url else ""
                num = row.get("number")
                is_pr = "pull_request" in row
                prefix = "PR" if is_pr else "Issue"
                at_ms = _parse_iso_ms(row.get("updated_at") or row.get("created_at"))
                items.append(dict(
                    title=label(row.get("title") or f"{prefix} #{num}"),
                    ref=f"{repo_name}#{num}" if repo_name and num else f"#{num}",
                    group=group,
                    state=state_lbl,
                    tone=tone,
                    at=at_ms,
                    meta=f"{prefix} · @{((row.get('user') or {}).get('login') or '')}".strip(" ·"),
                    workspace=repo_name,
                    url=html_url,
                ))
                if group == "review":
                    review_cnt += 1
                else:
                    assigned_cnt += 1
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            pass

    _add_search(f"is:open is:pr review-requested:{login}", "review", "待我评审", "warn")
    _add_search(f"is:open assignee:{login}", "assigned", "指派给我", "live")

    raw_repos = (cfg.get("repos") or "").strip()
    repo_list = [r.strip() for r in re.split(r"[,;\s]+", raw_repos) if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", r.strip())][:5]
    for repo in repo_list:
        try:
            runs = _http_json(f"{api_base}/repos/{repo}/actions/runs?per_page=3", headers=headers, timeout=7)
            for run in runs.get("workflow_runs") or []:
                status = run.get("status") or ""
                concl = run.get("conclusion") or ""
                if status in ("in_progress", "queued"):
                    st_lbl, tone = "运行中", "live"
                elif concl == "failure":
                    st_lbl, tone = "CI 失败", "bad"
                    ci_fail_cnt += 1
                elif concl == "success":
                    st_lbl, tone = "CI 通过", "ok"
                else:
                    st_lbl, tone = concl or status or "未知", "muted"
                items.append(dict(
                    title=label(f"{repo} · {run.get('name') or 'Workflow'}"),
                    ref=f"#{run.get('run_number') or ''}",
                    group="ci",
                    state=st_lbl,
                    tone=tone,
                    at=_parse_iso_ms(run.get("updated_at") or run.get("created_at")),
                    meta=run.get("head_branch") or "",
                    workspace=repo,
                    url=run.get("html_url") or f"https://github.com/{repo}/actions",
                ))
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            pass

    attention = review_cnt + ci_fail_cnt
    parts = [f"@{login}"]
    if review_cnt:
        parts.append(f"待评审 {review_cnt}")
    parts.append(f"指派给我 {assigned_cnt}")
    if ci_fail_cnt:
        parts.append(f"CI 失败 {ci_fail_cnt}")
    headline = f"{review_cnt} 个待评审" if review_cnt else f"{ci_fail_cnt} 个 CI 失败" if ci_fail_cnt else f"{len(items)} 项动态" if items else "暂无待处理"
    return dict(
        state="ok" if items else "empty",
        headline=headline,
        detail=" · ".join(parts),
        attention=attention,
        items=items[:50],
        checked=_now_ms(),
    )


# ---------------------------------------------------------------------------
# Direct HTTP Jenkins REST API Adapter (for self-configured users)
# ---------------------------------------------------------------------------
def fetch_jenkins_http(cfg):
    base = _clean_base_url(cfg.get("url"))
    user = (cfg.get("username") or "").strip()
    token = (cfg.get("apiToken") or "").strip()
    prefix = (cfg.get("jobPrefix") or "").strip()
    if not user or not token:
        raise IntegrationError("请填写 Jenkins 用户名和 API Token")
    auth_b64 = base64.b64encode(f"{user}:{token}".encode("utf-8")).decode("ascii")
    headers = {"Authorization": f"Basic {auth_b64}", "User-Agent": "WorkStudio/0.7.0"}
    try:
        who = _http_json(f"{base}/whoAmI/api/json?tree=name,authenticated,anonymous", headers=headers, timeout=8)
        if who.get("authenticated") is not True or who.get("anonymous") is not False:
            raise IntegrationError("Jenkins 认证失败，请核对用户名和 API Token")
        who_name = who.get("name") or user
        data = _http_json(f"{base}/api/json?tree={quote(_JOBS_TREE)}", headers=headers, timeout=8)
        jobs = data.get("jobs")
        if not isinstance(jobs, list):
            raise IntegrationError("Jenkins 返回的任务列表格式异常")
    except IntegrationError:
        raise
    except HTTPError as exc:
        if exc.code in (401, 403):
            raise IntegrationError("Jenkins 认证失败（HTTP 401/403），请核对用户名和 API Token") from None
        raise IntegrationError(f"Jenkins 请求失败（HTTP {exc.code}）") from None
    except (URLError, TimeoutError, OSError, ValueError):
        raise IntegrationError("无法连接到 Jenkins 站点，请核对地址和网络连通性") from None

    now = time.time() * 1000
    entries = []
    for job in jobs:
        name = job.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            continue
        if prefix and not name.startswith(prefix):
            continue
        title = name.removeprefix(prefix) if prefix and len(name) > len(prefix) else name
        url = f"{base}/job/{name}/"
        queued = bool(job.get("inQueue"))
        build = job.get("lastBuild")
        if not isinstance(build, dict):
            entries.append((1 if queued else 3, 0, False, queued, dict(
                title=title, ref="", at=None, group="running" if queued else "other",
                state="排队中" if queued else "暂无构建", meta="暂无构建记录",
                tone="live" if queued else "muted", url=url,
            )))
            continue
        num = build.get("number")
        stamp = build.get("timestamp")
        running = bool(build.get("building"))
        if type(num) is not int or type(stamp) is not int:
            continue
        state, tone = ("构建中", "live") if running else _JENKINS_RESULTS.get(build.get("result"), ("未知", "muted"))
        active = running or queued
        failed = not active and build.get("result") == "FAILURE" and 0 <= now - stamp <= 86400000
        when = datetime.fromtimestamp(stamp / 1000, _CST).strftime("%m-%d %H:%M")
        group = "running" if active else {"FAILURE": "failed", "SUCCESS": "success"}.get(build.get("result"), "other")
        item = dict(
            title=title, ref=f"#{num}", group=group, at=stamp, state=state, tone=tone,
            meta=when + (" · 另有排队" if queued else ""), url=f"{url}{num}/",
        )
        # Check if triggered by current user
        for act in build.get("actions") or []:
            causes = act.get("causes") if isinstance(act, dict) else None
            if isinstance(causes, list) and any(
                isinstance(c, dict) and c.get("userId") in (user, who_name) for c in causes
            ):
                item["mine"] = True
                break
        if queued and not running:
            item["queued"] = True
        rank = 0 if failed else 1 if active else 2 if group == "failed" else 3
        entries.append((rank, -stamp, failed, active, item))

    entries.sort(key=lambda e: e[:2])
    failed_24h = sum(e[2] for e in entries)
    active_cnt = sum(e[3] for e in entries)
    fail_total = sum(e[-1]["group"] == "failed" for e in entries)
    detail = f"运行或排队 {active_cnt} · 失败 {fail_total}（近 24 小时 {failed_24h}）"
    return dict(
        state="ok" if entries else "empty",
        headline=f"{len(entries)} 个团队任务",
        detail=detail,
        attention=failed_24h,
        items=[e[-1] for e in entries[:50]],
        checked=_now_ms(),
    )


# ---------------------------------------------------------------------------
# Direct HTTP ZenTao REST API v1 Adapter (ZenTao 15+ standard API)
# ---------------------------------------------------------------------------
def fetch_zentao_http(cfg):
    base = _clean_base_url(cfg.get("url"))
    account = (cfg.get("account") or "").strip()
    password = (cfg.get("password") or "")
    if not account or not password:
        raise IntegrationError("请填写禅道账号和密码")
    try:
        tok_resp = _http_json(
            f"{base}/api.php/v1/tokens",
            data=json.dumps({"account": account, "password": password}).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "WorkStudio/0.7.0"},
            timeout=8,
        )
        token = (tok_resp.get("token") or "").strip()
        if not token:
            raise IntegrationError(tok_resp.get("error") or "禅道登录失败，请核对账号密码")
    except IntegrationError:
        raise
    except HTTPError as exc:
        if exc.code in (400, 401, 403):
            raise IntegrationError("禅道账号或密码错误，或站点未开启 REST API v1") from None
        raise IntegrationError(f"禅道登录请求失败（HTTP {exc.code}）") from None
    except (URLError, TimeoutError, OSError, ValueError):
        raise IntegrationError("无法连接禅道站点，请核对地址与网络") from None

    headers = {"Token": token, "User-Agent": "WorkStudio/0.7.0"}
    specs = [
        ("bugs", "bug", "Bug", "title", {"active": "活跃"}),
        ("stories", "story", "需求", "title", {"active": "激活"}),
        ("tasks", "task", "任务", "name", {"doing": "进行中", "wait": "未开始"}),
    ]
    entries, counts = [], []
    for plural, module, cat, title_field, valid_states in specs:
        rows = []
        for ep in (f"{base}/api.php/v1/my/{plural}?limit=50", f"{base}/api.php/v1/{plural}?limit=50&assignedTo={quote(account)}"):
            try:
                data = _http_json(ep, headers=headers, timeout=8)
                cand = data.get(plural) if isinstance(data, dict) else None
                if isinstance(cand, list):
                    rows = cand
                    break
            except (HTTPError, URLError, TimeoutError, OSError, ValueError):
                continue
        active_rows = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            assigned = r.get("assignedTo")
            assigned_acct = assigned.get("account") if isinstance(assigned, dict) else assigned
            if assigned_acct and assigned_acct != account:
                continue
            st = r.get("status")
            if st in valid_states:
                active_rows.append(r)
        counts.append(f"{cat} {len(active_rows)}")
        for r in active_rows:
            num = r.get("id")
            if not isinstance(num, int):
                continue
            pri = r.get("pri")
            priority = int(pri) if str(pri) in ("1", "2", "3", "4") else 5
            title = label(r.get(title_field) or f"{cat} #{num}")
            item = dict(
                title=title,
                ref=f"{cat} #{num}",
                group=module,
                state=valid_states[r["status"]],
                meta=f"P{priority}" if priority < 5 else "未设优先级",
                tone="warn" if priority <= 2 else "live",
                url=f"{base}/{module}-view-{num}.html",
            )
            at_ms = _parse_iso_ms(r.get("lastEditedDate") or r.get("openedDate"))
            if at_ms:
                item["at"] = at_ms
            entries.append((priority, -num, item))

    entries.sort(key=lambda e: e[:2])
    return dict(
        state="ok" if entries else "empty",
        headline=f"{len(entries)} 项待处理",
        detail="指派给我 · " + " · ".join(counts),
        attention=len(entries),
        items=[e[2] for e in entries[:50]],
        checked=_now_ms(),
    )


def fetch_integration(source, cfg):
    if source == "github":
        return fetch_github(cfg)
    if source == "jenkins":
        return fetch_jenkins_http(cfg)
    if source == "zentao":
        return fetch_zentao_http(cfg)
    raise IntegrationError(f"不支持的数据源类型：{source}")
