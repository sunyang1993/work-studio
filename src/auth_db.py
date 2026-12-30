"""SQLite multi-user authentication, user management, and per-user data isolation.

Zero external dependencies (Python stdlib sqlite3 + hashlib PBKDF2-HMAC-SHA256).
"""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import threading
import time


_SESSION_TTL = 7 * 24 * 3600
_PBKDF2_ITERS = 200_000
_MAX_FAILS = 5
_FAIL_WINDOW = 300
_LOCK_SECONDS = 300


class AuthError(Exception):
    """Safe, user-facing authentication or validation error."""


class RateLimitError(AuthError):
    """Raised when login attempts exceed the brute-force threshold."""
    def __init__(self, retry_after):
        self.retry_after = max(1, int(retry_after))
        super().__init__(f"登录失败次数过多，请 {self.retry_after} 秒后再试")


class LoginRateLimiter:
    def __init__(self, max_fails=_MAX_FAILS, window=_FAIL_WINDOW, lock_sec=_LOCK_SECONDS):
        self.max_fails = max_fails
        self.window = window
        self.lock_sec = lock_sec
        self.lock = threading.Lock()
        self.fails = {}
        self.locked_until = {}

    def check(self, key):
        now = time.monotonic()
        with self.lock:
            until = self.locked_until.get(key, 0)
            if until > now:
                raise RateLimitError(until - now)
            if until:
                self.locked_until.pop(key, None)

    def record_failure(self, key):
        now = time.monotonic()
        with self.lock:
            hist = [t for t in self.fails.get(key, []) if now - t <= self.window]
            hist.append(now)
            self.fails[key] = hist
            if len(hist) >= self.max_fails:
                self.locked_until[key] = now + self.lock_sec
                self.fails.pop(key, None)
                return True
            return False

    def reset(self, key):
        with self.lock:
            self.fails.pop(key, None)
            self.locked_until.pop(key, None)


def _default_db_path():
    env_p = (os.environ.get("STUDIO_DB_PATH") or "").strip()
    if env_p:
        p = Path(env_p)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    if sys.platform == "darwin":
        d = Path.home() / "Library/Application Support/Work Studio"
    else:
        d = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "work-studio"
    d.mkdir(parents=True, exist_ok=True)
    return d / "studio.db"


def hash_password(password):
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), _PBKDF2_ITERS)
    return f"pbkdf2_sha256${_PBKDF2_ITERS}${salt}${dk.hex()}"


def verify_password(password, stored):
    if not isinstance(stored, str) or not stored.startswith("pbkdf2_sha256$"):
        return False
    try:
        _, iters_s, salt, digest_hex = stored.split("$", 3)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), int(iters_s))
        return hmac.compare_digest(dk.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def _now_ms():
    return int(time.time() * 1000)


class StudioDB:
    def __init__(self, path=None):
        self.path = Path(path) if path else _default_db_path()
        self.lock = threading.RLock()
        self.limiter = LoginRateLimiter()
        self._init_schema()
        self._ensure_bootstrap_admin()

    def _connect(self):
        conn = sqlite3.connect(str(self.path), timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self):
        with self.lock:
            conn = self._connect()
            try:
                conn.executescript("""
                    PRAGMA journal_mode = WAL;
                    CREATE TABLE IF NOT EXISTS users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT UNIQUE NOT NULL,
                        display_name TEXT NOT NULL,
                        email TEXT DEFAULT '',
                        role TEXT NOT NULL CHECK(role IN ('admin','member')),
                        enabled INTEGER NOT NULL DEFAULT 1,
                        pw_hash TEXT NOT NULL,
                        ingest_token TEXT UNIQUE NOT NULL,
                        created_at INTEGER NOT NULL,
                        last_login_at INTEGER DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS sessions (
                        token TEXT PRIMARY KEY,
                        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        expires_at INTEGER NOT NULL,
                        created_at INTEGER NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS user_configs (
                        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                        imap_host TEXT DEFAULT 'imap.exmail.qq.com',
                        imap_port INTEGER DEFAULT 993,
                        imap_email TEXT DEFAULT '',
                        imap_pass TEXT DEFAULT '',
                        use_local_host INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS user_snapshots (
                        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        day TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        updated_at INTEGER NOT NULL,
                        PRIMARY KEY (user_id, day)
                    );
                    CREATE TABLE IF NOT EXISTS machine_snapshots (
                        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        day TEXT NOT NULL,
                        machine TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        updated_at INTEGER NOT NULL,
                        PRIMARY KEY (user_id, day, machine)
                    );
                    CREATE TABLE IF NOT EXISTS audit_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        at INTEGER NOT NULL,
                        actor TEXT NOT NULL,
                        action TEXT NOT NULL,
                        target TEXT DEFAULT '',
                        ip TEXT DEFAULT '',
                        detail TEXT DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS user_integrations (
                        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        source TEXT NOT NULL,
                        config TEXT NOT NULL DEFAULT '{}',
                        updated_at INTEGER NOT NULL,
                        PRIMARY KEY (user_id, source)
                    );
                """)
                conn.commit()
            finally:
                conn.close()
            try:
                os.chmod(str(self.path), 0o600)
            except OSError:
                pass

    def _ensure_bootstrap_admin(self):
        with self.lock:
            conn = self._connect()
            try:
                count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                if count > 0:
                    return
                username = (os.environ.get("STUDIO_ADMIN_USER") or "admin").strip() or "admin"
                password = os.environ.get("STUDIO_ADMIN_PASS") or "Admin@2026"
                display = (os.environ.get("STUDIO_ADMIN_NAME") or "Admin").strip()
                email = (os.environ.get("STUDIO_ADMIN_EMAIL") or "admin@example.com").strip()
                now = _now_ms()
                cur = conn.execute(
                    "INSERT INTO users(username,display_name,email,role,enabled,pw_hash,ingest_token,created_at) VALUES(?,?,?,?,1,?,?,?)",
                    (username, display, email, "admin", hash_password(password), "wst_" + secrets.token_urlsafe(24), now),
                )
                uid = cur.lastrowid
                conn.execute(
                    "INSERT INTO user_configs(user_id,imap_email,use_local_host) VALUES(?,?,1)",
                    (uid, email),
                )
                conn.commit()
            finally:
                conn.close()

    def _user_dict(self, row, include_token=False):
        if not row:
            return None
        d = dict(
            id=row["id"],
            username=row["username"],
            displayName=row["display_name"],
            email=row["email"] or "",
            role=row["role"],
            enabled=bool(row["enabled"]),
            useLocalHost=bool(row["use_local_host"]),
            imapConfigured=bool(row["imap_email"] and row["imap_pass"]),
            createdAt=row["created_at"],
            lastLoginAt=row["last_login_at"] or 0,
        )
        if include_token:
            d["ingestToken"] = row["ingest_token"]
        return d

    def get_default_admin(self):
        with self.lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """SELECT u.*, c.use_local_host, c.imap_email, c.imap_pass
                       FROM users u LEFT JOIN user_configs c ON c.user_id = u.id
                       WHERE u.role='admin' AND u.enabled=1 ORDER BY u.id ASC LIMIT 1"""
                ).fetchone()
                return self._user_dict(row, include_token=True)
            finally:
                conn.close()

    def log_audit(self, actor, action, target="", ip="", detail=""):
        with self.lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO audit_logs(at,actor,action,target,ip,detail) VALUES(?,?,?,?,?,?)",
                    (_now_ms(), str(actor)[:64], str(action)[:32], str(target)[:64], str(ip)[:64], str(detail)[:160]),
                )
                conn.execute("DELETE FROM audit_logs WHERE id NOT IN (SELECT id FROM audit_logs ORDER BY id DESC LIMIT 500)")
                conn.commit()
            finally:
                conn.close()

    def list_audit(self, limit=80):
        with self.lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT at,actor,action,target,ip,detail FROM audit_logs ORDER BY id DESC LIMIT ?",
                    (max(1, min(200, int(limit))),),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def login(self, username, password, ip=""):
        username = (username or "").strip()
        password = password or ""
        if not username or not password:
            raise AuthError("请输入用户名和密码")
        rl_key = (ip or "local", username.lower())
        try:
            self.limiter.check(rl_key)
        except RateLimitError:
            self.log_audit(username, "login_locked", username, ip, "触发防爆破临时锁定")
            raise
        with self.lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """SELECT u.*, c.use_local_host, c.imap_email, c.imap_pass
                       FROM users u LEFT JOIN user_configs c ON c.user_id = u.id
                       WHERE u.username = ?""",
                    (username,),
                ).fetchone()
                if not row or not verify_password(password, row["pw_hash"]):
                    locked = self.limiter.record_failure(rl_key)
                    conn.close()
                    self.log_audit(username, "login_locked" if locked else "login_fail", username, ip, "用户名或密码错误")
                    if locked:
                        raise RateLimitError(_LOCK_SECONDS)
                    raise AuthError("用户名或密码错误")
                if not row["enabled"]:
                    conn.close()
                    self.log_audit(username, "login_fail", username, ip, "账号已禁用")
                    raise AuthError("该账号已被管理员禁用")
                self.limiter.reset(rl_key)
                now = _now_ms()
                token = secrets.token_urlsafe(32)
                exp = now + _SESSION_TTL * 1000
                conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
                conn.execute("INSERT INTO sessions(token,user_id,expires_at,created_at) VALUES(?,?,?,?)", (token, row["id"], exp, now))
                conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now, row["id"]))
                conn.commit()
                user_obj = self._user_dict(row, include_token=True)
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        self.log_audit(username, "login_ok", username, ip, "登录成功")
        return token, user_obj

    def get_session_user(self, token):
        if not token or len(token) > 128:
            return None
        with self.lock:
            conn = self._connect()
            try:
                now = _now_ms()
                row = conn.execute(
                    """SELECT u.*, c.use_local_host, c.imap_email, c.imap_pass, s.expires_at
                       FROM sessions s
                       JOIN users u ON u.id = s.user_id
                       LEFT JOIN user_configs c ON c.user_id = u.id
                       WHERE s.token = ?""",
                    (token,),
                ).fetchone()
                if not row or row["expires_at"] < now or not row["enabled"]:
                    if row:
                        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                        conn.commit()
                    return None
                return self._user_dict(row, include_token=True)
            finally:
                conn.close()

    def logout(self, token):
        if not token:
            return
        with self.lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                conn.commit()
            finally:
                conn.close()

    def change_password(self, user_id, old_password, new_password):
        if not new_password or len(new_password) < 6:
            raise AuthError("新密码长度至少 6 位")
        with self.lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT pw_hash FROM users WHERE id = ?", (user_id,)).fetchone()
                if not row or not verify_password(old_password or "", row["pw_hash"]):
                    raise AuthError("原密码不正确")
                conn.execute("UPDATE users SET pw_hash = ? WHERE id = ?", (hash_password(new_password), user_id))
                conn.commit()
            finally:
                conn.close()

    # --- Admin User Management ---
    def list_users(self):
        with self.lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """SELECT u.*, c.use_local_host, c.imap_email, c.imap_pass
                       FROM users u LEFT JOIN user_configs c ON c.user_id = u.id
                       ORDER BY u.id ASC"""
                ).fetchall()
                return [self._user_dict(r, include_token=True) for r in rows]
            finally:
                conn.close()

    def create_user(self, username, display_name, email, password, role="member", use_local_host=False):
        username = (username or "").strip()
        display_name = (display_name or "").strip() or username
        email = (email or "").strip()
        role = role if role in ("admin", "member") else "member"
        if not re.fullmatch(r"[A-Za-z0-9._-]{2,32}", username):
            raise AuthError("用户名需为 2–32 位字母、数字、点、下划线或短横线")
        if not password or len(password) < 6:
            raise AuthError("初始密码长度至少 6 位")
        with self.lock:
            conn = self._connect()
            try:
                now = _now_ms()
                cur = conn.execute(
                    "INSERT INTO users(username,display_name,email,role,enabled,pw_hash,ingest_token,created_at) VALUES(?,?,?,?,1,?,?,?)",
                    (username, display_name, email, role, hash_password(password), "wst_" + secrets.token_urlsafe(24), now),
                )
                uid = cur.lastrowid
                conn.execute(
                    "INSERT INTO user_configs(user_id,imap_email,use_local_host) VALUES(?,?,?)",
                    (uid, email, int(bool(use_local_host))),
                )
                conn.commit()
                row = conn.execute(
                    """SELECT u.*, c.use_local_host, c.imap_email, c.imap_pass
                       FROM users u LEFT JOIN user_configs c ON c.user_id = u.id WHERE u.id = ?""",
                    (uid,),
                ).fetchone()
                return self._user_dict(row, include_token=True)
            except sqlite3.IntegrityError:
                raise AuthError(f"用户名「{username}」已存在") from None
            finally:
                conn.close()

    def update_user(self, actor_id, target_id, *, display_name=None, email=None, role=None, enabled=None, use_local_host=None, password=None, rotate_token=False):
        with self.lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM users WHERE id = ?", (target_id,)).fetchone()
                if not row:
                    raise AuthError("用户不存在")
                if (enabled is False or role == "member") and row["role"] == "admin":
                    other_admins = conn.execute(
                        "SELECT COUNT(*) FROM users WHERE role='admin' AND enabled=1 AND id != ?", (target_id,)
                    ).fetchone()[0]
                    if other_admins == 0:
                        raise AuthError("至少保留一名启用的管理员")
                if target_id == actor_id and enabled is False:
                    raise AuthError("不能禁用当前登录账号")
                if display_name is not None:
                    conn.execute("UPDATE users SET display_name=? WHERE id=?", (display_name.strip() or row["username"], target_id))
                if email is not None:
                    conn.execute("UPDATE users SET email=? WHERE id=?", (email.strip(), target_id))
                if role in ("admin", "member"):
                    conn.execute("UPDATE users SET role=? WHERE id=?", (role, target_id))
                if enabled is not None:
                    conn.execute("UPDATE users SET enabled=? WHERE id=?", (int(bool(enabled)), target_id))
                    if not enabled:
                        conn.execute("DELETE FROM sessions WHERE user_id=?", (target_id,))
                if password:
                    if len(password) < 6:
                        raise AuthError("重置密码长度至少 6 位")
                    conn.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(password), target_id))
                    conn.execute("DELETE FROM sessions WHERE user_id=?", (target_id,))
                if rotate_token:
                    conn.execute("UPDATE users SET ingest_token=? WHERE id=?", ("wst_" + secrets.token_urlsafe(24), target_id))
                if use_local_host is not None:
                    conn.execute("INSERT OR IGNORE INTO user_configs(user_id) VALUES(?)", (target_id,))
                    conn.execute("UPDATE user_configs SET use_local_host=? WHERE user_id=?", (int(bool(use_local_host)), target_id))
                conn.commit()
                updated = conn.execute(
                    """SELECT u.*, c.use_local_host, c.imap_email, c.imap_pass
                       FROM users u LEFT JOIN user_configs c ON c.user_id = u.id WHERE u.id = ?""",
                    (target_id,),
                ).fetchone()
                return self._user_dict(updated, include_token=True)
            finally:
                conn.close()

    def delete_user(self, actor_id, target_id):
        if actor_id == target_id:
            raise AuthError("不能删除当前登录账号")
        with self.lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT role FROM users WHERE id=?", (target_id,)).fetchone()
                if not row:
                    raise AuthError("用户不存在")
                if row["role"] == "admin":
                    other_admins = conn.execute(
                        "SELECT COUNT(*) FROM users WHERE role='admin' AND enabled=1 AND id != ?", (target_id,)
                    ).fetchone()[0]
                    if other_admins == 0:
                        raise AuthError("至少保留一名启用的管理员")
                conn.execute("DELETE FROM users WHERE id=?", (target_id,))
                conn.commit()
            finally:
                conn.close()

    # --- Per-User Isolated IMAP Config ---
    def get_user_imap(self, user_id):
        with self.lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT imap_host,imap_port,imap_email,imap_pass FROM user_configs WHERE user_id=?", (user_id,)).fetchone()
                if not row or not row["imap_email"] or not row["imap_pass"]:
                    return None
                return dict(host=row["imap_host"] or "imap.exmail.qq.com", port=int(row["imap_port"] or 993),
                            email=row["imap_email"], password=row["imap_pass"], source="sqlite")
            finally:
                conn.close()

    def set_user_imap(self, user_id, email, password, host, port):
        with self.lock:
            conn = self._connect()
            try:
                conn.execute("INSERT OR IGNORE INTO user_configs(user_id) VALUES(?)", (user_id,))
                conn.execute(
                    "UPDATE user_configs SET imap_email=?, imap_pass=?, imap_host=?, imap_port=? WHERE user_id=?",
                    (email, password, host, int(port), user_id),
                )
                conn.commit()
            finally:
                conn.close()

    def clear_user_imap(self, user_id):
        with self.lock:
            conn = self._connect()
            try:
                conn.execute("UPDATE user_configs SET imap_pass='' WHERE user_id=?", (user_id,))
                conn.commit()
            finally:
                conn.close()

    # --- Per-User Isolated Integration Configs (GitHub / ZenTao / Jenkins) ---
    _INT_SOURCES = ("github", "zentao", "jenkins")
    _SECRET_KEYS = ("token", "password", "apiToken")

    def get_user_integrations(self, user_id, mask_secrets=False):
        with self.lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT source, config, updated_at FROM user_integrations WHERE user_id=?",
                    (user_id,),
                ).fetchall()
            finally:
                conn.close()
        out = {}
        for r in rows:
            src = r["source"]
            if src not in self._INT_SOURCES:
                continue
            try:
                cfg = json.loads(r["config"]) if r["config"] else {}
            except ValueError:
                cfg = {}
            if not isinstance(cfg, dict):
                cfg = {}
            if mask_secrets:
                masked = dict(cfg)
                has_sec = False
                for k in self._SECRET_KEYS:
                    if masked.get(k):
                        has_sec = True
                        masked[k] = ""
                masked["hasSecret"] = has_sec
                masked["configured"] = True
                masked["updatedAt"] = r["updated_at"]
                out[src] = masked
            else:
                out[src] = cfg
        return out

    def set_user_integration(self, user_id, source, config):
        if source not in self._INT_SOURCES:
            raise AuthError(f"不支持的数据源：{source}")
        if not isinstance(config, dict):
            raise AuthError("配置格式无效")
        existing = self.get_user_integrations(user_id, mask_secrets=False).get(source) or {}
        merged = {}
        for k, v in config.items():
            if k in ("hasSecret", "configured", "updatedAt"):
                continue
            val = str(v).strip() if v is not None else ""
            if k in self._SECRET_KEYS and not val and existing.get(k):
                merged[k] = existing[k]
            else:
                merged[k] = val
        now = _now_ms()
        raw = json.dumps(merged, separators=(",", ":"), ensure_ascii=False)
        with self.lock:
            conn = self._connect()
            try:
                conn.execute(
                    """INSERT INTO user_integrations(user_id,source,config,updated_at) VALUES(?,?,?,?)
                       ON CONFLICT(user_id,source) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at""",
                    (user_id, source, raw, now),
                )
                conn.commit()
            finally:
                conn.close()
        return merged

    def delete_user_integration(self, user_id, source):
        if source not in self._INT_SOURCES:
            raise AuthError(f"不支持的数据源：{source}")
        with self.lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM user_integrations WHERE user_id=? AND source=?", (user_id, source))
                conn.commit()
            finally:
                conn.close()

    # --- Per-User Isolated Machine Snapshots (Ingest) ---
    def user_by_ingest_token(self, token):
        if not token or not token.startswith("wst_"):
            return None
        with self.lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """SELECT u.*, c.use_local_host, c.imap_email, c.imap_pass
                       FROM users u LEFT JOIN user_configs c ON c.user_id = u.id
                       WHERE u.ingest_token = ? AND u.enabled = 1""",
                    (token,),
                ).fetchone()
                return self._user_dict(row, include_token=False)
            finally:
                conn.close()

    def save_snapshot(self, user_id, day, payload, machine="default"):
        machine = re.sub(r"[^A-Za-z0-9._-]", "_", str(machine or "default").strip())[:48] or "default"
        now = _now_ms()
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        with self.lock:
            conn = self._connect()
            try:
                conn.execute(
                    """INSERT INTO machine_snapshots(user_id,day,machine,payload,updated_at) VALUES(?,?,?,?,?)
                       ON CONFLICT(user_id,day,machine) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at""",
                    (user_id, day, machine, raw, now),
                )
                conn.execute(
                    """INSERT INTO user_snapshots(user_id,day,payload,updated_at) VALUES(?,?,?,?)
                       ON CONFLICT(user_id,day) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at""",
                    (user_id, day, raw, now),
                )
                conn.commit()
            finally:
                conn.close()

    def get_snapshot(self, user_id, day):
        with self.lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT machine, payload, updated_at FROM machine_snapshots WHERE user_id=? AND day=? ORDER BY updated_at DESC",
                    (user_id, day),
                ).fetchall()
                if not rows:
                    row = conn.execute("SELECT payload FROM user_snapshots WHERE user_id=? AND day=?", (user_id, day)).fetchone()
                    return json.loads(row["payload"]) if row else None
            finally:
                conn.close()
        if len(rows) == 1:
            data = json.loads(rows[0]["payload"])
            data["machines"] = [dict(name=rows[0]["machine"], updatedAt=rows[0]["updated_at"])]
            return data
        # Merge multiple reporting machines for the same user on the same day
        merged_act = None
        merged_svcs = {}
        machines = []
        sid_offset = 0
        for r in rows:
            mname = r["machine"]
            data = json.loads(r["payload"])
            machines.append(dict(name=mname, updatedAt=r["updated_at"]))
            act = data.get("activity")
            if isinstance(act, dict) and isinstance(act.get("bins"), list):
                if merged_act is None:
                    merged_act = json.loads(json.dumps(act))
                    merged_act["titles"] = {str(k): f"[{mname}] {v}" for k, v in (act.get("titles") or {}).items()}
                    sid_offset = max([0] + [int(e[1]) for e in (act.get("events") or []) if isinstance(e, list) and len(e) > 1]) + 100
                else:
                    bins = merged_act["bins"]
                    obins = act["bins"]
                    while len(bins) < len(obins):
                        bins.append([[0] * 7, 0, [0] * 5, [0] * 5])
                    for i, ob in enumerate(obins):
                        mb = bins[i]
                        mb[1] = int(bool(mb[1] or ob[1]))
                        for a_i in range(min(7, len(ob[0]))):
                            mb[0][a_i] += ob[0][a_i]
                        for k_i in (2, 3):
                            for j in range(5):
                                mb[k_i][j] += ob[k_i][j]
                    for k, v in (act.get("titles") or {}).items():
                        merged_act["titles"][str(int(k) + sid_offset)] = f"[{mname}] {v}"
                    for ev in (act.get("events") or []):
                        if isinstance(ev, list) and len(ev) == 5:
                            merged_act["events"].append([ev[0], int(ev[1]) + sid_offset, ev[2], ev[3], ev[4]])
                    merged_act["unique"] = [
                        (merged_act.get("unique") or [0, 0])[0] + (act.get("unique") or [0, 0])[0],
                        (merged_act.get("unique") or [0, 0])[1] + (act.get("unique") or [0, 0])[1],
                    ]
                    merged_act["at"] = max(merged_act.get("at", 0), act.get("at", 0))
                    sid_offset += max([0] + [int(e[1]) for e in (act.get("events") or []) if isinstance(e, list) and len(e) > 1]) + 100
            for sk, sv in (data.get("services") or {}).items():
                if not isinstance(sv, dict):
                    continue
                if sk not in merged_svcs:
                    merged_svcs[sk] = json.loads(json.dumps(sv))
                elif isinstance(sv.get("items"), list):
                    merged_svcs[sk].setdefault("items", []).extend(sv["items"])
                    merged_svcs[sk]["attention"] = merged_svcs[sk].get("attention", 0) + sv.get("attention", 0)
        if merged_act and isinstance(merged_act.get("events"), list):
            merged_act["events"].sort(key=lambda e: e[0])
        return dict(activity=merged_act, services=merged_svcs, machines=machines)


LOGIN_HTML = """<!doctype html>
<html lang="zh-CN" data-theme="dark">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'self'">
<title>Work Studio · 身份认证</title>
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100dvh;display:grid;place-items:center;background:radial-gradient(circle at 25% 15%,#10253d 0%,#070c14 60%);color:#e4eef8;font:15px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
.card{width:min(92vw,400px);background:#0d1624eb;border:1px solid #1f3652;border-radius:18px;padding:30px 28px;box-shadow:0 24px 64px #00000075}
.brand{display:flex;align-items:center;gap:12px;margin-bottom:22px}
.logo{width:38px;height:38px;border-radius:11px;background:linear-gradient(135deg,#0ea5e9,#10d9a0);display:grid;place-items:center;color:#04111d;font-weight:800;font-size:17px}
h1{margin:0;font-size:19px;letter-spacing:.03em}
.sub{font-size:11px;letter-spacing:.18em;color:#7d9ab8;font-weight:700;margin-top:2px}
label{display:block;font-size:13px;color:#9bb3cc;margin:14px 0 6px}
input{width:100%;height:42px;padding:8px 12px;border-radius:10px;border:1px solid #243b57;background:#07101c;color:#eaf4ff;font:inherit}
input:focus{outline:2px solid #38bdf8;border-color:#38bdf8}
button{width:100%;height:44px;margin-top:20px;border:1px solid #38bdf8;border-radius:10px;background:#0ea5e9;color:#04111d;font:650 15px/1 inherit;cursor:pointer}
button:hover{background:#38bdf8}
button:disabled{opacity:.6;cursor:wait}
.err{margin-top:12px;font-size:13px;color:#fda4af;min-height:20px}
.foot{margin-top:18px;padding-top:14px;border-top:1px solid #182a40;font-size:12px;color:#6c87a3;display:flex;justify-content:space-between}
</style>
</head>
<body>
<form class="card" id="f">
  <div class="brand">
    <div class="logo">WS</div>
    <div><h1>我的工作室</h1><div class="sub">DIGITAL TWIN · AUTH</div></div>
  </div>
  <label for="u">用户名</label>
  <input id="u" name="username" autocomplete="username" placeholder="请输入用户名（初始：admin）" required autofocus>
  <label for="p">密码</label>
  <input id="p" name="password" type="password" autocomplete="current-password" placeholder="请输入密码" required>
  <button type="submit" id="btn">登录工作台</button>
  <div class="err" id="err" role="alert"></div>
  <div class="foot"><span>SQLite 多用户隔离</span><span>只读汇总 · 本机存储</span></div>
</form>
<script>
const f=document.getElementById("f"),u=document.getElementById("u"),p=document.getElementById("p"),btn=document.getElementById("btn"),err=document.getElementById("err");
f.onsubmit=async e=>{
  e.preventDefault();err.textContent="";btn.disabled=true;btn.textContent="正在验证…";
  try{
    const r=await fetch("api/auth/login",{method:"POST",headers:{"Content-Type":"application/json","X-Studio-Connect":"auth"},body:JSON.stringify({username:u.value.trim(),password:p.value})});
    if(!r.ok){err.textContent=await r.text()||"登录失败";return}
    location.reload();
  }catch{err.textContent="无法连接服务，请稍后重试"}
  finally{btn.disabled=false;btn.textContent="登录工作台"}
};
</script>
</body>
</html>"""
