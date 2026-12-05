from typing import Protocol
from .schema import DriverForm


class LLMReader(Protocol):
    async def read(self, text: str, context: dict) -> DriverForm: ...
