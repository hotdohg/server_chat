"""기본 동작 테스트:  python -m pytest -q"""
import os
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="chat-test-")
os.environ["CHAT_PASSWORD"] = "test-password-123"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from app import auth, config  # noqa: E402
from app.main import app  # noqa: E402

PW = "test-password-123"
ORIGIN = {"origin": "http://testserver"}
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


@pytest.fixture(autouse=True)
def reset_limiter():
    auth.limiter._fails.clear()
    auth.limiter._locked_until.clear()
    yield


def client(nick):
    c = TestClient(app)
    c.__enter__()
    r = c.post("/api/login", json={"nick": nick, "password": PW})
    assert r.status_code == 200, r.text
    return c


def recv_until(ws, type_):
    for _ in range(20):
        msg = ws.receive_json()
        if msg["type"] == type_:
            return msg
    raise AssertionError(f"{type_} not received")


def test_login_and_rate_limit():
    with TestClient(app) as c:
        assert c.get("/api/me").status_code == 401
        assert c.post("/api/login", json={"nick": "a", "password": "wrong"}).status_code == 401
        assert c.post("/api/login", json={"nick": "", "password": PW}).status_code == 400
        for _ in range(config.LOGIN_MAX_FAILS - 1):
            c.post("/api/login", json={"nick": "a", "password": "wrong"})
        r = c.post("/api/login", json={"nick": "a", "password": PW})
        assert r.status_code == 429  # 잠기면 맞는 비밀번호도 막힘
    auth.limiter._locked_until.clear()
    with TestClient(app) as c:
        r = c.post("/api/login", json={"nick": "  태서 ", "password": PW})
        assert r.status_code == 200
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie
        assert c.get("/api/me").json()["nick"] == "태서"


def test_rooms_and_cross_origin():
    c = client("태서")
    rooms = c.get("/api/rooms").json()
    assert rooms[0]["name"] == config.DEFAULT_ROOM
    r = c.post("/api/rooms", json={"name": "프로젝트"})
    assert r.status_code == 200
    assert c.post("/api/rooms", json={"name": "프로젝트"}).status_code == 409
    assert c.post("/api/rooms", json={"name": "x" * 31}).status_code == 400
    # 다른 사이트에서 온 요청은 차단
    bad = c.post("/api/rooms", json={"name": "해킹"}, headers={"origin": "https://evil.example"})
    assert bad.status_code == 403
    assert c.post("/api/rooms", json={"name": "정상"}, headers=ORIGIN).status_code == 200


def test_realtime_history_and_delete():
    a, b = client("철수"), client("영희")
    room = a.get("/api/rooms").json()[0]["id"]
    with a.websocket_connect("/ws", headers=ORIGIN) as wa, b.websocket_connect("/ws", headers=ORIGIN) as wb:
        assert recv_until(wa, "hello")["nick"] == "철수"
        recv_until(wb, "hello")

        wa.send_json({"type": "typing", "room_id": room})
        assert recv_until(wb, "typing")["nick"] == "철수"

        wa.send_json({"type": "send", "room_id": room, "body": "  안녕 <b>hi</b>\r\n둘째줄  "})
        ma = recv_until(wa, "message")["message"]
        mb = recv_until(wb, "message")["message"]
        assert ma == mb and ma["body"] == "안녕 <b>hi</b>\n둘째줄" and ma["nick"] == "철수"

        wa.send_json({"type": "send", "room_id": room, "body": "x" * 4001})
        assert recv_until(wa, "error")

        hist = b.get(f"/api/rooms/{room}/messages").json()
        assert hist[-1]["id"] == ma["id"]
        assert b.get(f"/api/rooms/{room}/messages?after={ma['id']}").json() == []
        ids = []
        for i in range(3):
            wb.send_json({"type": "send", "room_id": room, "body": f"m{i}"})
            ids.append(recv_until(wb, "message")["message"]["id"])
        page = b.get(f"/api/rooms/{room}/messages?before={ids[-1]}&limit=2").json()
        assert [m["id"] for m in page] == ids[:2]  # 오래된 것부터, 기준 바로 앞 2개

        assert b.delete(f"/api/messages/{ma['id']}").status_code == 403  # 남의 메시지
        assert a.delete(f"/api/messages/{ma['id']}").status_code == 200
        assert recv_until(wb, "deleted")["id"] == ma["id"]
        hist = {m["id"]: m for m in b.get(f"/api/rooms/{room}/messages").json()}
        assert hist[ma["id"]]["deleted"] is True and hist[ma["id"]]["body"] == ""


def test_ws_rejects_bad_origin_and_logged_out():
    a = client("민수")
    with pytest.raises(WebSocketDisconnect):
        with a.websocket_connect("/ws", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()
    anon = TestClient(app)
    with anon.websocket_connect("/ws", headers=ORIGIN) as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4001
    a.post("/api/logout")
    assert a.get("/api/me").status_code == 401


def test_upload_image_and_file():
    a = client("지은")
    room = a.get("/api/rooms").json()[0]["id"]
    r = a.post(f"/api/rooms/{room}/upload", files={"file": ("사진.png", PNG, "text/html")})
    assert r.status_code == 200, r.text
    img = r.json()
    assert img["kind"] == "image" and img["file_type"] == "image/png"
    f = a.get(f"/files/{img['file_key']}")
    assert f.status_code == 200 and f.headers["content-type"] == "image/png"
    assert f.headers["content-disposition"].startswith("inline")
    assert "sandbox" in f.headers["content-security-policy"]
    assert TestClient(app).get(f"/files/{img['file_key']}").status_code == 401

    r = a.post(f"/api/rooms/{room}/upload",
               files={"file": ("../../evil.html", b"<script>alert(1)</script>", "text/html")},
               data={"caption": "설명"})
    doc = r.json()
    assert doc["kind"] == "file" and doc["file_name"] == "evil.html" and doc["body"] == "설명"
    f = a.get(f"/files/{doc['file_key']}")
    assert f.headers["content-type"] == "application/octet-stream"
    assert f.headers["content-disposition"].startswith("attachment")

    # 지우면 파일도 사라짐
    a.delete(f"/api/messages/{doc['id']}")
    assert a.get(f"/files/{doc['file_key']}").status_code == 404
    assert not (config.UPLOAD_DIR / doc["file_key"]).exists()
    assert a.get("/files/..%2F..%2Fchat.db").status_code == 404


def test_nick_change_and_room_delete():
    a = client("하나")
    with a.websocket_connect("/ws", headers=ORIGIN) as ws:
        recv_until(ws, "hello")
        assert a.post("/api/nick", json={"nick": "두울"}).json()["nick"] == "두울"
        for _ in range(5):
            online = recv_until(ws, "presence")["online"]
            if any(o["nick"] == "두울" for o in online):
                break
        else:
            raise AssertionError("닉네임 변경이 접속자 목록에 반영되지 않음")
        room = a.post("/api/rooms", json={"name": "임시방"}).json()["id"]
        recv_until(ws, "rooms")
        assert a.delete(f"/api/rooms/{room}").status_code == 200
        assert recv_until(ws, "room_deleted")["room_id"] == room


def test_security_headers():
    with TestClient(app) as c:
        r = c.get("/")
        assert r.status_code == 200
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
        assert r.headers["x-content-type-options"] == "nosniff"
        assert c.get("/healthz").json() == {"ok": True}
