"""One SDK message history per incident. Reports use a terminal structured tool."""

import json
from dataclasses import asdict

from anthropic import AsyncAnthropic
from pydantic import ValidationError

from clanker_on_call.agent.models import Context, Outcome, Report, StopReason, Turn, Rejection, rejection_reason
from clanker_on_call.tools.sanitize import clean
from clanker_on_call.tools.registry import ToolCall, ToolSpec


class AnthropicModel:
    def __init__(self, client: AsyncAnthropic, model: str, secrets: tuple[str, ...] = ()):
        self.secrets = secrets
        self.client = client
        self.model = model
        self.messages = []
        self.sent = 0

    async def generate(
        self, context: Context, tools: tuple[ToolSpec, ...], *, max_output_tokens: int
    ) -> Turn:
        if not self.messages:
            self.messages.append({"role": "user", "content": context.problem})
        else:
            results = [
                {"type": "tool_result", "tool_use_id": o.call_id, "is_error": bool(o.error),
                 "content": json.dumps(clean(asdict(o), self.secrets), ensure_ascii=False)}
                for o in context.observations[self.sent:]
            ]
            self.messages.append({"role": "user", "content": results})
            self.sent = len(context.observations)
        definitions = [
            {"name": t.name, "description": t.description,
             "input_schema": t.input_model.model_json_schema()} for t in tools
        ]
        definitions.append({"name": "submit_report", "description": "Finish with evidence IDs.",
                            "input_schema": Report.model_json_schema()})
        reply = await self.client.messages.create(
            model=self.model, max_tokens=max_output_tokens, system=context.instructions,
            messages=self.messages, tools=definitions,
        )
        self.messages.append({"role": "assistant", "content": reply.content})
        calls = tuple(ToolCall(b.id, b.name, b.input) for b in reply.content if b.type == "tool_use")
        decision = Outcome(StopReason.INCONCLUSIVE)
        if reply.stop_reason == "tool_use" and calls:
            if all(c.name != "submit_report" for c in calls):
                decision = calls
            elif len(calls) == 1:
                try:
                    report = Report.model_validate(calls[0].arguments)
                    decision = Outcome(StopReason.COMPLETED, report, calls[0].id)
                except ValidationError as error:
                    decision = Rejection((calls[0].id,), rejection_reason(error))
            else:
                decision = Rejection(tuple(c.id for c in calls), "Call submit_report alone, after the reads finish")
        return Turn(decision, reply.usage.input_tokens, reply.usage.output_tokens)
