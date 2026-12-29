"""Cross-platform read-only IMAP mailbox adapter.

Credential resolution priority:
1. Environment variables / Docker Secret:
   STUDIO_IMAP_USER, STUDIO_IMAP_PASS (or STUDIO_IMAP_PASS_FILE),
   STUDIO_IMAP_HOST (default imap.exmail.qq.com), STUDIO_IMAP_PORT (default 993)
2. macOS Keychain (darwin) + non-secret config JSON
3. Restricted 0600 secret JSON file (Linux / headless server fallback)

Read-only: uses SELECT INBOX (readonly=True) and BODY.PEEK[HEADER...] only.
Never downloads bodies/attachments or alters \\Seen flags.
"""
import email
from email.header import decode_header
from email.utils import parsedate_to_datetime
import imaplib
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys

from display_text import label


_DEFAULT_HOST = "imap.exmail.qq.com"
_DEFAULT_PORT = 993
_KEYCHAIN_SERVICE = "WorkStudio-IMAP"
_SIZE = 30
_TIMEOUT = 12


class ImapProblem(Exception):
    """Safe, user-facing error message without leaking raw credentials."""


def _data_dir():
    if sys.platform == "darwin":
        d = Path.home() / "Library/Application Support/Work Studio"
    else:
        d = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "work-studio"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cfg_path():
    return _data_dir() / "imap_config.json"


def _secret_path():
    return _data_dir() / "imap_secret.json"


def _read_json(path):
    try:
        if path.is_file() and not path.is_symlink():
            data = json.loads(path.read_text("utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def _write_json(path, obj, mode=0o600):
    tmp = path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(str(tmp), mode)
    tmp.replace(path)


def _keychain_get(account):
    if sys.platform != "darwin" or not account:
        return None
    try:
        res = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", _KEYCHAIN_SERVICE, "-a", account, "-w"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=False, timeout=4,
        )
        if res.returncode == 0:
            pw = res.stdout.decode("utf-8", errors="ignore").rstrip("\r\n")
            return pw or None
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _keychain_set(account, password):
    if sys.platform != "darwin":
        return False
    try:
        res = subprocess.run(
            ["/usr/bin/security", "add-generic-password", "-U", "-s", _KEYCHAIN_SERVICE, "-a", account, "-w", password],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=False, timeout=4,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _keychain_delete(account):
    if sys.platform != "darwin" or not account:
        return
    try:
        subprocess.run(
            ["/usr/bin/security", "delete-generic-password", "-s", _KEYCHAIN_SERVICE, "-a", account],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=False, timeout=4,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def load_config():
    """Return dict(host, port, email, password, source) or None if not configured."""
    env_user = (os.environ.get("STUDIO_IMAP_USER") or "").strip()
    env_pass = os.environ.get("STUDIO_IMAP_PASS") or ""
    pass_file = (os.environ.get("STUDIO_IMAP_PASS_FILE") or "").strip()
    if not env_pass and pass_file:
        try:
            env_pass = Path(pass_file).read_text("utf-8").strip()
        except OSError:
            env_pass = ""
    if env_user and env_pass:
        host = (os.environ.get("STUDIO_IMAP_HOST") or _DEFAULT_HOST).strip() or _DEFAULT_HOST
        try:
            port = int(os.environ.get("STUDIO_IMAP_PORT") or _DEFAULT_PORT)
        except ValueError:
            port = _DEFAULT_PORT
        return dict(host=host, port=port, email=env_user, password=env_pass, source="env")

    cfg = _read_json(_cfg_path())
    addr = str(cfg.get("email") or "").strip()
    if not addr:
        return None
    host = str(cfg.get("host") or _DEFAULT_HOST).strip() or _DEFAULT_HOST
    try:
        port = int(cfg.get("port") or _DEFAULT_PORT)
    except (TypeError, ValueError):
        port = _DEFAULT_PORT

    pw = _keychain_get(addr)
    source = "keychain"
    if not pw:
        sec = _read_json(_secret_path())
        if sec.get("email") == addr and isinstance(sec.get("password"), str) and sec["password"]:
            pw = sec["password"]
            source = "file"
    if not pw:
        return None
    return dict(host=host, port=port, email=addr, password=pw, source=source)


def public_info():
    """Non-secret IMAP metadata safe to expose to the frontend."""
    cfg = load_config()
    if cfg:
        return dict(configured=True, email=cfg["email"], host=cfg["host"], port=cfg["port"], source=cfg["source"])
    # Suggest default email from sources.json if available
    default_email = ""
    try:
        src = _read_json(_data_dir() / "sources.json")
        default_email = str((src.get("mail") or {}).get("email") or "")
    except Exception:
        pass
    saved = _read_json(_cfg_path())
    return dict(
        configured=False,
        email=str(saved.get("email") or default_email),
        host=str(saved.get("host") or _DEFAULT_HOST),
        port=int(saved.get("port") or _DEFAULT_PORT),
        source="",
    )


def _validate_inputs(addr, password, host, port):
    addr = (addr or "").strip()
    host = (host or _DEFAULT_HOST).strip()
    password = password or ""
    if not addr or "@" not in addr or len(addr) > 180 or any(c.isspace() for c in addr):
        raise ImapProblem("请输入有效的邮箱地址")
    if not password or len(password) > 256:
        raise ImapProblem("请输入邮箱密码或客户端专用密码")
    if not host or len(host) > 180 or not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ImapProblem("IMAP 服务器地址格式无效")
    try:
        port = int(port or _DEFAULT_PORT)
    except (TypeError, ValueError):
        raise ImapProblem("IMAP 端口无效") from None
    if not (1 <= port <= 65535):
        raise ImapProblem("IMAP 端口需在 1–65535 之间")
    return addr, password, host, port


def _decode_mime(raw):
    if not raw:
        return ""
    parts = []
    for chunk, enc in decode_header(raw):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(enc or "utf-8", errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _fetch_with(host, port, addr, password):
    ctx = ssl.create_default_context()
    conn = None
    try:
        conn = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=_TIMEOUT)
        typ, _ = conn.login(addr, password)
        if typ != "OK":
            raise ImapProblem("邮箱登录失败，请核对账号与密码（企业邮可能需要客户端专用密码）")
        typ, _ = conn.select("INBOX", readonly=True)
        if typ != "OK":
            raise ImapProblem("无法打开收件箱（INBOX）")

        typ, unseen_data = conn.search(None, "UNSEEN")
        unseen_ids = unseen_data[0].split() if typ == "OK" and unseen_data and unseen_data[0] else []
        unread_total = len(unseen_ids)

        typ, all_data = conn.search(None, "ALL")
        all_ids = all_data[0].split() if typ == "OK" and all_data and all_data[0] else []
        recent_ids = all_ids[-_SIZE:]
        recent_ids.reverse()

        items = []
        if recent_ids:
            id_set = b",".join(recent_ids)
            typ, fetched = conn.fetch(id_set, "(FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT DATE FROM)])")
            if typ != "OK" or not fetched:
                raise ImapProblem("读取收件箱邮件头失败")
            for entry in fetched:
                if not isinstance(entry, tuple) or len(entry) < 2:
                    continue
                meta_bytes = entry[0] if isinstance(entry[0], bytes) else b""
                hdr_bytes = entry[1] if isinstance(entry[1], bytes) else b""
                seen = b"\\Seen" in meta_bytes
                msg = email.message_from_bytes(hdr_bytes)
                subj = label(_decode_mime(msg.get("Subject", "")), 58) or "（无主题）"
                sender = label(_decode_mime(msg.get("From", "")), 36)
                at = None
                raw_date = msg.get("Date")
                if raw_date:
                    try:
                        parsed = parsedate_to_datetime(raw_date)
                        if parsed is not None:
                            at = int(parsed.timestamp() * 1000)
                    except (TypeError, ValueError, OverflowError):
                        at = None
                items.append(dict(
                    title=subj,
                    state="已读" if seen else "未读",
                    tone="muted" if seen else "live",
                    group="read" if seen else "unread",
                    at=at,
                    meta=sender,
                ))
        items.sort(key=lambda x: x["at"] or 0, reverse=True)
        total_all = len(all_ids)
        detail = f"IMAP 已连接 · {addr} · 已列 {len(items)} 封"
        if total_all > len(items):
            detail += f"（共 {total_all} 封）"
        return dict(
            state="ok",
            headline=f"{unread_total} 封未读",
            detail=detail,
            attention=0,
            items=items,
            imap=dict(configured=True, email=addr, host=host, port=port),
        )
    except ImapProblem:
        raise
    except imaplib.IMAP4.error as exc:
        msg = str(exc)
        if any(k in msg.lower() for k in ("auth", "login", "pass", "invalid", "fail")):
            raise ImapProblem("账号或密码认证失败（腾讯/阿里企业邮开启安全登录时需使用客户端专用密码）") from None
        raise ImapProblem("IMAP 服务拒绝连接，请检查邮箱是否已开启 IMAP 服务") from None
    except (socket.timeout, TimeoutError):
        raise ImapProblem(f"连接 {host}:{port} 超时，请检查网络或服务器地址") from None
    except (ssl.SSLError, OSError):
        raise ImapProblem(f"无法建立 SSL 连接到 {host}:{port}，请核对服务器与端口") from None
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass


def connect(addr, password, host=_DEFAULT_HOST, port=_DEFAULT_PORT):
    """Verify IMAP login live, then persist credential securely (Keychain on macOS, 0600 file on Linux)."""
    addr, password, host, port = _validate_inputs(addr, password, host, port)
    card = _fetch_with(host, port, addr, password)
    _write_json(_cfg_path(), dict(email=addr, host=host, port=port), mode=0o600)
    stored = "keychain"
    if _keychain_set(addr, password):
        _secret_path().unlink(missing_ok=True)
    else:
        _write_json(_secret_path(), dict(email=addr, password=password), mode=0o600)
        stored = "file"
    card["imap"]["source"] = stored
    return card


def disconnect():
    """Remove saved IMAP credentials (does not alter environment variables)."""
    cfg = _read_json(_cfg_path())
    addr = str(cfg.get("email") or "").strip()
    if addr:
        _keychain_delete(addr)
    _secret_path().unlink(missing_ok=True)
    _cfg_path().unlink(missing_ok=True)


def fetch_card():
    """Fetch IMAP mailbox card if configured, otherwise return None."""
    cfg = load_config()
    if not cfg:
        return None
    try:
        card = _fetch_with(cfg["host"], cfg["port"], cfg["email"], cfg["password"])
        card["imap"]["source"] = cfg["source"]
        return card
    except ImapProblem as exc:
        return dict(
            state="error",
            headline="IMAP 连接失败",
            detail=str(exc),
            attention=0,
            items=[],
            imap=dict(configured=True, email=cfg["email"], host=cfg["host"], port=cfg["port"], source=cfg["source"]),
        )
