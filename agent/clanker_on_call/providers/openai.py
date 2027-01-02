"""Replay one incident's Responses history in memory for ChatGPT plan requests."""

import json
import logging
from dataclasses import asdict

import httpx2 as httpx
from pydantic import ValidationError

from clanker_on_call.agent.models import Context, Outcome, Report, StopReason, Turn, Rejection, rejection_reason
from clanker_on_call.providers.chatgpt import API, USAGE
from clanker_on_call.tools.registry import ToolCall, ToolSpec
from clanker_on_call.tools.sanitize import clean


async def completed(response):
    if response.status_code != 200:
        logging.error("ChatGPT returned HTTP %d. Check auth login, models list and plan usage.",
                      response.status_code)
        response.raise_for_status()
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        event = json.loads(data)
        if event["type"] == "response.completed":
            return event["response"]
        if event["type"] in {"response.failed", "response.incomplete", "error"}:
            logging.error("ChatGPT stream failed. Check model and usage. %s", USAGE)
            break
    raise ValueError("No completed response")


class OpenAIModel:
    def __init__(self, client: httpx.AsyncClient, model: str, secrets: tuple[str, ...] = ()):
        self.client = client
        self.model = model
        self.secrets = secrets
        self.items = []
        self.sent = 0

    async def generate(self, context: Context, tools: tuple[ToolSpec, ...], *,
                       max_output_tokens: int) -> Turn:
        if not self.items:
            self.items.append({"role": "user", "content": context.problem})
        for obs in context.observations[self.sent:]:
            self.items.append({"type": "function_call_output", "call_id": obs.call_id,
                               "output": json.dumps(clean(asdict(obs), self.secrets))})
        self.sent = len(context.observations)
        functions = [
            dict(type="function", name=t.name, description=t.description,
                 parameters=t.input_model.model_json_schema(), strict=False) for t in tools
        ]
        functions.append(dict(type="function", name="submit_report", strict=False,
                              description="Finish with evidence call IDs.",
                              parameters=Report.model_json_schema()))
        body = dict(model=self.model, input=self.items, stream=True, store=False,
                    instructions=context.instructions.replace("tool_use", "call_id"),
                    include=["reasoning.encrypted_content"], tool_choice="required",
                    tools=[dict(type="namespace", name="clanker",
                                description="Investigate and report", tools=functions)])
        async with self.client.stream("POST", API + "/responses", json=body) as response:
            reply = await completed(response)
        usage = reply["usage"]
        decision = Outcome(StopReason.INCONCLUSIVE)
        # The plan endpoint rejects max_output_tokens. Stop before executing more tools.
        if usage["output_tokens"] > max_output_tokens:
            decision = Outcome(StopReason.BUDGET_EXHAUSTED)
        else:
            self.items.extend(reply["output"])
            calls = []
            for item in reply["output"]:
                if item["type"] == "function_call":
                    if item.get("namespace") != "clanker":
                        raise ValueError("Unexpected tool namespace")
                    calls.append(ToolCall(item["call_id"], item["name"], json.loads(item["arguments"])))
            if calls and all(c.name != "submit_report" for c in calls):
                decision = tuple(calls)
            elif len(calls) == 1:
                try:
                    decision = Outcome(StopReason.COMPLETED, Report.model_validate(calls[0].arguments), calls[0].id)
                except ValidationError as error:
                    decision = Rejection((calls[0].id,), rejection_reason(error))
            elif calls:
                decision = Rejection(tuple(c.id for c in calls), "Call submit_report alone, after the reads finish")
        return Turn(decision, usage["input_tokens"], usage["output_tokens"])
