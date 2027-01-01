"""Provider-independent decisions and outcomes for a single investigation."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from clanker_on_call.tools.registry import Observation, ToolCall, ToolSpec


class Report(BaseModel):
    """An evidence-backed incident narrative with remediation. See prompts/oncall.md."""

    model_config = ConfigDict(extra="forbid", strict=True)
    conclusion: str = Field(min_length=1, max_length=600,
                            description="One sentence: what happened and the probable cause.")
    confidence: Literal["high", "medium", "low"] = Field(description="Strength of the evidence.")
    narrative: str = Field(min_length=1, max_length=20000,
                           description="Chronological, causal account of the incident with evidence, in Markdown.")
    remediation: str = Field(min_length=1, max_length=8000,
                             description="Recommendations derived from the findings, with commands, in Markdown.")
    evidence_ids: list[str] = Field(description="Exact IDs of the observations the report relies on.")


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
