"""Work Studio: multi-user SQLite platform and local desktop app."""
import argparse
import base64
import concurrent.futures as futures
import datetime as dt
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import zipfile
from urllib.parse import urlsplit

from agents import claude, orca, paseo
from auth_db import StudioDB, AuthError, RateLimitError, LOGIN_HTML
from enterprise import jenkins, zentao
from today import Today, now_ms, local_day, stamp, STEP
from gravity import antigravity
from codex_card import codex
from feishu_card import feishu
from company_mail import mailbox, connect as connect_mail, _Problem as MailProblem
import codex_actions
import imap_mail
import integrations

SOURCES={'antigravity':antigravity,'feishu':feishu,'mail':mailbox,'orca':orca,'paseo':paseo,'claude':claude,'zentao':zentao,'jenkins':jenkins,'github':integrations.github_from_env}
TTL={'antigravity':45,'feishu':150,'mail':180,'orca':25,'paseo':25,'claude':25,'zentao':150,'jenkins':55,'github':90}
FAIL={'state':'error','headline':'读取失败','detail':'请检查本机数据源或权限','attention':0,'items':[]}


def _empty_activity(day):
    now = now_ms()
    start = stamp(day + 'T00:00:00+08:00')
    today = local_day(now)
    n = min(144, max(1, 1 + (now - start) // STEP)) if day == today else 144
    bins = [[[0] * 7, 0, [0] * 5, [0] * 5] for _ in range(n)]
    empty_sum = dict(files=0, errors=0, live=True, failedFiles=0, skippedRows=0, retainedFiles=0, retriedFiles=0, reasons=[])
    return dict(
        start=start, bins=bins, unique=[0, 0], events=[], titles={}, kinds={}, parents={},
        latest={'ai': 0, 'mac': 0}, summary={'ai': dict(empty_sum), 'mac': dict(empty_sum)},
        at=now, day=day, appActivity={},
    )


def _empty_services(user, mail_card):
    now = now_ms()
    blank = lambda title: dict(state='empty', headline='暂无数据', detail=f'等待 {user["displayName"]} 上报或配置', attention=0, items=[], checked=now)
    svcs = {k: blank(k) for k in ('codex', 'feishu', 'orca', 'antigravity', 'paseo', 'claude', 'zentao', 'jenkins', 'github')}
    svcs['mail'] = mail_card
    return svcs


class Board:
    def __init__(self,collector=None,adapters=None,db=None):
        self.collector=collector or Today()
        self.replay=Today()
        self.adapters=adapters if adapters is not None else SOURCES
        self.db=db or StudioDB()
        self.lock=threading.Lock()
        self.cache={}
        self.user_mail_cache={}
        self.user_int_cache={}
        self.trend_cache={}
        if self.adapters is SOURCES:
            threading.Thread(target=self._warmup_trend, daemon=True).start()

    def _user_integration_card(self, user, source, force=False):
        if not user or source not in ('github', 'zentao', 'jenkins'):
            return None
        cfgs = self.db.get_user_integrations(user['id'], mask_secrets=False)
        cfg = cfgs.get(source)
        if not cfg:
            return None
        key = (user['id'], source)
        now_m = time.monotonic()
        cached = self.user_int_cache.get(key)
        if cached and not force and now_m - cached[0] < TTL.get(source, 90):
            return dict(cached[1])
        try:
            card = integrations.fetch_integration(source, cfg)
        except integrations.IntegrationError as exc:
            lbl = {'github': 'GitHub', 'zentao': '禅道', 'jenkins': 'Jenkins'}[source]
            card = dict(state='error', headline=f'{lbl} 连接失败', detail=str(exc), attention=0, items=[], checked=now_ms())
        self.user_int_cache[key] = (now_m, card)
        return dict(card)

    def _warmup_trend(self):
        try:
            time.sleep(1.5)
            today = local_day(now_ms())
            base = dt.date.fromisoformat(today)
            for offset in range(6, 0, -1):
                day = (base - dt.timedelta(days=offset)).isoformat()
                with self.lock:
                    if day in self.trend_cache:
                        continue
                act = _activity(Today(), day)
                bins = (act or {}).get('bins') or []
                uniq = (act or {}).get('unique') or [0, 0]
                row = dict(
                    day=day,
                    mainCalls=sum(b[2][0] for b in bins),
                    subCalls=sum(b[3][0] for b in bins),
                    macEvents=sum(sum(b[0]) for b in bins if b[1]),
                    macSlots=sum(1 for b in bins if b[1]),
                    sessions=int(uniq[0]) + int(uniq[1]),
                )
                with self.lock:
                    self.trend_cache[day] = row
        except Exception:
            pass

    def refresh_source(self, name, user=None, day=None):
        if name == 'mail':
            return self.check_mail(user=user)
        if user and name in ('github', 'zentao', 'jenkins'):
            uc = self._user_integration_card(user, name, force=True)
            if uc is not None:
                return uc
        today = local_day(now_ms())
        day = day or today
        if user and not user.get('useLocalHost'):
            snap = self.db.get_snapshot(user['id'], day) or {}
            svcs = snap.get('services') or {}
            card = svcs.get(name)
            if isinstance(card, dict):
                return dict(card)
            return dict(state='empty', headline='暂无数据', detail=f'等待 {user["displayName"]} 上报或配置', attention=0, items=[], checked=now_ms())
        if name == 'codex':
            historical = day != today and self.adapters is SOURCES
            with self.lock:
                collector = self.replay if historical else self.collector
                activity = _activity(collector, day)
                return _codex_card(activity, collector)
        fn = self.adapters.get(name)
        if not fn:
            return None
        card = _read_card(fn)
        with self.lock:
            self.cache[name] = (time.monotonic(), card)
        return dict(card)

    def _user_imap_card(self, user, force=False):
        uid = user['id']
        cfg = self.db.get_user_imap(uid)
        if not cfg:
            return None
        now_m = time.monotonic()
        cached = self.user_mail_cache.get(uid)
        if cached and not force and now_m - cached[0] < 120:
            return dict(cached[1])
        try:
            card = imap_mail._fetch_with(cfg['host'], cfg['port'], cfg['email'], cfg['password'])
            card['imap']['source'] = 'sqlite'
        except imap_mail.ImapProblem as exc:
            card = dict(
                state='error', headline='IMAP 连接失败', detail=str(exc), attention=0, items=[],
                imap=dict(configured=True, email=cfg['email'], host=cfg['host'], port=cfg['port'], source='sqlite'),
            )
        card['checked'] = now_ms()
        self.user_mail_cache[uid] = (now_m, card)
        return dict(card)

    def check_mail(self, user=None):
        if user:
            ucard = self._user_imap_card(user, force=True)
            if ucard is not None:
                return ucard
            if not user.get('useLocalHost'):
                return dict(
                    state='pending', headline='未配置', detail='请使用下方 IMAP 账号密码登录你的公司邮箱',
                    attention=0, items=[], checked=now_ms(),
                    imap=dict(configured=False, email=user.get('email', ''), host='imap.exmail.qq.com', port=993, source=''),
                )
        with self.lock:
            card=_read_card(self.adapters['mail'])
            self.cache['mail']=(time.monotonic(),card)
            return card

    def trend(self,days=7,user=None):
        today=local_day(now_ms())
        base=dt.date.fromisoformat(today)
        out=[]
        if user and not user.get('useLocalHost'):
            for offset in range(days-1,-1,-1):
                day=(base-dt.timedelta(days=offset)).isoformat()
                snap=self.db.get_snapshot(user['id'], day) or {}
                act=snap.get('activity') or {}
                bins=act.get('bins') or []
                uniq=act.get('unique') or [0,0]
                out.append(dict(
                    day=day,
                    mainCalls=sum(b[2][0] for b in bins),
                    subCalls=sum(b[3][0] for b in bins),
                    macEvents=sum(sum(b[0]) for b in bins if b[1]),
                    macSlots=sum(1 for b in bins if b[1]),
                    sessions=int(uniq[0])+int(uniq[1]),
                ))
            return dict(days=out,at=now_ms())
        with self.lock:
            for offset in range(days-1,-1,-1):
                day=(base-dt.timedelta(days=offset)).isoformat()
                if day!=today and day in self.trend_cache:
                    out.append(self.trend_cache[day])
                    continue
                act=_activity(self.collector if day==today else Today(),day)
                bins=(act or {}).get('bins') or []
                main_calls=sum(b[2][0] for b in bins)
                sub_calls=sum(b[3][0] for b in bins)
                mac_events=sum(sum(b[0]) for b in bins if b[1])
                mac_slots=sum(1 for b in bins if b[1])
                uniq=(act or {}).get('unique') or [0,0]
                row=dict(day=day,mainCalls=main_calls,subCalls=sub_calls,
                         macEvents=mac_events,macSlots=mac_slots,
                         sessions=int(uniq[0])+int(uniq[1]))
                if day!=today:
                    self.trend_cache[day]=row
                out.append(row)
        return dict(days=out,at=now_ms())

    def report(self,day=None,force=False,user=None):
        today=local_day(now_ms())
        day=day or today
        if user and not user.get('useLocalHost'):
            snap = self.db.get_snapshot(user['id'], day) or {}
            act = snap.get('activity') or _empty_activity(day)
            ucard = self._user_imap_card(user, force=force)
            if ucard is None:
                ucard = dict(
                    state='pending', headline='未配置', detail='请展开下方 IMAP 表单登录个人邮箱',
                    attention=0, items=[], checked=now_ms(),
                    imap=dict(configured=False, email=user.get('email', ''), host='imap.exmail.qq.com', port=993, source=''),
                )
            svcs = _empty_services(user, ucard)
            if isinstance(snap.get('services'), dict):
                for k, v in snap['services'].items():
                    if k != 'mail' and isinstance(v, dict):
                        svcs[k] = v
            for src in ('github', 'zentao', 'jenkins'):
                uc = self._user_integration_card(user, src, force=force)
                if uc is not None:
                    svcs[src] = uc
            return dict(activity=act, services=svcs, machines=snap.get('machines', []), at=now_ms())

        historical=day!=today and self.adapters is SOURCES
        with self.lock, futures.ThreadPoolExecutor(max_workers=8) as pool:
            stamp_m=time.monotonic()
            work={}
            for name,fn in self.adapters.items():
                previous=self.cache.get(name)
                ttl=10 if previous and previous[1].get('connect') else TTL.get(name,30)
                if previous:
                    state=previous[1].get('state')
                    if force:
                        ttl=0 if ttl==10 or state in ('permission','error','partial') else 8
                    elif state=='error' and name in ('feishu','mail'):
                        ttl=30
                    if stamp_m-previous[0]<ttl:
                        continue
                work[name]=pool.submit(_read_card,fn)
            activity=_activity(self.replay if historical else self.collector,day)
            for name,job in work.items():
                value=job.result()
                self.cache[name]=(time.monotonic(),value)
            services={k:dict(v[1]) for k,v in self.cache.items()}
            if user:
                ucard = self._user_imap_card(user, force=force)
                if ucard is not None:
                    services['mail'] = ucard
                for src in ('github', 'zentao', 'jenkins'):
                    uc = self._user_integration_card(user, src, force=force)
                    if uc is not None:
                        services[src] = uc
            snap_m = (self.db.get_snapshot(user['id'], day) or {}).get('machines', []) if user else []
            report=dict(activity=activity,services=services,machines=snap_m,at=now_ms())
            if self.adapters is SOURCES:
                services['codex']=_codex_card(activity,self.replay if historical else self.collector)
                if activity:
                    for name,series in activity.get('appActivity',{}).items():
                        if name in services:
                            services[name]['desktop']=dict(day=day,series=series,
                                files=activity['summary']['mac']['files'])
                if historical:
                    current=_activity(self.collector,today)
                    report['currentCodex']=_codex_card(current,self.collector)
                    report['currentSummary']=(current or {}).get('summary',{})
            return report


def _read_card(adapter):
    try:
        value=dict(adapter())
    except Exception:
        value=FAIL.copy()
    value['checked']=now_ms()
    return value


def _activity(collector,day):
    try:
        return collector.collect(day)
    except (OSError,ValueError):
        return None


def _codex_card(activity,collector):
    try:
        card=codex(activity,getattr(collector,'copy_ids',None)) if activity else FAIL.copy()
    except (ValueError,TypeError,KeyError,OverflowError):
        card=FAIL.copy()
    return dict(card,checked=(activity or {}).get('at',now_ms()))


def _snapshot_card(name,card):
    clean={k:v for k,v in card.items() if k not in ('authorizationUrl','imap')}
    if 'items' in card:
        skip={'copyId','url'} if name=='feishu' else {'copyId'}
        clean['items']=[{k:v for k,v in item.items() if k not in skip} for item in card['items']]
    return clean


def render(template,bootstrap):
    if not bootstrap['live'] and 'report' in bootstrap:
        report=dict(bootstrap['report'])
        report['services']={k:_snapshot_card(k,v) for k,v in report.get('services',{}).items()}
        if 'currentCodex' in report:
            report['currentCodex']=_snapshot_card('codex',report['currentCodex'])
        if report.get('activity'):
            report['activity']={k:v for k,v in report['activity'].items() if k!='copyIds'}
        bootstrap=dict(bootstrap,report=report)
    data=json.dumps(bootstrap,ensure_ascii=True,separators=(',',':')).replace('<','\\u003c')
    html=template.replace('<script>','<script>window.workStudioNative='+data+';',1)
    if bootstrap['live']:
        html=html.replace("script-src 'unsafe-inline'", "script-src 'self' 'unsafe-inline'",1)
        html=html.replace("connect-src 'none'", "connect-src 'self'",1)
        html=html.replace('<script>','<script src="three.min.js"></script><script>',1)
    return html.encode('utf8')


class Request(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def _host_ok(self):
        if getattr(self.server, 'daemon', False):
            return True
        return self.headers.get('Host') == self.server.authority

    def _origin_ok(self):
        origin = self.headers.get('Origin')
        if not origin:
            return False
        if getattr(self.server, 'daemon', False):
            host = self.headers.get('Host') or ''
            return origin in ('http://' + host, 'https://' + host)
        return origin == 'http://' + self.server.authority

    def _client_ip(self):
        if getattr(self.server, 'daemon', False):
            xff = self.headers.get('X-Forwarded-For') or self.headers.get('X-Real-IP')
            if xff:
                return xff.split(',')[0].strip()[:64]
        return (self.client_address[0] if self.client_address else 'local')[:64]

    def _cookie_token(self):
        raw = self.headers.get('Cookie')
        if not raw:
            return None
        c = SimpleCookie()
        try:
            c.load(raw)
        except Exception:
            return None
        m = c.get('ws_session')
        return m.value if m else None

    def _current_user(self):
        tok = self._cookie_token()
        if tok:
            u = self.server.db.get_session_user(tok)
            if u:
                return u
        if not getattr(self.server, 'auth_required', False):
            return self.server.db.get_default_admin()
        return None

    def _read_json_body(self, max_bytes=65536):
        length = int(self.headers.get('Content-Length', '0'))
        if length <= 0 or length > max_bytes:
            raise AuthError('请求体大小异常')
        data = json.loads(self.rfile.read(length).decode('utf-8'))
        if not isinstance(data, dict):
            raise AuthError('参数格式无效')
        return data

    def _send_bytes(self, code, payload, media='text/plain', extra_headers=None):
        self.send_response(code)
        self.send_header('Content-Type', media + '; charset=utf-8')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        if payload:
            try:self.wfile.write(payload)
            except OSError:return

    def _send_json(self, code, obj, extra_headers=None):
        self._send_bytes(code, json.dumps(obj, separators=(',', ':'), ensure_ascii=False).encode('utf-8'), 'application/json', extra_headers)

    def do_POST(self):
        server=self.server
        if not self._host_ok():
            self.send_error(404)
            return
        url = urlsplit(self.path)
        if not url.path.startswith(server.prefix):
            self.send_error(404)
            return
        kind = url.path[len(server.prefix):]

        # Machine Collector Ingest (Bearer ingest_token, supports multi-machine merge)
        if kind == 'api/ingest':
            auth = self.headers.get('Authorization', '')
            if not auth.startswith('Bearer '):
                self._send_bytes(401, '缺少上报令牌'.encode('utf-8'))
                return
            user = server.db.user_by_ingest_token(auth[7:].strip())
            if not user:
                self._send_bytes(401, '无效或已禁用的上报令牌'.encode('utf-8'))
                return
            try:
                body = self._read_json_body(max_bytes=2 * 1024 * 1024)
                day = str((body.get('activity') or {}).get('day') or body.get('day') or local_day(now_ms()))
                machine = str(body.get('machine') or self.headers.get('X-Studio-Machine') or 'default')
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
                    raise AuthError('日期格式无效')
                server.db.save_snapshot(user['id'], day, body, machine=machine)
                server.db.log_audit(user['username'], 'ingest', machine, self._client_ip(), f'上报 {day}')
                self._send_json(200, {'ok': True, 'day': day, 'machine': machine, 'user': user['username']})
            except (AuthError, ValueError) as exc:
                self._send_bytes(400, str(exc).encode('utf-8'))
            return

        if not self._origin_ok():
            self.send_error(404)
            return

        # Auth: Login (with brute-force rate limiting)
        if kind == 'api/auth/login' and self.headers.get('X-Studio-Connect') == 'auth':
            try:
                body = self._read_json_body(4096)
                token, user = server.db.login(body.get('username'), body.get('password'), ip=self._client_ip())
                cookie = f'ws_session={token}; HttpOnly; SameSite=Lax; Path={server.prefix}; Max-Age=604800'
                self._send_json(200, {'user': user}, [('Set-Cookie', cookie)])
            except RateLimitError as exc:
                self._send_bytes(429, str(exc).encode('utf-8'), extra_headers=[('Retry-After', str(exc.retry_after))])
            except (AuthError, ValueError) as exc:
                self._send_bytes(401, str(exc).encode('utf-8'))
            return

        # Auth: Logout
        if kind == 'api/auth/logout' and self.headers.get('X-Studio-Connect') == 'auth':
            u = self._current_user()
            server.db.logout(self._cookie_token())
            if u:
                server.db.log_audit(u['username'], 'logout', u['username'], self._client_ip(), '主动退出')
            cookie = f'ws_session=; HttpOnly; SameSite=Lax; Path={server.prefix}; Max-Age=0'
            self._send_json(200, {'ok': True}, [('Set-Cookie', cookie)])
            return

        user = self._current_user()
        if not user:
            self._send_bytes(401, '请先登录'.encode('utf-8'))
            return
        server.last = time.monotonic()

        # Auth: Change Own Password
        if kind == 'api/auth/password' and self.headers.get('X-Studio-Connect') == 'auth':
            try:
                body = self._read_json_body(4096)
                server.db.change_password(user['id'], body.get('oldPassword'), body.get('newPassword'))
                server.db.log_audit(user['username'], 'password_change', user['username'], self._client_ip(), '修改个人密码')
                self._send_json(200, {'ok': True})
            except (AuthError, ValueError) as exc:
                self._send_bytes(400, str(exc).encode('utf-8'))
            return

        # Admin-only User Management
        if kind in ('api/users', 'api/users/update', 'api/users/delete') and self.headers.get('X-Studio-Connect') == 'admin':
            if user['role'] != 'admin':
                self._send_bytes(403, '仅管理员可操作用户管理'.encode('utf-8'))
                return
            try:
                body = self._read_json_body(8192)
                ip = self._client_ip()
                if kind == 'api/users':
                    created = server.db.create_user(
                        body.get('username'), body.get('displayName'), body.get('email'),
                        body.get('password'), body.get('role', 'member'), bool(body.get('useLocalHost', False)),
                    )
                    server.db.log_audit(user['username'], 'user_create', created['username'], ip, f'角色 {created["role"]}')
                    self._send_json(200, {'user': created})
                elif kind == 'api/users/update':
                    updated = server.db.update_user(
                        user['id'], int(body['id']),
                        display_name=body.get('displayName'),
                        email=body.get('email'),
                        role=body.get('role'),
                        enabled=body.get('enabled'),
                        use_local_host=body.get('useLocalHost'),
                        password=body.get('password') or None,
                        rotate_token=bool(body.get('rotateToken', False)),
                    )
                    server.db.log_audit(user['username'], 'user_update', updated['username'], ip, '更新权限/状态或密码')
                    self._send_json(200, {'user': updated})
                elif kind == 'api/users/delete':
                    server.db.delete_user(user['id'], int(body['id']))
                    server.db.log_audit(user['username'], 'user_delete', str(body['id']), ip, '删除用户')
                    self._send_json(200, {'ok': True})
            except (AuthError, ValueError, KeyError) as exc:
                self._send_bytes(400, str(exc).encode('utf-8'))
            return

        # Per-user Data Source Configuration Center (GitHub / ZenTao / Jenkins)
        if kind == 'api/integrations/save' and self.headers.get('X-Studio-Connect') == 'integrations':
            try:
                body = self._read_json_body(8192)
                src = str(body.get('source') or '').strip()
                cfg = body.get('config') or {}
                if src not in ('github', 'zentao', 'jenkins') or not isinstance(cfg, dict):
                    raise AuthError('无效的数据源配置参数')
                existing = server.db.get_user_integrations(user['id'], mask_secrets=False).get(src) or {}
                merged = dict(cfg)
                for sk in ('token', 'password', 'apiToken'):
                    if not str(merged.get(sk) or '').strip() and existing.get(sk):
                        merged[sk] = existing[sk]
                card = integrations.fetch_integration(src, merged)
                server.db.set_user_integration(user['id'], src, merged)
                server.board.user_int_cache[(user['id'], src)] = (time.monotonic(), card)
                server.db.log_audit(user['username'], 'integration_save', src, self._client_ip(), '保存并验证数据源配置')
                self._send_json(200, {'ok': True, 'source': src, 'card': card, 'configs': server.db.get_user_integrations(user['id'], mask_secrets=True)})
            except (AuthError, integrations.IntegrationError, ValueError) as exc:
                self._send_bytes(400, str(exc).encode('utf-8'))
            return

        if kind == 'api/integrations/delete' and self.headers.get('X-Studio-Connect') == 'integrations':
            try:
                body = self._read_json_body(2048)
                src = str(body.get('source') or '').strip()
                server.db.delete_user_integration(user['id'], src)
                server.board.user_int_cache.pop((user['id'], src), None)
                server.db.log_audit(user['username'], 'integration_del', src, self._client_ip(), '清除自定义数据源配置')
                card = server.board.refresh_source(src, user=user)
                self._send_json(200, {'ok': True, 'source': src, 'card': card, 'configs': server.db.get_user_integrations(user['id'], mask_secrets=True)})
            except (AuthError, ValueError) as exc:
                self._send_bytes(400, str(exc).encode('utf-8'))
            return

        # One-click Local Codex Terminal Resume (local-host users only, strict UUID check)
        if kind == 'api/open-codex' and self.headers.get('X-Studio-Connect') == 'codex':
            if not user.get('useLocalHost'):
                self._send_bytes(403, '仅本机宿主机绑定账号支持一键唤起终端恢复会话'.encode('utf-8'))
                return
            try:
                body = self._read_json_body(2048)
                res = codex_actions.open_in_terminal(body.get('id'))
                server.db.log_audit(user['username'], 'codex_open', str(body.get('id') or '')[:36], self._client_ip(), f"唤起 {res.get('terminal')}")
                self._send_json(200, res)
            except (AuthError, codex_actions.CodexActionError, ValueError, subprocess.TimeoutExpired) as exc:
                self._send_bytes(400, str(exc).encode('utf-8'))
            return

        # Local Markdown Report Archive (local host users only, strictly inside Path.home())
        if kind == 'api/save-report' and self.headers.get('X-Studio-Connect') == 'report':
            if not user.get('useLocalHost'):
                self._send_bytes(403, '仅本机宿主机绑定账号支持一键归档到本地目录'.encode('utf-8'))
                return
            try:
                body = self._read_json_body(max_bytes=256 * 1024)
                raw_dir = str(body.get('dir') or '').strip()
                filename = str(body.get('filename') or '').strip()
                content = str(body.get('content') or '')
                if not raw_dir:
                    raise AuthError('请填写本机归档目录')
                if not re.fullmatch(r'[A-Za-z0-9._-]+\.md', filename):
                    raise AuthError('文件名必须为字母/数字/._- 组成的 .md 文件')
                home = Path.home().resolve()
                dest_dir = Path(os.path.expanduser(raw_dir)).resolve()
                if dest_dir != home and home not in dest_dir.parents:
                    raise AuthError('安全限制：仅允许归档到当前用户主目录 (~) 内')
                dest_dir.mkdir(parents=True, exist_ok=True)
                target = (dest_dir / filename).resolve()
                if target.parent != dest_dir or home not in target.parents:
                    raise AuthError('目标路径非法')
                target.write_text(content, encoding='utf-8')
                self._send_json(200, {'ok': True, 'path': str(target)})
            except (AuthError, ValueError, OSError) as exc:
                self._send_bytes(400, str(exc).encode('utf-8'))
            return

        # Per-user IMAP Connect
        if kind == 'connect-imap' and self.headers.get('X-Studio-Connect') == 'imap':
            try:
                body = self._read_json_body(4096)
                addr, password, host, port = imap_mail._validate_inputs(
                    body.get('email'), body.get('password'), body.get('host'), body.get('port')
                )
                card = imap_mail._fetch_with(host, port, addr, password)
                server.db.set_user_imap(user['id'], addr, password, host, port)
                if user.get('useLocalHost') and sys.platform == 'darwin':
                    try:
                        imap_mail.connect(addr, password, host, port)
                    except Exception:
                        pass
                card['imap']['source'] = 'sqlite'
                card['checked'] = now_ms()
                server.board.user_mail_cache[user['id']] = (time.monotonic(), card)
                self._send_json(200, card)
            except imap_mail.ImapProblem as exc:
                self._send_bytes(400, str(exc).encode('utf-8'))
            except Exception:
                self._send_bytes(500, 'IMAP 连接异常，请核对服务器与账号密码后重试。'.encode('utf-8'))
            return

        # Per-user IMAP Disconnect
        if kind == 'disconnect-imap' and self.headers.get('X-Studio-Connect') == 'imap-disconnect':
            server.db.clear_user_imap(user['id'])
            server.board.user_mail_cache.pop(user['id'], None)
            if user.get('useLocalHost'):
                imap_mail.disconnect()
                with server.board.lock:
                    server.board.cache.pop('mail', None)
            card = server.board.check_mail(user=user)
            self._send_json(200, card)
            return

        # WeCom QR Connect (local host users only)
        if kind == 'connect-mail' and self.headers.get('X-Studio-Connect') == 'mail' and self.headers.get('Content-Length', '0') == '0':
            if not user.get('useLocalHost'):
                self._send_bytes(403, '仅本机宿主机绑定账号可使用企业微信本机扫码，请改用 IMAP 登录。'.encode('utf-8'))
                return
            try:
                png=connect_mail()
                code=200 if png else 204
                payload=base64.b64encode(png) if png else b''
            except MailProblem as exc:
                code,payload=503,str(exc).encode('utf-8')
            except Exception:
                code,payload=500,'企业微信连接异常，请刷新看板后重试。'.encode('utf-8')
            self._send_bytes(code, payload)
            if code in (200,204):
                with server.board.lock:
                    server.board.cache.pop('mail',None)
            return

        self.send_error(404)

    def do_GET(self):
        server=self.server
        url=urlsplit(self.path)
        if not self._host_ok() or not url.path.startswith(server.prefix):
            self.send_error(404)
            return
        kind=url.path[len(server.prefix):]
        user = self._current_user()

        if not kind and not url.query:
            if not user:
                self._send_bytes(200, LOGIN_HTML.encode('utf-8'), 'text/html')
                return
            self._send_bytes(200, server.page, 'text/html')
            return

        if kind == 'three.min.js' and not url.query and getattr(server, 'three_js', None):
            self._send_bytes(200, server.three_js, 'application/javascript')
            return

        if not user:
            self._send_bytes(401, '未登录'.encode('utf-8'))
            return

        server.last = time.monotonic()
        if kind == 'api/auth/me' and self.headers.get('X-Studio-Read') == '1':
            self._send_json(200, {'user': user, 'authEnabled': bool(getattr(server, 'auth_required', False))})
            return
        if kind == 'api/users' and self.headers.get('X-Studio-Read') == '1':
            if user['role'] != 'admin':
                self._send_bytes(403, '需要管理员权限'.encode('utf-8'))
                return
            self._send_json(200, {'users': server.db.list_users()})
            return
        if kind == 'api/audit' and self.headers.get('X-Studio-Read') == '1':
            if user['role'] != 'admin':
                self._send_bytes(403, '需要管理员权限'.encode('utf-8'))
                return
            self._send_json(200, {'logs': server.db.list_audit(60)})
            return
        if kind == 'api/integrations' and self.headers.get('X-Studio-Read') == '1':
            self._send_json(200, {'configs': server.db.get_user_integrations(user['id'], mask_secrets=True)})
            return
        if kind == 'api/codex-peek' and self.headers.get('X-Studio-Read') == '1':
            if not user.get('useLocalHost'):
                self._send_bytes(403, '仅本机宿主机绑定账号支持只读快览本地会话日志'.encode('utf-8'))
                return
            m = re.fullmatch(r'id=([0-9a-fA-F-]+)', url.query)
            if not m:
                self.send_error(400)
                return
            try:
                data = codex_actions.peek_session(m[1])
                self._send_json(200, data)
            except codex_actions.CodexActionError as exc:
                self._send_bytes(400, str(exc).encode('utf-8'))
            return
        if kind == 'report' and self.headers.get('X-Studio-Read') == '1':
            match=re.fullmatch(r'day=(\d{4}-\d{2}-\d{2})&force=([01])',url.query)
            if not match or match[1]>local_day(now_ms()):
                self.send_error(400)
                return
            report=server.board.report(match[1],match[2]=='1',user=user)
            self._send_json(200, report)
            return
        if kind == 'check-mail' and not url.query and self.headers.get('X-Studio-Read') == '1':
            card=server.board.check_mail(user=user)
            self._send_json(200, card)
            return
        if kind == 'refresh-source' and self.headers.get('X-Studio-Read') == '1':
            m=re.fullmatch(r'name=([a-z]+)(?:&day=(\d{4}-\d{2}-\d{2}))?',url.query)
            if not m or m[1] not in ('codex','feishu','mail','orca','paseo','claude','antigravity','zentao','jenkins','github'):
                self.send_error(400)
                return
            card=server.board.refresh_source(m[1],user=user,day=m[2])
            if card is None:
                self.send_error(404)
                return
            self._send_json(200, card)
            return
        if kind == 'trend' and not url.query and self.headers.get('X-Studio-Read') == '1':
            data=server.board.trend(7, user=user)
            self._send_json(200, data)
            return
        if kind == 'alive' and self.headers.get('X-Studio-Read') == '1':
            self._send_json(200, {})
            return

        self.send_error(404)


def local_server(template,board,three_js=None,host='127.0.0.1',port=0,prefix=None,daemon=False,auth_required=None):
    server=ThreadingHTTPServer((host,port),Request)
    server.authority=f'{host}:{server.server_port}'
    if prefix is None:
        server.prefix='/' if daemon else '/'+secrets.token_urlsafe(24)+'/'
    else:
        p='/'+prefix.strip('/')+'/' if prefix.strip('/') else '/'
        server.prefix=p
    server.daemon=daemon
    server.auth_required=daemon if auth_required is None else bool(auth_required)
    server.db=board.db
    server.page=render(template,{'live':True})
    server.three_js=three_js
    server.board=board
    server.timeout=2
    server.last=time.monotonic()
    return server


def main():
    os.umask(0o077)
    os.environ['PATH']='/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    os.chdir(str(Path.home()))
    with zipfile.ZipFile(sys.argv[0]) as bundle:
        template=bundle.read('workspace.html').decode('utf8')
        three_js=bundle.read('three.min.js') if 'three.min.js' in bundle.namelist() else None
    db=StudioDB()
    board=Board(db=db)
    parser=argparse.ArgumentParser(prog='WorkStudio',add_help=True)
    parser.add_argument('--serve',action='store_true',help='Print local URL and serve until idle')
    parser.add_argument('--daemon',action='store_true',help='Run persistently in multi-user server mode')
    parser.add_argument('--host',default='127.0.0.1',help='Bind host (default 127.0.0.1)')
    parser.add_argument('--port',type=int,default=0,help='Bind port (default 0 random)')
    parser.add_argument('--prefix',default=None,help='Optional URL path prefix')
    parser.add_argument('--export',default=None,help='Export static HTML snapshot to path')
    args,unknown=parser.parse_known_args(sys.argv[1:])
    if unknown and unknown!=['--view']:
        raise SystemExit('Use the app, --serve, --daemon [--host 0.0.0.0 --port 8080], or --export <path>.')
    if args.export:
        report=board.report(user=db.get_default_admin())
        dest=Path(args.export)
        with dest.open('xb') as f:
            f.write(render(template,dict(live=False,report=report)))
        summary={k:[v['state'],v['headline'],len(v['items'])] for k,v in report['services'].items()}
        activity=report.get('activity') or {}
        print(json.dumps(dict(sources=summary,day=activity.get('day'),logs=activity.get('summary')),ensure_ascii=False))
        return
    daemon=args.daemon
    serve=args.serve or daemon
    with local_server(template,board,three_js,host=args.host,port=args.port,prefix=args.prefix,daemon=daemon) as server:
        disp_host='127.0.0.1' if args.host in ('0.0.0.0','::') else args.host
        url=f'http://{disp_host}:{server.server_port}{server.prefix}'
        if serve:
            print(url,flush=True)
        elif sys.platform=='darwin' and subprocess.run(['/usr/bin/open',url],
                          stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode:
            return
        if daemon:
            server.serve_forever()
        else:
            while time.monotonic()-server.last<150:
                server.handle_request()
