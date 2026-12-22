"""설정: 환경변수 또는 .env 파일에서 읽습니다."""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """python-dotenv 없이 .env를 읽습니다. 이미 있는 환경변수는 덮어쓰지 않습니다."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_dotenv(BASE_DIR / ".env")


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


HOST = os.environ.get("HOST", "127.0.0.1").strip() or "127.0.0.1"
PORT = _int("PORT", 8080)

DATA_DIR = Path(os.environ.get("DATA_DIR", "").strip() or (BASE_DIR / "data")).resolve()
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "chat.db"
STATIC_DIR = BASE_DIR / "static"

# 처음 실행 때만 쓰는 비밀번호 (해시로 저장된 뒤에는 .env에서 지워도 됨)
BOOTSTRAP_PASSWORD = os.environ.get("CHAT_PASSWORD", "")

SESSION_DAYS = _int("SESSION_DAYS", 30)
MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 25)
MAX_MESSAGE_CHARS = 4000

# 로그인 실패 제한: WINDOW 동안 MAX_FAILS번 틀리면 LOCK 동안 잠금
LOGIN_MAX_FAILS = _int("LOGIN_MAX_FAILS", 5)
LOGIN_WINDOW_SEC = 10 * 60
LOGIN_LOCK_SEC = _int("LOGIN_LOCK_MINUTES", 15) * 60

# auto: https로 들어온 요청(Cloudflare 포함)일 때만 Secure 쿠키
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "auto").strip().lower()

# Cloudflare 등 프록시 뒤에서 Origin 검사가 막힐 때 공개 주소를 적습니다.
# 예: ALLOWED_ORIGINS=https://chat.example.com
ALLOWED_ORIGINS = {
    o.strip().rstrip("/").lower()
    for o in os.environ.get("ALLOWED_ORIGINS", "").split(",")
    if o.strip()
}

DEFAULT_ROOM = "일반"
