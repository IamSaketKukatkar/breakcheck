"""Machine-readable JSON report."""

from __future__ import annotations

import json

from ..check import CheckResult


def render_json(result: CheckResult, show_additions: bool = True) -> str:
    data = result.to_dict()
    if not show_additions:
        data["findings"] = [f for f in data["findings"] if f["level"] != "minor"]
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
