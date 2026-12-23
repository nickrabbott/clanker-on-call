"""Explicit read capabilities. Registration alone grants no permission."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ConfigDict, JsonValue


class Arguments(BaseModel):
    """Subclass per tool. Generate schemas and validate locally from the same type."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[Arguments] = Arguments


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, JsonValue]


@dataclass(frozen=True)
class Observation:
    """Bounded, sanitized evidence correlated with the originating call."""

    call_id: str
    data: JsonValue = None
    error: str | None = None
    truncated: bool = False


class Tool(Protocol):
    @property
    def spec(self) -> ToolSpec: ...

    async def execute(self, arguments: Arguments) -> JsonValue:
        """Read from a service using validated arguments. Return untrusted data."""
        ...


type Registry = Mapping[str, Tool]