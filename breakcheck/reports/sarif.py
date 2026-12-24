"""SARIF 2.1.0 report (the format GitHub code scanning reads)."""

from __future__ import annotations

import json

from .. import __version__
from ..check import CheckResult
from ..rules import BREAKING, RULES, WARNING

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
_LEVELS = {BREAKING: "error", WARNING: "warning"}


def _uri(path: str) -> str:
    from urllib.parse import quote

    return quote(path.replace("\\", "/"), safe="/")


def render_sarif(result: CheckResult, show_additions: bool = False) -> str:
    findings = [f for f in result.findings if show_additions or f.level in _LEVELS]
    used = sorted({f.rule for f in findings})
    index = {rule: i for i, rule in enumerate(used)}
    rules = [
        {
            "id": rule,
            "name": "".join(part.title() for part in RULES[rule].slug.split("-")),
            "shortDescription": {"text": RULES[rule].title},
            "fullDescription": {"text": f"{RULES[rule].title}. {RULES[rule].why}"},
            "defaultConfiguration": {"level": _LEVELS.get(RULES[rule].level, "note")},
            "properties": {"level": RULES[rule].level, "slug": RULES[rule].slug},
        }
        for rule in used
    ]
    results = []
    for f in findings:
        item = {
            "ruleId": f.rule,
            "ruleIndex": index[f.rule],
            "level": _LEVELS.get(f.level, "note"),
            "message": {"text": f"{f.symbol}: {f.message}"},
            "partialFingerprints": {"breakcheck/v1": f.fingerprint},
            "properties": {"symbol": f.symbol, "old": f.old, "new": f.new, "aliases": f.aliases},
        }
        location: dict = {"logicalLocations": [{"fullyQualifiedName": f.symbol}]}
        if f.file:
            physical: dict = {"artifactLocation": {"uri": _uri(f.file)}}
            if f.line > 0:
                physical["region"] = {"startLine": f.line}
            location["physicalLocation"] = physical
        item["locations"] = [location]
        results.append(item)
    verdict = result.verdict
    doc = {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "breakcheck",
                        "version": __version__,
                        "informationUri": "https://github.com/IamSaketKukatkar/breakcheck",
                        "rules": rules,
                    }
                },
                "results": results,
                "properties": {
                    "oldVersion": result.old.version,
                    "newVersion": result.new.version,
                    "semverVerdict": verdict.status,
                    "semverReason": verdict.reason,
                },
            }
        ],
    }
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
