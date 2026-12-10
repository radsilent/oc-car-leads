"""robots.txt parsing with the wildcard rules big sites actually use.

Python's urllib.robotparser only does prefix matching, so a rule such as
``Disallow: /Cars/l-*?*page=`` would be misread. This follows RFC 9309: pick the
most specific user-agent group, support ``*`` and ``$``, longest match wins and
``Allow`` wins a tie.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit


@dataclass
class _Rule:
    allow: bool
    pattern: str
    regex: re.Pattern[str]


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[_Rule] = field(default_factory=list)


def _compile(pattern: str) -> re.Pattern[str]:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.compile("^" + regex + ("$" if anchored else ""))


class RobotsRules:
    def __init__(self, text: str, user_agent: str) -> None:
        self._product = user_agent.split("/")[0].split()[0].lower() if user_agent else "*"
        self._groups = self._parse(text)
        self._rules = self._select_rules()

    @staticmethod
    def _parse(text: str) -> list[_Group]:
        groups: list[_Group] = []
        current: _Group | None = None
        last_was_agent = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            key, value = (part.strip() for part in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if current is None or not last_was_agent:
                    current = _Group()
                    groups.append(current)
                current.agents.append(value.lower())
                last_was_agent = True
            elif key in ("allow", "disallow") and current is not None:
                last_was_agent = False
                if key == "disallow" and value == "":
                    continue  # empty Disallow means allow everything
                current.rules.append(_Rule(key == "allow", value, _compile(value)))
            else:
                last_was_agent = False
        return groups

    def _select_rules(self) -> list[_Rule]:
        specific = [
            g for g in self._groups if any(a != "*" and a in self._product for a in g.agents)
        ]
        chosen = specific or [g for g in self._groups if "*" in g.agents]
        return [rule for group in chosen for rule in group.rules]

    def can_fetch(self, url: str) -> bool:
        parts = urlsplit(url)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best: _Rule | None = None
        for rule in self._rules:
            if not rule.regex.match(target):
                continue
            if (
                best is None
                or len(rule.pattern) > len(best.pattern)
                or (len(rule.pattern) == len(best.pattern) and rule.allow)
            ):
                best = rule
        return True if best is None else best.allow
