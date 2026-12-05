import httpx
from typing import Protocol


class Messenger(Protocol):
    async def send(self, chat_id: int, text: str) -> None: ...


class RecordingMessenger:
    def __init__(self):
        self.sent: list[tuple[int, str]] = []

    async def send(self, chat_id: int, text: str) -> None:
        self.sent.append((chat_id, text))


class TelegramMessenger:
    def __init__(self, token: str):
        self.token = token

    async def send(self, chat_id: int, text: str) -> None:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                                         json={"chat_id": chat_id, "text": text})
            response.raise_for_status()
