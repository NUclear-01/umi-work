"""应用层用户认证与角色（用户名+密码哈希、会话 cookie、管理员专属守卫）。"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass

from fastapi import HTTPException, Request

from host import config_store as config

SESSION_COOKIE = "umi_session"
LEGACY_COOKIE = "cad_agent_access"
SESSION_TTL = 7 * 24 * 3600
PBKDF2_ROUNDS = 200_000


@dataclass(frozen=True)
class UserContext:
    username: str
    role: str = "user"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def hash_password(password: str, salt: str | None = None, rounds: int = PBKDF2_ROUNDS) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"),
                                 bytes.fromhex(salt), int(rounds)).hex()
    return f"pbkdf2_sha256${rounds}${salt}${digest}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, rounds, salt, digest = str(encoded or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hash_password(password, salt, int(rounds)).split("$")[3]
        return hmac.compare_digest(got, digest)
    except Exception:
        return False


class AuthManager:
    def __init__(self, config_provider=None, config_writer=None):
        self._provider = config_provider or (lambda: config.read_section("auth"))
        self._writer = config_writer or (lambda section, value: config.write_section(section, value))
        self._sessions: dict[str, tuple[str, float]] = {}
        self._lock = threading.RLock()

    def _cfg(self) -> dict:
        return dict(self._provider() or {})

    def enabled(self) -> bool:
        return bool(self._cfg().get("enabled", True))

    def users(self) -> dict:
        users = self._cfg().get("users")
        return dict(users) if isinstance(users, dict) else {}

    def ensure_bootstrap(self) -> str:
        """无用户时写入默认 admin 哈希，返回明文初始口令（仅首次非空）。"""
        with self._lock:
            auth = self._cfg()
            if isinstance(auth.get("users"), dict) and auth["users"]:
                return ""
            password = str(auth.get("initial_admin_password") or "admin123")
            users = {"admin": {"role": "admin", "password_hash": hash_password(password)}}
            auth["enabled"] = True
            auth["users"] = users
            auth.pop("initial_admin_password", None)
            self._writer("auth", auth)
            return password

    def legacy_access_id(self) -> str:
        auth = self._cfg()
        val = str(auth.get("access_id") or "cad-agent-2026")
        return val

    def login(self, username: str, password: str) -> tuple[str, UserContext] | None:
        entry = self.users().get(str(username or ""))
        if not isinstance(entry, dict) or not verify_password(password, entry.get("password_hash")):
            return None
        role = str(entry.get("role") or "user")
        role = "admin" if role == "admin" else "user"
        user = UserContext(str(username), role)
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[token] = (user.username, time.time() + SESSION_TTL)
            return token, user

    def legacy_login(self, access_id: str) -> tuple[str, UserContext] | None:
        if not access_id or not hmac.compare_digest(str(access_id), self.legacy_access_id()):
            return None
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[token] = ("admin", time.time() + SESSION_TTL)
        return token, UserContext("admin", "admin")

    def logout(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(str(token or ""), None)

    def user_from_token(self, token: str) -> UserContext | None:
        if not token:
            return None
        with self._lock:
            hit = self._sessions.get(token)
            if not hit:
                return None
            uname, exp = hit
            if exp < time.time():
                self._sessions.pop(token, None)
                return None
        entry = self.users().get(uname)
        role = str((entry or {}).get("role") or ("admin" if uname == "admin" else "user"))
        return UserContext(uname, "admin" if role == "admin" else "user")

    def user_from_request(self, request: Request) -> UserContext | None:
        if not self.enabled():
            return UserContext("admin", "admin")
        u = self.user_from_token(request.cookies.get(SESSION_COOKIE, ""))
        if u:
            return u
        auth_header = str(request.headers.get("Authorization") or "")
        if auth_header.lower().startswith("bearer "):
            u = self.user_from_token(auth_header[7:].strip())
            if u:
                return u
        legacy = request.cookies.get(LEGACY_COOKIE, "")
        if legacy and hmac.compare_digest(legacy, self.legacy_access_id()):
            return UserContext("admin", "admin")
        return None

    def require_user(self, request: Request) -> UserContext:
        u = self.user_from_request(request)
        if not u:
            raise HTTPException(401, "请先登录（用户名+密码）")
        return u

    def require_admin(self, request: Request) -> UserContext:
        u = self.require_user(request)
        if not u.is_admin:
            raise HTTPException(403, "该设置仅限管理员修改")
        return u
