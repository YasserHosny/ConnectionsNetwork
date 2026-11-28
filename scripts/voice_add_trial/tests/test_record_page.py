"""Static checks on record.html (no browser): self-contained, and its bundle matches bundle.py."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.voice_add_trial.bundle import load_bundle
from scripts.voice_add_trial.cases import CASES_PATH, load_cases

TRIAL = Path(__file__).parents[1]
HTML = (TRIAL / "record.html").read_text(encoding="utf-8")


def test_record_page_has_no_external_resources() -> None:
    assert not re.search(r"""(src|href|action)\s*=\s*["']?(https?:)?//""", HTML)
    assert not re.search(r"@import|url\(\s*[\"']?(https?:)?//", HTML)
    assert not re.search(r"\b(WebSocket|XMLHttpRequest|sendBeacon|EventSource)\b", HTML)
    # The only fetch is the page's own cases file.
    assert re.findall(r"fetch\(([^)]*)\)", HTML) == ['"out/cases.json"']


def test_record_page_keeps_recordings_in_memory_only() -> None:
    assert not re.search(r"localStorage|sessionStorage|indexedDB|caches\.", HTML)


def test_record_page_bundle_keys_match_the_loader() -> None:
    for key in ("version: 1", "cases:", "id:", "transcript:", "audio:", "mime:", "data_b64:"):
        assert key in HTML, key


def test_record_page_uses_the_spoken_setup_the_trial_needs() -> None:
    assert 'dir="auto"' in HTML
    assert 'lang="ar"' in HTML and 'dir="rtl"' in HTML
    assert "ar-EG" in HTML
    assert "audio/webm;codecs=opus" in HTML and "audio/mp4" in HTML
    assert "continuous = true" in HTML and "interimResults = true" in HTML
    assert "getUserMedia" in HTML and "getTracks()" in HTML
    assert "bundle.json" in HTML


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_record_page_builds_a_bundle_the_loader_accepts(tmp_path: Path) -> None:
    """Run the page's own buildBundle (extracted from the script) and load the result."""
    script = re.search(r"<script>(.*?)</script>", HTML, re.S)
    assert script is not None
    ids = [c.id for c in load_cases(CASES_PATH).cases]
    harness = (
        script.group(1).split("/* BUNDLE-BEGIN */")[1].split("/* BUNDLE-END */")[0]
        + f"\nconst ids = {json.dumps(ids)};\n"
        "const takes = new Map([[ids[0], {transcript: 'مرحبا', "
        "audio: {mime: 'audio/webm', data_b64: 'AAEC'}}], "
        "[ids[1], {transcript: null, audio: {mime: 'audio/webm', data_b64: 'AAEC'}}]]);\n"
        "process.stdout.write(JSON.stringify(buildBundle(ids, takes)));\n"
    )
    out = subprocess.run(["node", "-e", harness], capture_output=True, check=True).stdout
    path = tmp_path / "bundle.json"
    path.write_bytes(out)
    doc = json.loads(out)
    assert doc["version"] == 1
    assert [c["id"] for c in doc["cases"]] == ids
    assert doc["cases"][2] == {"id": ids[2], "transcript": None, "audio": None}
    items = load_bundle(path)
    assert items[ids[0]].transcript == "مرحبا" and items[ids[0]].audio is not None
    assert items[ids[1]].transcript is None and items[ids[1]].audio is not None
    assert items[ids[2]].audio is None


def test_record_page_does_not_claim_nothing_leaves_the_machine() -> None:
    assert "لا يخرج" not in HTML
    assert not re.search(r"nothing leaves", HTML, re.I)
    # It says where the audio does go: Chrome streams it to Google while recording.
    assert "Google" in HTML


def test_record_page_redo_keeps_the_old_take_until_the_new_one_is_saved() -> None:
    redo = re.search(r"function redo\(\) \{(.*?)\n  \}", HTML, re.S)
    assert redo is not None
    assert "dropTake" not in redo.group(1)


def test_readme_does_not_claim_nothing_leaves_the_machine() -> None:
    readme = (TRIAL / "README.md").read_text(encoding="utf-8")
    assert "sends nothing over the network" not in readme
    for who in ("Google", "Anthropic", "OpenAI"):
        assert who in readme
    # The gateway must not inherit the raw trial key.
    assert "env -u AG_TRIAL_KEY" in readme


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_a_redo_whose_speech_fails_keeps_the_previous_transcript() -> None:
    """Run the page's own mergeTake (extracted from the script) on the three take shapes."""
    script = re.search(r"<script>(.*?)</script>", HTML, re.S)
    assert script is not None
    block = script.group(1).split("/* TAKE-BEGIN */")[1].split("/* TAKE-END */")[0]
    harness = block + (
        "\nconst audio = (tag) => ({mime: 'audio/webm', data_b64: tag});\n"
        "const old = {transcript: 'مرحبا', audio: audio('old'), url: 'blob:old'};\n"
        "const out = [\n"
        "  mergeTake(old, {transcript: null, audio: audio('new'), url: 'blob:new'}),\n"
        "  mergeTake(old, {transcript: 'أهلا', audio: audio('new'), url: 'blob:new'}),\n"
        "  mergeTake(undefined, {transcript: null, audio: audio('new'), url: 'blob:new'}),\n"
        "];\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    out = subprocess.run(["node", "-e", harness], capture_output=True, check=True).stdout
    failed, heard, first = json.loads(out)
    # Recognition failed on the redo: the old transcript stays, the new audio replaces the old.
    assert failed["transcript"] == "مرحبا" and failed["audio"]["data_b64"] == "new"
    assert failed["keptTranscript"] is True
    assert heard["transcript"] == "أهلا" and heard["keptTranscript"] is False
    assert first["transcript"] is None and first["keptTranscript"] is False


def test_record_page_stop_uses_merge_take() -> None:
    stop = re.search(r"async function stop\(\) \{(.*?)\n  \}", HTML, re.S)
    assert stop is not None and "mergeTake(" in stop.group(1)
