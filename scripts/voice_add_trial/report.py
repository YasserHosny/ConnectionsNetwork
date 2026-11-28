"""The trial report (spec 9, step 5). A placeholder: Task 8 replaces it with the real tables and
the pick. Its signature, `write(results, out_dir) -> Path`, stays.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def write(results: dict[str, Any], out_dir: Path) -> Path:
    """Write `out_dir/report.md` for a results.json document and return its path."""
    lines = ["# Voice-add trial report (placeholder)", ""]
    if results.get("incomplete"):
        lines += ["**Incomplete**: the run stopped before every call was made.", ""]
    lines += [
        f"- extraction calls: {len(results.get('extraction', []))}",
        f"- speech calls: {len(results.get('speech', []))}",
        f"- prompt: {results.get('prompt_sha256', '?')}",
        "",
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
