"""python -m app 으로 서버를 실행합니다."""
from __future__ import annotations

import os
import socket
import sys

import uvicorn

from . import auth, config, db


def _lan_ips() -> list[str]:
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    return sorted(ips)


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if os.name != "nt":  # 리눅스: 방금 끈 서버의 TIME_WAIT 때문에 오탐하지 않게
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def main() -> int:
    db.connect()
    auth.ensure_bootstrap_password()
    ready = auth.password_is_set()
    db.close()
    if not ready:
        print("비밀번호가 아직 없습니다.\n"
              "  Windows: run.bat 을 다시 실행하세요.\n"
              "  직접 실행: python -m app.cli set-password\n"
              "  도커: .env 에 CHAT_PASSWORD=원하는비밀번호 를 넣고 다시 시작")
        return 1

    if not _port_free(config.HOST, config.PORT):
        print(f"포트 {config.PORT}을(를) 다른 프로그램이 쓰고 있습니다. "
              f".env 에서 PORT=다른번호 로 바꿔주세요.")
        return 1

    print("=" * 52)
    print(f" 채팅 서버 시작  →  http://localhost:{config.PORT}")
    if config.HOST in ("0.0.0.0", "::"):
        for ip in _lan_ips():
            print(f"   같은 와이파이에서  →  http://{ip}:{config.PORT}")
    print(f" 데이터 폴더: {config.DATA_DIR}")
    print(" 끄려면 이 창에서 Ctrl+C")
    print("=" * 52)

    uvicorn.run(
        "app.main:app",
        host=config.HOST,
        port=config.PORT,
        proxy_headers=False,  # 프록시 헤더는 app/auth.py에서 직접 처리
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
