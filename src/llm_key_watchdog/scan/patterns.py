"""Key patterns.

Prefixes that come from provider docs are matched directly. Mistral's own docs
do not publish a prefix or a length, so that rule is context-gated and will
miss keys that are not next to a Mistral assignment. Known documentation
examples are built at runtime so this file does not contain a contiguous
example secret.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    rule_id: str
    provider: str
    description: str
    pattern: re.Pattern[str]
    secret_group: int = 0


def _compile(expression: str) -> re.Pattern[str]:
    return re.compile(expression)


RULES: tuple[Rule, ...] = (
    Rule(
        "openai-project-key",
        "openai",
        "OpenAI project API key (sk-proj-)",
        _compile(r"(?<![A-Za-z0-9_-])sk-proj-[A-Za-z0-9_-]{48,}(?![A-Za-z0-9_-])"),
    ),
    Rule(
        "openai-admin-key",
        "openai",
        "OpenAI admin API key (sk-admin-)",
        _compile(r"(?<![A-Za-z0-9_-])sk-admin-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
    ),
    Rule(
        "openai-service-account-key",
        "openai",
        "OpenAI service account API key (sk-svcacct-)",
        _compile(r"(?<![A-Za-z0-9_-])sk-svcacct-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
    ),
    Rule(
        "openai-legacy-key",
        "openai",
        "Legacy OpenAI API key containing the T3BlbkFJ marker",
        _compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9]{20}T3BlbkFJ[A-Za-z0-9]{20}(?![A-Za-z0-9])"),
    ),
    Rule(
        "anthropic-api-key",
        "anthropic",
        "Anthropic API key (sk-ant-api..-)",
        _compile(r"(?<![A-Za-z0-9_-])sk-ant-api\d{2}-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
    ),
    Rule(
        "anthropic-admin-key",
        "anthropic",
        "Anthropic admin API key (sk-ant-admin..-)",
        _compile(r"(?<![A-Za-z0-9_-])sk-ant-admin\d{2}-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
    ),
    Rule(
        "aws-access-key-id",
        "aws",
        "AWS access key id (AKIA long-term or ASIA temporary)",
        _compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])"),
    ),
    Rule(
        "aws-secret-access-key",
        "aws",
        "AWS secret access key assigned next to an aws_secret name",
        _compile(
            r"(?i)(?:aws_secret_access_key|aws_secret_key)\s*[=:]\s*['\"]?"
            r"([A-Za-z0-9/+=]{40})(?![A-Za-z0-9/+=])"
        ),
        secret_group=1,
    ),
    Rule(
        "google-api-key",
        "google",
        "Google API key (AIza prefix, 39 characters)",
        _compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])"),
    ),
    Rule(
        "openrouter-api-key",
        "openrouter",
        "OpenRouter API key (sk-or-v1- and 64 hex characters)",
        _compile(r"(?<![A-Za-z0-9_-])sk-or-v1-[0-9a-f]{64}(?![0-9a-f])"),
    ),
)

_MISTRAL_CONTEXT = re.compile(r"(?i)mistral")
_MISTRAL_TOKEN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{32})(?![A-Za-z0-9])")

_PLACEHOLDER_WORDS = (
    "example",
    "placeholder",
    "changeme",
    "redacted",
    "dummy",
    "yourkey",
    "xxxx",
    "todo",
    "fakekey",
)

# Documentation examples, split so this source file has no contiguous secret.
_DENY = {
    "AKIA" + "IOSFODNN7EXAMPLE",
    "ASIA" + "IOSFODNN7EXAMPLE",
    "AIza" + "SyDaGmWKa4JsXZ-HjGw7ISLn_3namBGewQe",
    "wJalr" + "XUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
}


def shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for char in value:
        counts[char] = counts.get(char, 0) + 1
    length = len(value)
    return -sum((count / length) * math.log2(count / length) for count in counts.values())


def is_plausible(secret: str, *, min_entropy: float, min_unique: int = 8) -> bool:
    if secret in _DENY:
        return False
    lowered = secret.lower()
    if any(word in lowered for word in _PLACEHOLDER_WORDS):
        return False
    if len(set(secret)) < min_unique:
        return False
    return shannon_entropy(secret) >= min_entropy


def find_in_line(line: str, *, min_entropy: float) -> list[tuple[Rule, str, int]]:
    found: list[tuple[Rule, str, int]] = []
    for rule in RULES:
        minimum_unique = 6 if rule.rule_id == "aws-access-key-id" else 8
        for match in rule.pattern.finditer(line):
            secret = match.group(rule.secret_group)
            if not is_plausible(secret, min_entropy=min_entropy, min_unique=minimum_unique):
                continue
            found.append((rule, secret, match.start(rule.secret_group) + 1))
    if _MISTRAL_CONTEXT.search(line):
        for match in _MISTRAL_TOKEN.finditer(line):
            secret = match.group(1)
            if not is_plausible(secret, min_entropy=max(min_entropy, 3.4), min_unique=10):
                continue
            found.append((_mistral_rule(), secret, match.start(1) + 1))
    return found


def _mistral_rule() -> Rule:
    return Rule(
        "mistral-studio-key",
        "mistral",
        "Possible Mistral key (no public prefix; context, length, and entropy only)",
        _MISTRAL_TOKEN,
        secret_group=1,
    )
