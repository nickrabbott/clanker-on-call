import json
import re
from pathlib import Path

from clanker_on_call.agent.models import Context
from clanker_on_call.incidents.models import Incident
from clanker_on_call.tools.registry import Observation

PROMPT = (Path(__file__).parents[1] / "prompts/oncall.md").read_text()
# Checks about the TV guide pipeline, and words that put a manual question there.
GUIDE_CHECKS = frozenset({"jellyfin-guide", "xmltv-file", "export"})
GUIDE_WORDS = re.compile(r"(?i)\b(guide|xmltv|epg|listings?|tv ?guide)\b")


def about_guide(incident: Incident) -> bool:
    return incident.resource in GUIDE_CHECKS or bool(GUIDE_WORDS.search(incident.summary))


def build_context(incident: Incident, observations: tuple[Observation, ...], *,
                  guidance: str = "", xmltv_available: bool = True, homelab: str = "") -> Context:
    instructions = PROMPT
    if homelab:
        instructions += (
            "\n## Homelab context\n\nWritten by the operator. It describes what exists, how it connects and "
            "what is intended. Prefer it to assumptions, and confirm current state with the tools: it can be out "
            "of date.\n\n" + homelab
        )
    if incident.source == "verification":
        instructions += (
            "\nThis is a read-only follow-up. Reassess the previous action using fresh evidence. "
            "Summarize what was attempted, what worked, what remains unresolved or unknown, "
            "and any further safe options or owner intervention. Do not repeat the action.\n"
        )
    if not xmltv_available and about_guide(incident):
        instructions += ("\nDirect XMLTV coverage is unavailable. Report production XMLTV "
                         "coverage as unknown. Export success alone cannot establish coverage.\n")
    if guidance and incident.source == "manual":
        instructions += "\nOperator guidance within the read-only policy:\n" + guidance
    problem = json.dumps({
        "resource": incident.resource,
        "summary": incident.summary[:2048],
        "checks": {r.check: r.status.value for r in incident.evidence},
    })
    return Context(instructions, problem, observations)
