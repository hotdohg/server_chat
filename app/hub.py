"""접속 중인 WebSocket 관리와 브로드캐스트."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from starlette.websockets import WebSocket


class Client:
    __slots__ = ("ws", "token_hash", "nick", "send_times", "last_typing")

    def __init__(self, ws: WebSocket, token_hash: str, nick: str):
        self.ws = ws
        self.token_hash = token_hash
        self.nick = nick
        self.send_times: list[float] = []
        self.last_typing = 0.0

    def allow_send(self, limit: int = 20, per_sec: float = 10.0) -> bool:
        """폭주 방지: per_sec 초 동안 limit개까지."""
        now = time.monotonic()
        self.send_times = [t for t in self.send_times if now - t < per_sec]
        if len(self.send_times) >= limit:
            return False
        self.send_times.append(now)
        return True


class Hub:
    def __init__(self) -> None:
        self.clients: set[Client] = set()

    def add(self, client: Client) -> None:
        self.clients.add(client)

    def remove(self, client: Client) -> None:
        self.clients.discard(client)

    def online(self) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        for c in self.clients:
            counts[c.nick] = counts.get(c.nick, 0) + 1
        return [{"nick": n, "devices": k} for n, k in sorted(counts.items())]

    async def _send(self, client: Client, text: str) -> None:
        try:
            await asyncio.wait_for(client.ws.send_text(text), timeout=5)
        except Exception:
            self.remove(client)
            try:
                await client.ws.close()
            except Exception:
                pass

    async def broadcast(self, payload: dict[str, Any], exclude: Client | None = None) -> None:
        text = json.dumps(payload, ensure_ascii=False)
        targets = [c for c in list(self.clients) if c is not exclude]
        if targets:
            await asyncio.gather(*(self._send(c, text) for c in targets))

    async def broadcast_presence(self) -> None:
        await self.broadcast({"type": "presence", "online": self.online()})

    async def kick_session(self, token_hash: str) -> None:
        for c in [c for c in self.clients if c.token_hash == token_hash]:
            self.remove(c)
            try:
                await c.ws.close(code=4001)
            except Exception:
                pass

    async def kick_all(self) -> None:
        for c in list(self.clients):
            self.remove(c)
            try:
                await c.ws.close(code=4001)
            except Exception:
                pass


hub = Hub()
