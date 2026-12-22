"""비밀번호, 세션, 로그인 제한, 요청 출처 검사."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import secrets
import time
import unicodedata
from collections import defaultdict, deque
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection

from . import config, db

COOKIE_NAME = "chat_session"
PASSWORD_KEY = "password_hash"

# ---------- 비밀번호 (scrypt, 표준 라이브러리) ----------

_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode("ascii")  # noqa: E731
    return f"scrypt${_N}${_R}${_P}${b64(salt)}${b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
        dk = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, expected)


def password_is_set() -> bool:
    return bool(db.get_setting(PASSWORD_KEY))


def set_password(password: str) -> None:
    db.set_setting(PASSWORD_KEY, hash_password(password))
    db.delete_all_sessions()  # 비밀번호가 바뀌면 모든 기기 로그아웃


def check_password(password: str) -> bool:
    stored = db.get_setting(PASSWORD_KEY)
    return bool(stored) and verify_password(password, stored)


def ensure_bootstrap_password() -> None:
    """.env의 CHAT_PASSWORD로 첫 비밀번호를 만듭니다 (도커용)."""
    if not password_is_set() and config.BOOTSTRAP_PASSWORD:
        set_password(config.BOOTSTRAP_PASSWORD)
        print("[chat] CHAT_PASSWORD로 비밀번호를 설정했습니다. 이제 .env에서 그 줄을 지워도 됩니다.")


# ---------- 닉네임 ----------

def clean_nick(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    nick = unicodedata.normalize("NFC", raw).strip()
    nick = "".join(ch for ch in nick if unicodedata.category(ch)[0] != "C")
    nick = " ".join(nick.split())
    if not 1 <= len(nick) <= 20:
        return None
    return nick


# ---------- 세션 ----------

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _expiry() -> int:
    return db.now_ms() + config.SESSION_DAYS * 86_400_000


def create_session(nick: str) -> str:
    token = secrets.token_urlsafe(32)
    db.add_session(_hash_token(token), nick, _expiry())
    return token


class Session:
    __slots__ = ("token_hash", "nick")

    def __init__(self, token_hash: str, nick: str):
        self.token_hash = token_hash
        self.nick = nick


def get_session(conn: HTTPConnection) -> Session | None:
    token = conn.cookies.get(COOKIE_NAME)
    if not token or len(token) > 100:
        return None
    try:
        th = _hash_token(token)
    except UnicodeEncodeError:
        return None
    row = db.get_session(th)
    if not row:
        return None
    # 사용 중이면 만료일을 늘립니다 (하루에 한 번 정도만 기록)
    if row["expires_at"] - db.now_ms() < (config.SESSION_DAYS - 1) * 86_400_000:
        db.touch_session(th, _expiry())
    return Session(th, row["nick"])


def is_https(conn: HTTPConnection) -> bool:
    if conn.url.scheme in ("https", "wss"):
        return True
    if not _from_proxy(conn):
        return False
    proto = conn.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return proto == "https" or '"https"' in conn.headers.get("cf-visitor", "")


def cookie_secure(conn: HTTPConnection) -> bool:
    if config.COOKIE_SECURE in ("1", "true", "yes", "on"):
        return True
    if config.COOKIE_SECURE in ("0", "false", "no", "off"):
        return False
    return is_https(conn)


# ---------- 클라이언트 IP / 프록시 ----------

def _peer_ip(conn: HTTPConnection) -> str:
    return conn.client.host if conn.client else "unknown"


def _from_proxy(conn: HTTPConnection) -> bool:
    """같은 PC/도커 네트워크(cloudflared)에서 온 요청이면 프록시 헤더를 믿습니다."""
    try:
        ip = ipaddress.ip_address(_peer_ip(conn))
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def client_ip(conn: HTTPConnection) -> str:
    if _from_proxy(conn):
        cf = conn.headers.get("cf-connecting-ip", "").strip()
        if cf:
            return cf
        xff = conn.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[0].strip()
    return _peer_ip(conn)


# ---------- 로그인 실패 제한 ----------

class LoginLimiter:
    def __init__(self) -> None:
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}

    def retry_after(self, key: str) -> int:
        until = self._locked_until.get(key, 0)
        left = until - time.monotonic()
        if left <= 0:
            self._locked_until.pop(key, None)
            return 0
        return int(left) + 1

    def fail(self, key: str) -> None:
        now = time.monotonic()
        q = self._fails[key]
        q.append(now)
        while q and now - q[0] > config.LOGIN_WINDOW_SEC:
            q.popleft()
        if len(q) >= config.LOGIN_MAX_FAILS:
            self._locked_until[key] = now + config.LOGIN_LOCK_SEC
            q.clear()
        if len(self._fails) > 10_000:  # 메모리 보호
            self._fails.clear()

    def success(self, key: str) -> None:
        self._fails.pop(key, None)
        self._locked_until.pop(key, None)


limiter = LoginLimiter()


# ---------- Origin 검사 (다른 사이트에서 몰래 요청 막기) ----------

def origin_ok(conn: HTTPConnection, *, required: bool) -> bool:
    origin = conn.headers.get("origin")
    if not origin:
        return not required
    origin = origin.strip().rstrip("/").lower()
    if origin in config.ALLOWED_ORIGINS:
        return True
    netloc = urlsplit(origin).netloc
    hosts = {conn.headers.get("host", "").lower()}
    if _from_proxy(conn):
        fwd = conn.headers.get("x-forwarded-host", "").split(",")[0].strip().lower()
        if fwd:
            hosts.add(fwd)
    return bool(netloc) and netloc in hosts
