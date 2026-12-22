"""채팅 서버 본체: HTTP API + WebSocket."""
from __future__ import annotations

import json
import os
import re
import secrets
import time
import unicodedata
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import auth, config, db
from .hub import Client, hub

APP_CSP = (
    "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self' ws: wss:; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'self'"
)
FILE_CSP = "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.connect()
    db.purge_expired_sessions()
    auth.ensure_bootstrap_password()
    if not auth.password_is_set():
        print("[chat] 경고: 비밀번호가 없습니다. run.bat을 다시 실행하거나 "
              "'python -m app.cli set-password'로 설정하세요.")
    yield
    await hub.kick_all()
    db.close()


app = FastAPI(title="Chat Server", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


# ---------- 공통 미들웨어 ----------

@app.middleware("http")
async def security(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS") and not auth.origin_ok(request, required=False):
        return JSONResponse({"detail": "허용되지 않은 출처입니다."}, status_code=403)
    response = await call_next(request)
    h = response.headers
    h.setdefault("Content-Security-Policy", APP_CSP)
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path.startswith("/api/"):
        h.setdefault("Cache-Control", "no-store")
    return response


def require_session(request: Request) -> auth.Session:
    sess = auth.get_session(request)
    if not sess:
        raise HTTPException(401, "로그인이 필요합니다.")
    return sess


async def read_json(request: Request) -> dict:
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        raise HTTPException(400, "잘못된 요청입니다.")
    if not isinstance(data, dict):
        raise HTTPException(400, "잘못된 요청입니다.")
    return data


def clean_room_name(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    name = unicodedata.normalize("NFC", raw).strip()
    name = " ".join("".join(ch for ch in name if unicodedata.category(ch)[0] != "C").split())
    return name if 1 <= len(name) <= 30 else None


def clean_body(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    body = unicodedata.normalize("NFC", raw).replace("\r\n", "\n").replace("\r", "\n")
    body = "".join(ch for ch in body if ch in "\n\t" or unicodedata.category(ch) != "Cc")
    body = body.strip()
    if not body or len(body) > config.MAX_MESSAGE_CHARS:
        return None
    return body


# ---------- 페이지 ----------

@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(config.STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"ok": True}


app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


# ---------- 로그인 ----------

@app.post("/api/login")
async def login(request: Request):
    ip = auth.client_ip(request)
    wait = auth.limiter.retry_after(ip)
    if wait:
        raise HTTPException(429, f"너무 많이 틀렸습니다. {wait // 60 + 1}분 뒤에 다시 시도하세요.")
    if not auth.password_is_set():
        raise HTTPException(503, "서버 비밀번호가 아직 설정되지 않았습니다.")

    data = await read_json(request)
    password = data.get("password")
    nick = auth.clean_nick(data.get("nick"))
    if not isinstance(password, str) or not password or len(password) > 256:
        raise HTTPException(400, "비밀번호를 입력하세요.")
    if not nick:
        raise HTTPException(400, "닉네임은 1~20자로 입력하세요.")

    if not await run_in_threadpool(auth.check_password, password):
        auth.limiter.fail(ip)
        raise HTTPException(401, "비밀번호가 틀렸습니다.")
    auth.limiter.success(ip)

    token = auth.create_session(nick)
    resp = JSONResponse({"nick": nick})
    resp.set_cookie(
        auth.COOKIE_NAME, token,
        max_age=config.SESSION_DAYS * 86400, httponly=True, samesite="lax",
        secure=auth.cookie_secure(request), path="/",
    )
    return resp


@app.post("/api/logout")
async def logout(request: Request):
    sess = auth.get_session(request)
    if sess:
        db.delete_session(sess.token_hash)
        await hub.kick_session(sess.token_hash)
        await hub.broadcast_presence()
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE_NAME, path="/")
    return resp


@app.get("/api/me")
async def me(request: Request):
    sess = require_session(request)
    return {"nick": sess.nick, "max_upload_mb": config.MAX_UPLOAD_MB,
            "max_message_chars": config.MAX_MESSAGE_CHARS}


@app.post("/api/nick")
async def change_nick(request: Request):
    sess = require_session(request)
    nick = auth.clean_nick((await read_json(request)).get("nick"))
    if not nick:
        raise HTTPException(400, "닉네임은 1~20자로 입력하세요.")
    db.set_session_nick(sess.token_hash, nick)
    for c in hub.clients:
        if c.token_hash == sess.token_hash:
            c.nick = nick
    await hub.broadcast_presence()
    return {"nick": nick}


# ---------- 방 ----------

@app.get("/api/rooms")
async def rooms(request: Request):
    require_session(request)
    return db.list_rooms()


@app.post("/api/rooms")
async def create_room(request: Request):
    require_session(request)
    name = clean_room_name((await read_json(request)).get("name"))
    if not name:
        raise HTTPException(400, "방 이름은 1~30자로 입력하세요.")
    if len(db.list_rooms()) >= 100:
        raise HTTPException(400, "방은 100개까지 만들 수 있습니다.")
    try:
        room_id = db.create_room(name)
    except Exception:
        raise HTTPException(409, "같은 이름의 방이 이미 있습니다.")
    await hub.broadcast({"type": "rooms", "rooms": db.list_rooms()})
    return {"id": room_id, "name": name}


@app.delete("/api/rooms/{room_id}")
async def delete_room(room_id: int, request: Request):
    require_session(request)
    if not db.get_room(room_id):
        raise HTTPException(404, "방이 없습니다.")
    if len(db.list_rooms()) <= 1:
        raise HTTPException(400, "마지막 방은 지울 수 없습니다.")
    for key in db.delete_room(room_id):
        _remove_upload(key)
    await hub.broadcast({"type": "room_deleted", "room_id": room_id})
    await hub.broadcast({"type": "rooms", "rooms": db.list_rooms()})
    return {"ok": True}


@app.get("/api/rooms/{room_id}/messages")
async def messages(room_id: int, request: Request, before: int | None = None,
                   after: int | None = None, limit: int = 50):
    require_session(request)
    if not db.get_room(room_id):
        raise HTTPException(404, "방이 없습니다.")
    return db.history(room_id, before, after, max(1, min(limit, 200)))


# ---------- 메시지 삭제 ----------

@app.delete("/api/messages/{msg_id}")
async def delete_message(msg_id: int, request: Request):
    sess = require_session(request)
    row = db.get_message(msg_id)
    if not row or row["deleted"]:
        raise HTTPException(404, "메시지가 없습니다.")
    if row["nick"].casefold() != sess.nick.casefold():
        raise HTTPException(403, "내 메시지만 지울 수 있습니다.")
    db.mark_deleted(msg_id)
    if row["file_key"]:
        _remove_upload(row["file_key"])
    await hub.broadcast({"type": "deleted", "id": msg_id, "room_id": row["room_id"]})
    return {"ok": True}


# ---------- 파일 업로드 / 다운로드 ----------

IMAGE_TYPES = {  # 확인된 이미지 형식만 미리보기 (SVG 제외)
    "png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
}
KEY_RE = re.compile(r"^[0-9a-f]{32}(\.[a-z0-9]{1,10})?$")


def _sniff_image(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def _clean_filename(name: str | None) -> str:
    name = unicodedata.normalize("NFC", name or "").replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C").strip(" .")
    return (name or "file")[:120]


def _remove_upload(key: str) -> None:
    if key and KEY_RE.match(key):
        try:
            (config.UPLOAD_DIR / key).unlink(missing_ok=True)
        except OSError:
            pass


@app.post("/api/rooms/{room_id}/upload")
async def upload(room_id: int, request: Request):
    sess = require_session(request)
    if not db.get_room(room_id):
        raise HTTPException(404, "방이 없습니다.")
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    try:
        declared = int(request.headers.get("content-length", "0"))
    except ValueError:
        declared = 0
    if declared > limit + 64 * 1024:
        raise HTTPException(413, f"파일은 {config.MAX_UPLOAD_MB}MB까지 올릴 수 있습니다.")

    form = await request.form(max_files=1, max_fields=2)
    try:
        f = form.get("file")
        if not isinstance(f, UploadFile):
            raise HTTPException(400, "파일이 없습니다.")
        raw_caption = form.get("caption")
        caption = (clean_body(raw_caption) or "") if isinstance(raw_caption, str) else ""

        orig = _clean_filename(f.filename)
        tmp = config.UPLOAD_DIR / f"{secrets.token_hex(16)}.part"
        size, head = 0, b""
        try:
            with open(tmp, "wb") as out:
                while chunk := await f.read(1024 * 1024):
                    if not head:
                        head = chunk[:16]
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(413, f"파일은 {config.MAX_UPLOAD_MB}MB까지 올릴 수 있습니다.")
                    out.write(chunk)
            if size == 0:
                raise HTTPException(400, "빈 파일입니다.")

            img = _sniff_image(head)
            if img:
                kind, ftype, ext = "image", IMAGE_TYPES[img], img
            else:
                kind, ftype = "file", "application/octet-stream"
                ext = Path(orig).suffix.lower().lstrip(".")
                ext = ext if re.fullmatch(r"[a-z0-9]{1,10}", ext) else ""
            key = secrets.token_hex(16) + (f".{ext}" if ext else "")
            os.replace(tmp, config.UPLOAD_DIR / key)
        finally:
            tmp.unlink(missing_ok=True)
    finally:
        await form.close()

    msg = db.add_message(room_id, sess.nick, caption, kind=kind, file_key=key,
                         file_name=orig, file_size=size, file_type=ftype)
    await hub.broadcast({"type": "message", "message": msg})
    return msg


@app.get("/files/{key}")
async def get_file(key: str, request: Request):
    require_session(request)
    if not KEY_RE.match(key):
        raise HTTPException(404, "파일이 없습니다.")
    meta = db.file_meta(key)
    path = config.UPLOAD_DIR / key
    if not meta or meta["deleted"] or not path.is_file():
        raise HTTPException(404, "파일이 없습니다.")
    is_image = meta["file_type"] in IMAGE_TYPES.values()
    return FileResponse(
        path,
        media_type=meta["file_type"] if is_image else "application/octet-stream",
        filename=meta["file_name"],
        content_disposition_type="inline" if is_image else "attachment",
        headers={"Content-Security-Policy": FILE_CSP,
                 "Cache-Control": "private, max-age=31536000, immutable"},
    )


# ---------- WebSocket ----------

@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not auth.origin_ok(ws, required=True):
        await ws.close(code=1008)
        return
    await ws.accept()
    sess = auth.get_session(ws)
    if not sess:
        await ws.close(code=4001)  # 브라우저가 로그인 화면으로 돌아가게
        return

    client = Client(ws, sess.token_hash, sess.nick)
    hub.add(client)
    try:
        await ws.send_text(json.dumps({
            "type": "hello", "nick": client.nick,
            "rooms": db.list_rooms(), "online": hub.online(),
        }, ensure_ascii=False))
        await hub.broadcast_presence()

        while True:
            raw = await ws.receive_text()
            if len(raw) > config.MAX_MESSAGE_CHARS * 4 + 200:
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            kind = data.get("type")

            if kind == "ping":
                await ws.send_text('{"type":"pong"}')

            elif kind == "send":
                # 로그아웃/비밀번호 변경 뒤에는 보내지 못하게 매번 확인
                if not db.get_session(client.token_hash):
                    await ws.close(code=4001)
                    break
                room_id, body = data.get("room_id"), clean_body(data.get("body"))
                if not isinstance(room_id, int) or not db.get_room(room_id) or body is None:
                    await ws.send_text(json.dumps({"type": "error", "error": "보낼 수 없는 메시지입니다."},
                                                  ensure_ascii=False))
                    continue
                if not client.allow_send():
                    await ws.send_text(json.dumps({"type": "error", "error": "너무 빨리 보내고 있습니다."},
                                                  ensure_ascii=False))
                    continue
                msg = db.add_message(room_id, client.nick, body)
                client.last_typing = 0.0  # 보낸 직후 다시 입력하면 바로 '입력 중' 표시
                await hub.broadcast({"type": "message", "message": msg, "cid": data.get("cid")})

            elif kind == "typing":
                room_id = data.get("room_id")
                now = time.monotonic()
                if isinstance(room_id, int) and now - client.last_typing > 2:
                    client.last_typing = now
                    await hub.broadcast({"type": "typing", "room_id": room_id, "nick": client.nick},
                                        exclude=client)
    except WebSocketDisconnect:
        pass
    except RuntimeError:
        pass  # 이미 닫힌 소켓
    finally:
        hub.remove(client)
        await hub.broadcast_presence()
