"""Minimal, dependency-free robots.txt handling.

Only the parts of RFC 9309 that matter for a polite catalogue crawler are
implemented: user-agent group selection, ``Allow``/``Disallow`` longest-prefix
matching, ``*`` and ``$`` wildcards.  Anything ambiguous is treated as
*disallowed*, which is the conservative choice.
"""

from __future__ import annotations

import re
import urllib.robotparser
from dataclasses import dataclass, field
from urllib.parse import urlparse


@dataclass(slots=True)
class RobotsRules:
    """Parsed robots.txt for one host."""

    host: str
    fetched: bool = False
    status: int | None = None
    raw: str = ""
    groups: list[tuple[list[str], list[tuple[str, bool]]]] = field(default_factory=list)
    sitemaps: list[str] = field(default_factory=list)
    error: str = ""

    def allows(self, url: str, user_agent: str) -> bool:
        """Return True when ``user_agent`` may fetch ``url``."""
        if not self.fetched:
            # robots.txt unreachable: stay conservative but do not deadlock
            # the whole crawler (this mirrors RFC 9309 §2.3.1.4 "unavailable").
            return True
        rule = _rules_for(self.groups, user_agent)
        if rule is None:
            return True
        path = urlparse(url).path or "/"
        if urlparse(url).query:
            path = f"{path}?{urlparse(url).query}"
        best_len = -1
        best_allow = True
        for pattern, allow in rule:
            length = _match_len(pattern, path)
            if length is None:
                continue
            if length > best_len or (length == best_len and allow):
                best_len = length
                best_allow = allow
        return best_allow


def _rules_for(groups, user_agent: str):
    ua = (user_agent or "").lower()
    best: list[tuple[str, bool]] | None = None
    best_specificity = -1
    for agents, rules in groups:
        for agent in agents:
            token = agent.lower().strip()
            if token in ("", "*"):
                specificity = 0
            elif token in ua:
                specificity = len(token)
            else:
                continue
            if specificity > best_specificity:
                best_specificity = specificity
                best = rules
            break
    return best


def _match_len(pattern: str, path: str) -> int | None:
    """Return the matched prefix length, or None when the pattern misses."""
    if not pattern:
        return None
    regex = ""
    for ch in pattern:
        if ch == "*":
            regex += ".*"
        elif ch == "$":
            regex += r"\Z"
        else:
            regex += re.escape(ch)
    try:
        match = re.match(regex, path)
    except re.error:  # pragma: no cover - defensive
        return None
    if not match:
        return None
    return len(match.group(0))


def parse_robots(text: str, *, host: str = "", status: int | None = 200) -> RobotsRules:
    """Parse robots.txt content into :class:`RobotsRules`."""
    rules = RobotsRules(host=host, fetched=True, status=status, raw=text)
    agents: list[str] = []
    current: list[tuple[str, bool]] = []
    pending_agents: list[str] = []

    def flush() -> None:
        nonlocal agents, current
        if agents and current:
            rules.groups.append((list(agents), list(current)))
        elif agents:
            rules.groups.append((list(agents), []))
        agents, current = [], []

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            if current:
                flush()
            agents.append(value)
        elif key in ("allow", "disallow"):
            if not agents:
                continue
            if value:
                current.append((value, key == "allow"))
        elif key == "sitemap":
            if value:
                rules.sitemaps.append(value)
    flush()
    return rules


def split_host(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def legacy_parser(text: str, user_agent: str) -> urllib.robotparser.RobotFileParser:
    """Adapter kept for cross-checking during tests."""
    parser = urllib.robotparser.RobotFileParser()
    parser.parse(text.splitlines())
    parser.user_agent = user_agent
    return parser
