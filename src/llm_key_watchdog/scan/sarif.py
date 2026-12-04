"""SARIF 2.1.0 output for GitHub code scanning."""

from __future__ import annotations

import json
from typing import Any

from llm_key_watchdog import __version__
from llm_key_watchdog.scan.patterns import RULES
from llm_key_watchdog.scan.scanner import Finding


def render_sarif(findings: list[Finding]) -> str:
    rules: list[dict[str, Any]] = [
        {
            "id": rule.rule_id,
            "shortDescription": {"text": rule.description},
            "help": {"text": rule.description},
            "properties": {"provider": rule.provider, "tags": ["secret", rule.provider]},
        }
        for rule in RULES
    ]
    rules.append(
        {
            "id": "mistral-studio-key",
            "shortDescription": {"text": "Possible Mistral key (context, length, and entropy; no public prefix)"},
            "help": {
                "text": (
                    "Mistral does not document a key prefix. "
                    "This rule only matches a 32 character token near the word mistral."
                )
            },
            "properties": {"provider": "mistral", "tags": ["secret", "mistral"]},
        }
    )
    results: list[dict[str, Any]] = []
    for finding in findings:
        uri = finding.path.replace("\\", "/")
        results.append(
            {
                "ruleId": finding.rule_id,
                "level": "error",
                "message": {"text": finding.message},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": uri},
                            "region": {
                                "startLine": finding.line,
                                "startColumn": finding.column,
                            },
                        }
                    }
                ],
            }
        )
    document: dict[str, Any] = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "llm-key-watchdog",
                        "version": __version__,
                        "informationUri": "https://github.com/zkalinin41-png/llm-key-watchdog",
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(document, indent=2) + "\n"
