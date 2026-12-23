"""Provider-independent decisions and outcomes for a single investigation."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from clanker_on_call.tools.registry import Observation, ToolCall, ToolSpec


class Report(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    summary: str = Field(min_length=1)
    evidence_ids: list[str]
    hypothesis: str | None = None
    recommendation: str | None = None


class StopReason(StrEnum):
    COMPLETED = "completed"
    INCONCLUSIVE = "inconclusive"
    BUDGET_EXHAUSTED = "budget_exhausted"
    ERROR = "error"


@dataclass(frozen=True)
class Outcome:
    reason: StopReason
    report: Report | None = None


@dataclass(frozen=True)
class Turn:
    """A request for observations or a terminal result, plus provider usage."""

    decision: tuple[ToolCall, ...] | Outcome
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Context:
    instructions: str
    problem: str
    observations: tuple[Observation, ...] = ()


class Model(Protocol):
    """One session per investigation. Keep opaque provider history private."""

    async def generate(
        self, context: Context, tools: tuple[ToolSpec, ...], *, max_output_tokens: int
    ) -> Turn: ...
