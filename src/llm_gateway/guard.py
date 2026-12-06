import math
import re
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Finding(StrEnum):
    PRIVATE_KEY = "private_key"  # pragma: allowlist secret
    CLOUD_ACCESS_KEY = "cloud_access_key"
    JWT = "jwt"
    BEARER_TOKEN = "bearer_token"
    CONNECTION_STRING = "connection_string"
    HIGH_ENTROPY_ASSIGNMENT = "high_entropy_assignment"
    EMAIL = "email"
    CARD_NUMBER = "card_number"


type Action = Literal["block", "redact"]


class GuardPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    private_key: Action = "block"
    cloud_access_key: Action = "block"
    jwt: Action = "block"
    bearer_token: Action = "block"
    connection_string: Action = "block"
    high_entropy_assignment: Action = "block"
    email: Action = "redact"
    card_number: Action = "redact"

    def blocks(self, finding: Finding) -> bool:
        return bool(getattr(self, finding.value) == "block")


_PATTERNS = {
    Finding.PRIVATE_KEY: re.compile(
        r"-----BEGIN ((?:[A-Z0-9]+ )*PRIVATE KEY)-----.*?(?:-----END \1-----|\Z)",
        re.DOTALL,
    ),
    Finding.CLOUD_ACCESS_KEY: re.compile(
        r"\b(?:(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{35})(?![\w-])"
    ),
    Finding.JWT: re.compile(r"(?<![\w-])eyJ[\w-]+\.[\w-]+\.[\w-]+(?![\w-])", re.ASCII),
    Finding.BEARER_TOKEN: re.compile(
        r"\bBearer[ \t]+[A-Za-z0-9._~+/-]{8,}=*", re.IGNORECASE
    ),
    Finding.CONNECTION_STRING: re.compile(
        r"""\b[a-z][a-z0-9+.-]*://[^:\s/@]+:[^\s/@]+@[^\s"'<>]+"""
        r"""|(?:^|[;\n])[ \t]*(?:pwd|password)[ \t]*=[ \t]*"""
        r"""(?:\{(?:[^}]|}})*\}|"[^"\n]+"|'[^'\n]+'|[^;\r\n]+)""",
        re.IGNORECASE,
    ),
    Finding.HIGH_ENTROPY_ASSIGNMENT: re.compile(
        r"""(?<![\w-])[a-zA-Z_][\w.-]*(?:["']?[ \t]*=|["'][ \t]*:|[ \t]*:[ \t]+)"""
        r"""[ \t]*["']?(?P<value>[A-Za-z0-9_+./~!@$%^&*?=|-]{16,})"""
    ),
    Finding.EMAIL: re.compile(
        r"[\w.!#$%&'*+/=?^_~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,63}\b",
        re.IGNORECASE,
    ),
    Finding.CARD_NUMBER: re.compile(
        r"(?<![0-9])(?<![0-9][ -])(?:[0-9][ -]?){12,18}[0-9](?![ -]?[0-9])"
    ),
}


def luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19 and digits.isascii() and digits.isdigit()):
        return False
    total = 0
    for index, char in enumerate(reversed(digits)):
        digit = int(char)
        if index % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _entropy(value: str) -> float:
    return -sum(
        (count / len(value)) * math.log2(count / len(value))
        for count in Counter(value).values()
    )


@dataclass(frozen=True)
class _Match:
    start: int
    end: int
    finding: Finding


@dataclass
class Scan:
    text: str
    findings: Counter[Finding]
    blocked: set[Finding]


def scan(text: str, policy: GuardPolicy) -> Scan:
    matches: list[_Match] = []
    for finding, pattern in _PATTERNS.items():
        for match in pattern.finditer(text):
            group = 0
            if finding is Finding.CARD_NUMBER and not luhn_valid(
                match[0].replace(" ", "").replace("-", "")
            ):
                continue
            if finding is Finding.HIGH_ENTROPY_ASSIGNMENT:
                value = match["value"]
                if (
                    _PATTERNS[Finding.EMAIL].fullmatch(value.rstrip("."))
                    or _entropy(value) < 3.5
                ):
                    continue
                group = 1
            matches.append(_Match(*match.span(group), finding))

    counts = Counter(match.finding for match in matches)
    blocked = {finding for finding in counts if policy.blocks(finding)}
    if blocked or not matches:
        return Scan(text, counts, blocked)

    redactions: list[_Match] = []
    for match_span in sorted(matches, key=lambda item: (item.start, -item.end)):
        if redactions and match_span.start < redactions[-1].end:
            previous = redactions[-1]
            redactions[-1] = _Match(
                previous.start, max(previous.end, match_span.end), previous.finding
            )
        else:
            redactions.append(match_span)

    parts: list[str] = []
    cursor = 0
    for match_span in redactions:
        parts.extend(
            (text[cursor : match_span.start], f"[REDACTED:{match_span.finding}]")
        )
        cursor = match_span.end
    parts.append(text[cursor:])
    return Scan("".join(parts), counts, blocked)
