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


# A fake browser for the whole page script: DOM stubs, a microphone whose tracks remember being
# stopped, a MediaRecorder and a SpeechRecognition that can be told to throw. No real microphone.
PAGE_PRELUDE = r"""
const els = {};
function stub(id) {
  return {
    id: id, hidden: false, disabled: false, textContent: "", className: "", src: "", max: 0,
    value: 0, dir: "", href: "", download: "", handlers: {},
    addEventListener(type, fn) { this.handlers[type] = fn; },
    appendChild(child) { return child; }, removeAttribute(name) { this[name] = ""; },
    focus() {}, click() {}, remove() {},
  };
}
const document = {
  getElementById(id) { return els[id] || (els[id] = stub(id)); },
  createElement(tag) { return stub(tag); },
  createTextNode(text) { return { text: text }; },
  body: { appendChild(child) { return child; } },
};
const realSetTimeout = setTimeout;
globalThis.setTimeout = function (fn, ms) {
  const timer = realSetTimeout(fn, ms);
  if (ms >= 1000 && timer.unref) timer.unref();  // the page's grace and revoke timers
  return timer;
};
const tracks = [];
const failures = { recorderStart: false, recognitionStart: false, recognitionNew: false };
class FakeRecognition {
  constructor() { if (failures.recognitionNew) throw new Error("SecurityError"); }
  start() { if (failures.recognitionStart) throw new Error("InvalidStateError"); }
  stop() {
    const r = [{ transcript: "مرحبا" }];
    r.isFinal = true;
    if (this.onresult) this.onresult({ resultIndex: 0, results: [r] });
    realSetTimeout(() => this.onend && this.onend(), 0);
  }
}
class FakeRecorder {
  constructor(stream, opts) { this.mimeType = (opts && opts.mimeType) || "audio/webm"; }
  static isTypeSupported(mime) { return mime.startsWith("audio/webm"); }
  start() { if (failures.recorderStart) throw new Error("NotSupportedError"); }
  stop() {
    realSetTimeout(() => {
      this.ondataavailable({ data: new Blob(["abc"]) });
      this.onstop();
    }, 0);
  }
}
globalThis.MediaRecorder = FakeRecorder;
globalThis.FileReader = class {
  readAsDataURL(blob) {
    realSetTimeout(() => { this.result = "data:audio/webm;base64,AAEC"; this.onload(); }, 0);
  }
};
const created = [];
const toUrl = (b) => { created.push(b); return "blob:" + created.length; };
Object.defineProperty(URL, "createObjectURL", { value: toUrl });
Object.defineProperty(URL, "revokeObjectURL", { value: () => {} });
const window = { SpeechRecognition: FakeRecognition, addEventListener() {} };
Object.defineProperty(globalThis, "navigator", { configurable: true, value: {
  mediaDevices: { getUserMedia: async () => {
    const track = { stopped: false, stop() { this.stopped = true; } };
    tracks.push(track);
    return { getTracks: () => [track] };
  } },
} });
Object.defineProperty(globalThis, "fetch", { configurable: true, value: async () => ({
  ok: true, json: async () => [{ id: "1", say: "ضيف كريم." }, { id: "2", say: "ضيف منى." }],
}) });
"""

PAGE_SCENARIO = r"""
const errors = [];
async function click(id) {
  try { await els[id].handlers.click(); } catch (e) { errors.push(String(e)); }
}
const settle = () => new Promise((r) => realSetTimeout(r, 20));
const open = () => tracks.filter((t) => !t.stopped).length;
const controls = () => ({
  record: !els.record.disabled && !els.record.hidden, redo: !els.redo.disabled,
  save: !els.save.disabled, back: !els.back.disabled, next: !els.next.disabled,
  notice: els.notice.hidden ? "" : els.notice.textContent,
});
(async () => {
  await settle();
  await click("record"); await click("stop"); await settle();  // a good take for case 1
  const out = { first: controls() };
  await click("next");
  failures.recorderStart = true;
  await click("record"); await settle();
  out.recorderFailed = { ...controls(), tracksOpen: open() };
  failures.recorderStart = false;
  failures.recognitionNew = true;
  await click("record"); await settle();
  out.recognitionNewFailed = { recording: !els.stop.hidden, tracksOpen: open() };
  await click("stop"); await settle();
  out.afterAudioOnlyTake = { ...controls(), tracksOpen: open() };
  failures.recognitionNew = false;
  failures.recognitionStart = true;
  await click("redo"); await settle();
  out.recognitionStartFailed = { recording: !els.stop.hidden };
  await click("stop"); await settle();
  await click("back");
  out.backOnCase1 = controls();
  await click("save");
  const saved = created.filter((b) => b.type === "application/json");
  out.bundle = saved.length ? JSON.parse(await saved[saved.length - 1].text()) : null;
  out.errors = errors;
  process.stdout.write(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_a_recorder_or_recognition_that_fails_to_start_leaves_the_page_usable() -> None:
    """Run the whole page script against a fake browser whose start() calls throw."""
    script = re.search(r"<script>(.*?)</script>", HTML, re.S)
    assert script is not None
    harness = PAGE_PRELUDE + script.group(1) + PAGE_SCENARIO
    done = subprocess.run(["node", "-e", harness], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout)
    assert out["errors"] == []
    assert out["first"]["redo"] and out["first"]["save"]
    # recorder.start() threw: the microphone is released, the page is idle and says why.
    failed = out["recorderFailed"]
    assert failed["tracksOpen"] == 0
    assert failed["record"] and failed["save"] and failed["back"]
    assert "start" in failed["notice"].lower()
    # Speech recognition failing to start does not stop the audio: the take is kept, no text.
    assert out["recognitionNewFailed"]["recording"] is True
    assert out["afterAudioOnlyTake"]["tracksOpen"] == 0 and out["afterAudioOnlyTake"]["redo"]
    assert out["recognitionStartFailed"]["recording"] is True
    # The earlier take survived it all, and saving still works.
    assert out["backOnCase1"]["redo"] and out["backOnCase1"]["save"]
    one, two = out["bundle"]["cases"]
    assert one["transcript"] == "مرحبا" and one["audio"] is not None
    assert two["transcript"] is None and two["audio"] is not None
