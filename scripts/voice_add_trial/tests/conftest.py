"""Shared fixtures for the trial's tests: the committed cases and a writer for broken ones."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from scripts.voice_add_trial.cases import CASES_PATH, TrialCases, load_cases

VOCAB_YAML = {
    "skills": [{"label": "Backend", "category": "technical"}],
    "industries": [],
}


@pytest.fixture(scope="session")
def committed() -> TrialCases:
    return load_cases(CASES_PATH)


@pytest.fixture
def write_cases(tmp_path: Path) -> Callable[[list[dict[str, object]]], Path]:
    """Write a cases file with the given cases and a one-skill vocabulary; return its path."""

    def write(cases: list[dict[str, object]]) -> Path:
        path = tmp_path / "cases.yaml"
        doc = {"vocabulary": VOCAB_YAML, "cases": cases}
        path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
        return path

    return write
