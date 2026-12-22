# 채팅 서버

비밀번호 하나로 잠그는 개인용 실시간 채팅 서버입니다. 들어올 때 닉네임만 정하면 되고,
나중에 다른 사람에게 비밀번호를 알려주면 같이 쓸 수 있습니다.

- 채팅방 여러 개, 실시간 메시지, 입력 중 표시, 접속자 목록
- 사진/파일 보내기 (붙여넣기·드래그 가능), 내 메시지 삭제
- 기록은 `data/chat.db`, 파일은 `data/uploads/`에 저장
- PC·모바일 화면, 다크 모드, 자동 재연결, 브라우저 알림(https에서)

## Windows에서 실행
1. `run.bat` 더블클릭
2. 처음 한 번 비밀번호를 정함 (8자 이상)
3. 브라우저에서 http://localhost:8080

같은 와이파이의 폰에서 쓰려면 `.env.example`을 `.env`로 복사하고 `HOST=0.0.0.0`으로 바꾼 뒤 다시 실행
(서버 창에 나오는 `http://192.168.x.x:8080` 주소로 접속, Windows 방화벽 허용 필요).

## 집 서버(Ubuntu, 도커)
```bash
cp .env.example .env      # CHAT_PASSWORD=원하는비밀번호 추가
docker compose up -d --build
```
처음 켜진 뒤 `.env`에서 CHAT_PASSWORD 줄은 지워도 됩니다.

## Cloudflare 연결 (나중에)
방법 A, 대시보드 + 도커:
1. Cloudflare Zero Trust → Networks → Tunnels → Create tunnel (cloudflared)
2. 토큰을 `.env`의 `TUNNEL_TOKEN=`에 붙여넣기
3. Public hostname 추가: `chat.내도메인` → Service `http://chat:8080`
4. `docker-compose.yml`의 cloudflared 주석을 풀고 `docker compose up -d`

방법 B, Windows PC에서 바로: cloudflared 설치 후 같은 방식으로 터널을 만들고 Service를 `http://localhost:8080`으로.

웹소켓이 연결 안 되면 `.env`에 `ALLOWED_ORIGINS=https://chat.내도메인`을 추가하세요.
더 안전하게 하려면 Cloudflare Access(이메일 인증)를 앞에 붙이는 것을 추천합니다.

## 관리 명령
```
.venv\Scripts\python -m app.cli set-password   # 비밀번호 변경 (모든 기기 로그아웃)
.venv\Scripts\python -m app.cli logout-all     # 모든 기기 로그아웃
```
도커: `docker compose exec chat python -m app.cli set-password`

## 보안 메모
- 기본은 이 PC(127.0.0.1)에서만 열림. Cloudflare 터널은 이 상태 그대로 연결됨
- 비밀번호는 scrypt 해시로 저장, 5번 틀리면 15분 잠금
- 쿠키는 HttpOnly·SameSite, https에서는 Secure
- 업로드 파일은 로그인해야 받을 수 있고, 사진 외 파일은 다운로드로만 열림

## 테스트
```
.venv\Scripts\python -m pip install pytest httpx
.venv\Scripts\python -m pytest -q
```
