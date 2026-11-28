"""The recording bundle (`bundle.json`) and its loader."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from scripts.voice_add_trial.bundle import BundleAudio, BundleError, load_bundle

AUDIO = b"\x1aE\xdf\xa3 not really webm"
AUDIO_B64 = base64.b64encode(AUDIO).decode("ascii")


def write(tmp_path: Path, doc: object) -> Path:
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def item(case_id: str, transcript: str | None = "ضيف كريم", audio: bool = True) -> dict:
    return {
        "id": case_id,
        "transcript": transcript,
        "audio": {"mime": "audio/webm;codecs=opus", "data_b64": AUDIO_B64} if audio else None,
    }


def test_a_bundle_loads_by_case_id(tmp_path: Path) -> None:
    path = write(tmp_path, {"version": 1, "cases": [item("1"), item("2", None, audio=False)]})
    got = load_bundle(path)
    assert set(got) == {"1", "2"}
    assert got["1"].transcript == "ضيف كريم"
    assert got["1"].audio == BundleAudio(mime="audio/webm;codecs=opus", data=AUDIO)
    assert got["2"].transcript is None and got["2"].audio is None


def test_ids_missing_from_the_bundle_are_absent(tmp_path: Path) -> None:
    got = load_bundle(write(tmp_path, {"version": 1, "cases": [item("3")]}))
    assert "1" not in got and "3" in got


def test_a_blank_transcript_counts_as_missing(tmp_path: Path) -> None:
    got = load_bundle(write(tmp_path, {"version": 1, "cases": [item("1", "   ")]}))
    assert got["1"].transcript is None


def test_bundle_rejects_unknown_case_id_and_bad_base64(tmp_path: Path) -> None:
    with pytest.raises(BundleError, match="99"):
        load_bundle(write(tmp_path, {"version": 1, "cases": [item("99")]}))
    bad = item("1") | {"audio": {"mime": "audio/webm", "data_b64": "not base64!!"}}
    with pytest.raises(BundleError, match="base64"):
        load_bundle(write(tmp_path, {"version": 1, "cases": [bad]}))


@pytest.mark.parametrize(
    "doc",
    [
        {"version": 2, "cases": []},
        {"cases": []},
        {"version": 1, "cases": [item("1"), item("1")]},
        {"version": 1, "cases": [item("1") | {"extra": 1}]},
        {"version": 1, "cases": [item("1") | {"audio": {"mime": "", "data_b64": AUDIO_B64}}]},
        {"version": 1, "cases": [item("1") | {"audio": {"mime": "audio/webm", "data_b64": ""}}]},
        [],
    ],
    ids=["version", "no-version", "duplicate", "extra-key", "no-mime", "empty-audio", "not-object"],
)
def test_bundle_rejects_malformed_documents(tmp_path: Path, doc: object) -> None:
    with pytest.raises(BundleError):
        load_bundle(write(tmp_path, doc))


def test_bundle_rejects_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "bundle.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(BundleError):
        load_bundle(path)


def test_the_case_ids_can_be_given(tmp_path: Path) -> None:
    path = write(tmp_path, {"version": 1, "cases": [item("a")]})
    assert set(load_bundle(path, case_ids={"a"})) == {"a"}
    with pytest.raises(BundleError):
        load_bundle(path)
