"""관리 명령.

  python -m app.cli set-password     비밀번호 설정/변경 (모든 기기 로그아웃)
  python -m app.cli ensure-password  비밀번호가 없을 때만 설정 (run.bat이 사용)
  python -m app.cli logout-all       모든 기기 로그아웃
"""
from __future__ import annotations

import getpass
import sys

from . import auth, db


def _ask_new_password() -> str:
    while True:
        pw = getpass.getpass("새 채팅 비밀번호 (8자 이상, 입력해도 화면에 안 보임): ")
        if len(pw) < 8:
            print("  8자 이상으로 해주세요. 외부에 공개될 서버라 길수록 안전합니다.")
            continue
        if getpass.getpass("한 번 더 입력: ") != pw:
            print("  두 번 입력한 비밀번호가 다릅니다. 다시 해주세요.")
            continue
        return pw


def set_password() -> None:
    db.connect()
    auth.set_password(_ask_new_password())
    print("비밀번호를 저장했습니다. (기존에 로그인한 기기는 모두 로그아웃됩니다)")


def ensure_password() -> None:
    db.connect()
    auth.ensure_bootstrap_password()
    if auth.password_is_set():
        return
    print("처음 실행입니다. 채팅방에 들어갈 때 쓸 비밀번호를 정해주세요.")
    auth.set_password(_ask_new_password())
    print("비밀번호를 저장했습니다.")


def logout_all() -> None:
    db.connect()
    n = db.delete_all_sessions()
    print(f"로그인 {n}개를 모두 끊었습니다. (서버가 켜져 있다면 다음 메시지부터 적용)")


COMMANDS = {"set-password": set_password, "ensure-password": ensure_password, "logout-all": logout_all}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(__doc__)
        return 2
    try:
        COMMANDS[argv[0]]()
    except (KeyboardInterrupt, EOFError):
        print("\n취소했습니다.")
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
