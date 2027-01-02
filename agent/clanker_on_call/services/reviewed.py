"""Matching request paths against a service's reviewed reads.

Each service lists, from its own API description, the GET operations the model may call with the query
parameters each accepts, and the GET operations it may not: those that act, those that return credentials
and those that return media. A path is refused unless it matches an allowed read.
"""

import re
from collections.abc import Mapping

PATH = re.compile(r"^(?:/[A-Za-z0-9 _.,:@'()&!+-]{1,200}){1,12}$")


def _pattern(template: str) -> re.Pattern:
    parts = re.split(r"(\{[^}]+\}|:[A-Za-z_]+$)", template)
    # A {..._route} placeholder takes the rest of the path, as proxy endpoints do.
    return re.compile("^" + "".join(".+" if part.endswith("_route}") else "[^/]+" if part.startswith(("{", ":"))
                                    else re.escape(part) for part in parts) + "$")


class ReviewedReads:
    def __init__(self, allowed: Mapping[str, tuple[str, ...]], actions: Mapping[str, str],
                 credentials: Mapping[str, str], media: frozenset[str], examples: str):
        self.allowed, self.actions, self.credentials, self.media = allowed, actions, credentials, media
        self.examples = examples
        self._patterns = {template: _pattern(template) for group in (allowed, actions, credentials, media)
                          for template in group}

    def template(self, path: str) -> str | None:
        """The template a concrete path calls. A literal path wins over a template such as /Artists/{name}."""
        if path in self._patterns:
            return path
        matches = [template for template, pattern in self._patterns.items() if pattern.match(path)]
        return min(matches, key=lambda template: template.count("{") + template.count(":")) if matches else None

    def refusal(self, path: str, params: Mapping) -> str | None:
        if not PATH.fullmatch(path) or "/../" in path + "/" or "/./" in path + "/":
            return f"Path must be an API path such as {self.examples.split(',')[0]}"
        template = self.template(path)
        if template in self.credentials:
            return f"Returns {self.credentials[template]} and is never read"
        if template in self.actions:
            return f"Never called: it {self.actions[template]}"
        if template in self.media:
            return "Returns media, images or files, not diagnostic text"
        if template not in self.allowed:
            section = "/" + path.strip("/").split("/", 1)[0]
            nearby = sorted(t for t in self.allowed if t == section or t.startswith(section + "/"))
            return "Not a reviewed read. " + (f"Reads under {section}: {', '.join(nearby[:40])}" if nearby
                                              else f"Reads include {self.examples}.")
        unknown = sorted(set(params) - set(self.allowed[template]))
        if unknown:
            accepted = ", ".join(self.allowed[template]) or "none"
            return f"{template} does not take {', '.join(unknown)}. It accepts: {accepted}"
        return None
