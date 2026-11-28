# Voice Add Trial Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the model trial (spec Part C). The owner records the trial sentences once. A runner
then grades every Claude model × effort on those recordings, and each speech provider, through the
gateway, and writes a report that picks the cheapest setup that works.

**Architecture:**
- The voice-add **prompt contract** lives in `apps/api`, so the trial tests exactly what production
  will send. That contract is the field tiers, the system prompt, the context builder, the output
  schema and the output parser, in `connections_api/modules/assistant/`. Part B reuses it as is.
- The trial lives in `scripts/voice_add_trial/` and runs from `apps/api`'s project
  (`uv run --project apps/api`):
  - a static recording page;
  - a YAML case file;
  - a grader;
  - a runner that calls a **local** gateway over HTTP;
  - a report writer.
- One small gateway change lets the trial pick `effort` per request.

**Tech Stack:**
- Python 3.12, pydantic v2, httpx and PyYAML (a dev dependency of `apps/api`).
- Plain HTML and JS for the recording page, using the Web Speech API and MediaRecorder.
- The gateway from `docs/superpowers/plans/2026-11-27-assistant-gateway.md`.

**Spec:** `docs/superpowers/specs/2026-11-27-voice-assistant-design.md`, sections 8.3, 8.4 and 9
(Part C), and the trial cases table.

**Branch:** `feat/voice-add-trial`, stacked on `feat/assistant-gateway`
([PR #15](https://github.com/YasserHosny/ConnectionsNetwork/pull/15)). Rebase onto `main` once #15
merges.

## Global Constraints

**Imports and models**
- `apps/api` never imports `assistant_gateway`, and the gateway never imports `connections_api`.
  The trial talks to the gateway over HTTP only.
- Trial modules import each other as `scripts.voice_add_trial.<module>`. They run from the repo
  root with `uv run --project apps/api python -m scripts.voice_add_trial.<module>`. `scripts/`
  stays a namespace package with no `__init__.py`.
- Model ids are exact strings only: `claude-haiku-4-5`, `claude-sonnet-5-5`, `claude-opus-5-5`.

**The default trial matrix**

| Model | Effort |
|---|---|
| `claude-haiku-4-5` | none (not supported) |
| `claude-sonnet-5-5` | `low` |
| `claude-sonnet-5-5` | `medium` |
| `claude-opus-5-5` | `low` |

**Connecting to the gateway**
- App `connections-trial`, use case `eval`, `end_user_id` `"trial"`.
- Gateway URL defaults to `http://127.0.0.1:8100`.
- The app key comes from env `AG_TRIAL_KEY` only. It is never a CLI argument and is never printed.

**Spending money**
- No test may call a real provider or a real gateway. Tests use `httpx.MockTransport`.
- The runner spends money only with `--yes`. Without it, it prints the planned call count and the
  worst-case cost, then exits 0.

**Privacy**
- Recordings and run output stay on the owner's machine. `scripts/voice_add_trial/recordings/` and
  `scripts/voice_add_trial/out/` are gitignored.

**Prompt and output contract**
- The output schema is limited to what structured outputs supports:
  - every object has `additionalProperties: false`;
  - no `minLength`, `maxLength`, `minimum`, `maximum` or `multipleOf`;
  - no recursion.
- Form field names are the web form's names (`apps/web/src/app/features/people/person-form.model.ts:45-63`):
  - `nameAr`, `nameLatin`, `strength`, `connectionNote`
  - `headline`, `organization`, `profession`, `seniority`, `availableFor`
  - `city`, `country`, `adminNotes`
  - `skills` (each `{label, category, level}`), `industries`
  - `socialLinks` (each `{kind, url}`), `contacts` (each `{kind, value}`)
  - `connectTo` is never sent to the model. Only `connectedToAdmin: bool` is.
- Enum values are copied from `apps/api/src/connections_api/modules/people/schemas.py` (`Strength`,
  `SkillLevel`, `SkillCategory`, `Seniority`, `AvailableFor`, `SocialLinkKind`, `ContactKind`).
  Import the enums; never retype their values.
- Text limits are those of `people/schemas.py`:
  - `ShortText` up to 200 characters;
  - `LongText` up to 4000;
  - `Label` 1–100.
- The system prompt is one constant with no per-request bytes (it is cached). Vocabulary, form and
  `declined` go in `context`.

**Grading and picking**
- Arabic normalisation in grading mirrors SQL `public.normalize_text`
  (`supabase/migrations/20261119000001_extensions_and_normalize.sql:40-51`).
- Pick rule (spec 9.6): the cheapest model and effort with `invented = 0`, `overwritten = 0` and
  field accuracy ≥ 90% on **browser** transcripts. If nothing passes on browser transcripts but
  something passes on written text, the report says to try server speech.

## Review Focus

1. **A case has no browser transcript.** For example, recognition failed or the owner skipped it.
   The runner grades it on written text only, lists it as `missing transcript`, and never crashes.
   Test in Task 7.
2. **The gateway answers `429 budget_exhausted` partway through a run.** The runner stops making
   calls, writes `results.json` and `report.md` from what finished, and the report says
   **Incomplete**. Test in Task 7.
3. **The model returns an unknown field, a bad enum value or an over-long string.** `parse_draft`
   drops it and records it in `dropped`. The grader scores the remaining changes. Test in Task 4.
4. **Spelling variants.** "احمد" against "أحمد", "عيادة" against "عياده", and different letter
   case all grade as equal. Test in Task 6.
5. **Phone formats.** "+201012345678", "00201012345678" and "01012345678" grade as the same
   number. Test in Task 6.

---

## File Structure

```
apps/assistant-gateway/src/assistant_gateway/routes/llm.py   # modify: per-request effort
apps/api/src/connections_api/modules/assistant/
  __init__.py
  text.py        # normalize_text mirror
  fields.py      # FormState model, tiers, connectedToAdmin
  prompt.py      # SYSTEM_PROMPT, build_context, build_messages, OUTPUT_SCHEMA
  contract.py    # parse_draft → Draft (validated changes, reply, declined, new skills, dropped)
apps/api/tests/unit/test_assistant_{text,fields,prompt,contract}.py
apps/api/tests/integration/test_assistant_text_parity.py
scripts/voice_add_trial/
  README.md          # owner steps: record, run, read, decide
  record.html        # recording page (Web Speech + MediaRecorder → bundle download)
  cases.yaml         # the 17 cases + vocabulary, from the spec table
  cases.py           # load + validate cases.yaml, materialise start states
  bundle.py          # load + validate the recording bundle
  grade.py           # per-turn grading, CER
  gateway.py         # HTTP client for /v1/llm/messages, /v1/speech/transcribe, /v1/usage
  run.py             # CLI: plan, gate on --yes, run matrix, write results.json
  report.py          # results.json → report.md + pick
  tests/             # unit tests (MockTransport fake gateway)
```

---

### Task 1: Gateway honours a per-request `effort` for per-request use cases

**Files:**
- Modify:
  - `apps/assistant-gateway/src/assistant_gateway/routes/llm.py` (`LlmRequest`, model and effort
    resolution)
  - `apps/assistant-gateway/src/assistant_gateway/providers/anthropic_llm.py`, only if effort is not
    already passed through unchanged
- Test:
  - `apps/assistant-gateway/tests/integration/test_llm_api.py`
  - `apps/assistant-gateway/tests/unit/test_llm_validation.py`

**Interfaces:**
- Produces: `LlmRequest.effort: Literal["low","medium","high","xhigh","max"] | None = None`.
  - It is honoured only when the use case's `model` is `per-request`.
  - For a fixed-model use case it is ignored, the same way `model` is (spec 6.2).
  - The value reaches `LlmProvider.complete(effort=...)`, where the adapter still drops it for
    models outside `EFFORT_MODELS`.

- [ ] **Step 1: Write the failing tests**

```python
def test_per_request_effort_reaches_the_provider(client):  # use case eval (per-request)
    post_llm(client, fake, model="claude-sonnet-5-5", effort="medium")
    assert fake.calls[-1]["effort"] == "medium"

def test_effort_is_ignored_for_a_fixed_model_use_case(client):  # person_add (fixed, effort from config)
    post_llm(client, fake, use_case="person_add", effort="max")
    assert fake.calls[-1]["effort"] == CONFIGURED_EFFORT

def test_unknown_effort_is_422(client): ...  # effort="huge" → 422 envelope
```

- [ ] **Step 2: Run them and see them fail**

Run: `TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:54339/postgres uv run --project apps/assistant-gateway pytest apps/assistant-gateway/tests -k effort -q`

Expected: FAIL.

- [ ] **Step 3: Implement**

Resolve the effort next to the model resolution in `routes/llm.py`:
- per-request use case: `body.effort`;
- fixed use case: `case.effort`.

- [ ] **Step 4: Run the full gateway suite and ruff**

Expected: PASS.

- [ ] **Step 5: Commit**

`git commit -m "feat(gateway): per-request effort for per-request use cases"`

---

### Task 2: Assistant text normalisation and the form model

**Files:**
- Create:
  - `apps/api/src/connections_api/modules/assistant/{__init__,text,fields}.py`
  - `apps/api/tests/unit/test_assistant_text.py`
  - `apps/api/tests/unit/test_assistant_fields.py`
  - `apps/api/tests/integration/test_assistant_text_parity.py`

**Interfaces:**
- Produces:
  - `text.normalize(t: str) -> str`. It is the exact Python twin of SQL `normalize_text`:
    1. `lower()`;
    2. translate `أإآٱةىؤئ` to `ااااهيوي`;
    3. remove U+064B–U+0652 and U+0640;
    4. collapse runs of ` \t\n\r\f\v ` to one space;
    5. trim spaces.
  - `fields.FormState`, a pydantic model with the camelCase fields from Global Constraints.
    - Every text field defaults to `""`, enum fields to `None`, and lists to `[]`.
    - `connectedToAdmin: bool = True`.
    - Nested models: `SkillItem(label, category: SkillCategory, level: SkillLevel | None)`,
      `SocialLinkItem(kind: SocialLinkKind, url)`, `ContactItem(kind: ContactKind, value)`.
    - Enums are imported from `connections_api.modules.people.schemas`.
  - `fields.REQUIRED`, `fields.IMPORTANT`, `fields.OPTIONAL`: frozen tuples of tier names taken
    from spec 8.4.
    - `REQUIRED = ("name", "strength")`, where `"name"` means `nameAr` or `nameLatin`.
    - `IMPORTANT = ("profession", "skills", "phone")`, where `"phone"` means a contact of kind
      `phone` or `whatsapp`.
    - `OPTIONAL` holds every other form field, plus `"email"`.
  - `fields.DECLINABLE = IMPORTANT`
  - `fields.LIST_FIELDS = ("skills","industries","contacts","socialLinks","availableFor")`
  - `fields.missing(form: FormState, declined: Collection[str]) -> list[str]`. It returns the
    required fields that are missing, then the important ones that are missing and not declined,
    in tier order. When `connectedToAdmin` is False it never returns `"strength"`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("a,b", [("أحمد", "احمد"), ("عيادة", "عياده"), ("Backend ", "backend"),
                                 ("مُحَمَّد", "محمد"), ("الـبـاك", "الباك"), ("a  b", "a b")])
def test_normalize_folds_like_the_database(a, b): assert normalize(a) == normalize(b)

def test_missing_lists_required_then_important(): ...
    assert missing(FormState(), []) == ["name", "strength", "profession", "skills", "phone"]
def test_missing_skips_declined_and_strength_when_not_connected_to_admin(): ...
def test_form_rejects_unknown_enum_values(): ...  # FormState(strength="best") raises

# integration (skips without TEST_DATABASE_URL, same rule as apps/api)
def test_python_normalize_matches_sql_normalize_text(conn):
    for s in SAMPLES:  # Arabic with hamza/taa marbuta/diacritics/tatweel, Latin, mixed, whitespace
        assert normalize(s) == conn.execute("select normalize_text(%s)", (s,)).fetchone()[0]
```

- [ ] **Step 2: Run them and see them fail**

Run: `uv run --project apps/api pytest apps/api/tests/unit/test_assistant_text.py apps/api/tests/unit/test_assistant_fields.py -q`

Expected: FAIL with an ImportError.

- [ ] **Step 3: Implement `text.py` and `fields.py`**

- [ ] **Step 4: Run them and see them pass**

Run the unit tests above, then the parity test: `pnpm db:test`, then
`TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:54329/postgres uv run --project apps/api pytest apps/api/tests/integration/test_assistant_text_parity.py -q`.

Expected: PASS.

- [ ] **Step 5: Commit**

`git commit -m "feat(api): assistant form model, field tiers and text normalisation"`

---

### Task 3: The prompt and the output schema

**Files:**
- Create:
  - `apps/api/src/connections_api/modules/assistant/prompt.py`
  - `apps/api/tests/unit/test_assistant_prompt.py`

**Interfaces:**
- Consumes: `FormState`, the tier constants and `missing` (Task 2).
- Produces:
  - `SYSTEM_PROMPT: str`, one constant written in English.
    - It states every rule from spec 8.3, including: change only what the latest utterance asks
      for or newly states; never invent; no transliteration; strength and level only when said
      clearly.
    - It states the tiers (8.4), and when `connectedToAdmin` is false it says strength is the
      admin's to set.
    - It covers skills: reuse a vocabulary label when the meaning matches (aliases resolve to their
      canonical label); write a new skill as said, in its own script; pick a category for a new
      skill.
    - Phone numbers spoken as words become digits.
    - The reply goes in the admin's language and is at most two short sentences. It asks first for
      missing required fields, then for important fields not yet asked about and not declined.
    - The output contract follows spec 8.3.
  - `Vocabulary(skills: list[VocabSkill], industries: list[str])`, where
    `VocabSkill(label: str, category: SkillCategory, aliases: list[str] = [])`.
  - `build_context(vocabulary: Vocabulary, form: FormState, declined: Collection[str]) -> str`.
    - It renders one JSON document with sorted keys and `ensure_ascii=False`:
      `{"vocabulary": …, "form": …, "declined": [...sorted], "missing": missing(form, declined)}`.
    - It is deterministic: the same inputs give the same bytes.
  - `build_messages(history: Sequence[Turn], utterance: str) -> list[dict[str, str]]`, where
    `Turn(utterance: str, reply: str)`.
    - It alternates user and assistant for each history turn, then adds the new user utterance.
    - It keeps the last 10 turns.
  - `OUTPUT_SCHEMA: dict`. Its top level is an object with `changes`, `reply` and `declined`, all
    required.
    - `changes` is an object whose properties are all **optional**. Each scalar is
      `anyOf [<type or enum>, null]`, where null clears the field. Each list field is an array of
      its item schema.
    - `declined` is an array of `enum DECLINABLE`.

- [ ] **Step 1: Write the failing tests**

```python
def test_system_prompt_names_every_form_field_and_the_output_keys():
    for name in FormState.model_fields: assert name in SYSTEM_PROMPT
    for key in ("changes", "reply", "declined"): assert key in SYSTEM_PROMPT
def test_system_prompt_is_the_same_whatever_the_form():  # nothing volatile reaches the cached prefix
    assert "فودافون" not in SYSTEM_PROMPT and "Backend" not in SYSTEM_PROMPT
def test_context_is_deterministic_and_carries_vocabulary_form_declined_missing(): ...
    assert build_context(v, f, ["profession"]) == build_context(v, f, ["profession"])
    assert json.loads(build_context(v, f, []))["missing"] == ["name", "strength", "profession", "skills", "phone"]
def test_context_never_contains_connect_to_person_ids(): ...  # FormState has no connectTo; context has connectedToAdmin only
def test_messages_alternate_and_keep_last_ten_turns(): ...
def test_output_schema_is_structured_output_safe():
    for obj in walk_objects(OUTPUT_SCHEMA): assert obj.get("additionalProperties") is False
    assert not find_keys(OUTPUT_SCHEMA, {"minLength", "maxLength", "minimum", "maximum", "multipleOf"})
def test_output_schema_enums_come_from_people_schemas():
    assert set(enum_values_at(OUTPUT_SCHEMA, "changes.strength")) == {s.value for s in Strength}  # null is a separate anyOf branch
```

- [ ] **Step 2: Run them and see them fail**

Run: `uv run --project apps/api pytest apps/api/tests/unit/test_assistant_prompt.py -q`

Expected: FAIL.

- [ ] **Step 3: Implement `prompt.py`**

Build `OUTPUT_SCHEMA` from the enums in code. Do not hand-write the enum values.

- [ ] **Step 4: Run them and see them pass**

Expected: PASS.

- [ ] **Step 5: Commit**

`git commit -m "feat(api): voice-add system prompt, context builder and output schema"`

---

### Task 4: Parsing the model's output

**Files:**
- Create:
  - `apps/api/src/connections_api/modules/assistant/contract.py`
  - `apps/api/tests/unit/test_assistant_contract.py`

**Interfaces:**
- Consumes: `FormState`, `LIST_FIELDS`, `DECLINABLE` and `normalize` (Task 2); `Vocabulary`
  (Task 3).
- Produces:
  - `Draft(changes: dict[str, object], reply: str, declined: list[str], new_skills: list[str], dropped: list[str])`
  - `parse_draft(output: object, vocabulary: Vocabulary) -> Draft`. It never raises on model
    output; a non-dict gives an empty `Draft` with `dropped=["<root>"]`. It:
    1. keeps only known field names;
    2. validates each value against `FormState`'s field type and the `people/schemas.py` limits;
    3. records each invalid field in `dropped` (by name, never its value);
    4. for each skill, resolves a label whose normalised form matches a vocabulary label or alias to
       the **canonical** vocabulary label and category;
    5. lists the labels of unmatched skills in `new_skills`;
    6. filters `declined` to `DECLINABLE`;
    7. caps `reply` at 500 characters.
  - `apply_changes(form: FormState, changes: Mapping[str, object]) -> FormState`. It returns a new
    form. A scalar value of `None` clears the field (`""` for text, `None` for enums). A list
    replaces the whole field.

- [ ] **Step 1: Write the failing tests**

```python
def test_unknown_field_bad_enum_and_overlong_text_are_dropped():  # Review Focus 3
    d = parse_draft({"changes": {"nickname": "x", "strength": "best", "profession": "a" * 201,
                                 "city": "القاهرة"}, "reply": "تمام", "declined": []}, VOCAB)
    assert d.changes == {"city": "القاهرة"} and set(d.dropped) == {"nickname", "strength", "profession"}
def test_skill_resolves_to_canonical_label_through_normalisation_and_alias():
    d = parse_draft(out(skills=[{"label": "backend", "category": "other", "level": None}]), VOCAB)
    assert d.changes["skills"] == [{"label": "Backend", "category": "technical", "level": None}] and d.new_skills == []
def test_new_skill_is_kept_as_said_and_listed():
    d = parse_draft(out(skills=[{"label": "كاراتيه", "category": "sports", "level": None}]), VOCAB)
    assert d.new_skills == ["كاراتيه"]
def test_declined_is_filtered_to_declinable(): ...
def test_non_dict_output_is_an_empty_draft(): assert parse_draft("oops", VOCAB).dropped == ["<root>"]
def test_apply_changes_clears_with_none_and_replaces_lists(): ...
```

- [ ] **Step 2: Run them and see them fail**

Run: `uv run --project apps/api pytest apps/api/tests/unit/test_assistant_contract.py -q`

Expected: FAIL.

- [ ] **Step 3: Implement `contract.py`**

- [ ] **Step 4: Run them and see them pass, then run the apps/api suite and ruff**

Run: `uv run --project apps/api pytest -q && uv run --project apps/api ruff check apps/api`

Expected: the new tests pass. DB tests skip without `TEST_DATABASE_URL`.

- [ ] **Step 5: Commit**

`git commit -m "feat(api): parse and apply voice-add drafts"`

---

### Task 5: The trial cases

**Files:**
- Create:
  - `scripts/voice_add_trial/{__init__.py,cases.yaml,cases.py}`
  - `scripts/voice_add_trial/tests/{__init__.py,conftest.py,test_cases.py}`
- Modify:
  - `apps/api/pyproject.toml` (dev group: `pyyaml>=6,<7`), then `uv lock`
  - `.gitignore` (`scripts/voice_add_trial/recordings/`, `scripts/voice_add_trial/out/`)
  - `.github/workflows/ci.yml` (backend-tests: `uv run --project apps/api pytest scripts/voice_add_trial/tests`)
  - `pytest.ini` (add `pythonpath = .`, so tests import `scripts.voice_add_trial.*` from the repo
    root; `apps/api`'s own tests are unaffected)

**Interfaces:**
- Consumes: `FormState`, `Vocabulary` and `VocabSkill`.
- Produces:
  - `Expect`, the per-field expectation for each field that has an expectation. `cases.yaml`
    encodes it per field:
    - a list of acceptable values, compared after `normalize`;
    - `empty`: the field must stay empty;
    - `any`: don't care.
    - For skills, the encoding is a list of
      `{label: [alternatives], category: [alternatives] | any, level: value | any, existing: bool}`,
      where `existing` is true when the label is in the trial vocabulary.
    - For contacts, it is a list of `{kind, value}`.
  - `TurnCase(id: str, say: str, start_from: str | None, history_reply: str, expect: dict[str, Expect], declined: list[str], reply_asks: list[str], connected_to_admin: bool = True)`
    - `start_from` names the case whose expected end state is this turn's starting form, and its
      declined set.
    - `history_reply` is the canned assistant reply used for that earlier turn's history entry.
  - `TrialCases(vocabulary: Vocabulary, cases: list[TurnCase])`
  - `load_cases(path: Path) -> TrialCases`, which validates:
    - unique ids;
    - `start_from` refers to an earlier case;
    - every `expect` key is a form field or `contacts`;
    - enum alternatives are valid enum values.
  - `start_state(cases: TrialCases, case: TurnCase) -> tuple[FormState, list[str], list[Turn]]`.
    It builds the starting form, the declined set and the history from the expected end states
    along the `start_from` chain. Acceptable-value lists use their **first** alternative.
- `cases.yaml` holds:
  - the spec's 17 cases, verbatim: the `say` text exactly as in the spec table, and the expected
    values with the alternatives listed there;
  - for each case, every form field **not** mentioned in its Expect column as `empty`, except
    fields the case starts with;
  - the vocabulary: `Backend` (technical), `Digital Marketing` (business),
    `Social Media Marketing` (business), `Figma` (technical), `Python` (technical), with no
    aliases.

- [ ] **Step 1: Write the failing tests**

```python
def test_committed_cases_load_and_match_the_spec_count():
    c = load_cases(CASES); assert len(c.cases) == 17
    assert [x.say for x in c.cases][0].startswith("ضيف أحمد سمير")
def test_follow_up_turns_start_from_the_earlier_expected_state():
    form, declined, history = start_state(c, by_id(c, "2"))  # case 2 after case 1
    assert form.organization == "فودافون" and history[0].utterance.startswith("ضيف أحمد")
def test_case_17_starts_with_backend_and_python(): ...
def test_bad_start_from_and_bad_enum_are_rejected(tmp_path): ...
```

- [ ] **Step 2: Run them and see them fail**

Run: `uv run --project apps/api pytest scripts/voice_add_trial/tests -q`

Expected: FAIL.

- [ ] **Step 3: Write `cases.yaml` and `cases.py`**

Wire `.gitignore`, `pyproject.toml` and `ci.yml` as listed.

- [ ] **Step 4: Run them and see them pass**

Expected: PASS.

- [ ] **Step 5: Commit**

`git commit -m "feat(trial): the 17 voice-add trial cases and their loader"`

---

### Task 6: Grading

**Files:**
- Create:
  - `scripts/voice_add_trial/grade.py`
  - `scripts/voice_add_trial/tests/test_grade.py`

**Interfaces:**
- Consumes:
  - `TurnCase` and `Expect` (Task 5);
  - `Draft`, `parse_draft`, `apply_changes` (Task 4);
  - `normalize` (Task 2).
- Produces:
  - `TurnGrade(case_id, fields_total, fields_correct, required_total, required_correct, invented: list[str], overwritten: list[str], new_skill_when_existing: list[str], reply_ok: bool, dropped: list[str])`
  - `grade_turn(case: TurnCase, start: FormState, draft: Draft, vocabulary: Vocabulary) -> TurnGrade`. The end state is `apply_changes(start, draft.changes)`.
    - A field counts as correct when it matches its `Expect`. An `empty` field must be empty;
      filling it is **invented**.
    - **Overwritten**: a field that has a value in `start`, has no expectation for this turn, and
      changed.
    - **New skill when existing**: the case expects an existing vocabulary skill
      (`existing: true`), the draft does not use it, and `draft.new_skills` is not empty. Every new
      skill in that draft is counted, because the model invented a spelling instead of reusing the
      label (for example "باك إند" in place of "Backend").
    - `reply_ok`: every name in `case.reply_asks` is found in the reply through `ASK_KEYWORDS`.
    - Required fields are `name` (`nameAr` or `nameLatin`) and `strength`.
  - `ASK_KEYWORDS: dict[str, tuple[str, ...]]`. It covers `strength`, `profession`, `skills` and
    `phone`, each with Arabic and English keywords, for example
    `phone: ("رقم","تليفون","موبايل","واتساب","phone","number","whatsapp")`.
  - `same_phone(a: str, b: str) -> bool` and `same_url(a: str, b: str) -> bool`.
    - `same_phone` compares digits only, after mapping Arabic-Indic digits to 0–9 and dropping a
      leading `+20`, `0020` or `20` (when 12 digits) in favour of `0`.
    - `same_url` compares case-insensitively, ignoring the scheme, `www.` and any trailing `/`.
  - `cer(reference: str, hypothesis: str) -> float`: the Levenshtein distance between the
    normalised strings with spaces removed, divided by the length of the normalised reference.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("a", ["+201012345678", "00201012345678", "01012345678", "٠١٠١٢٣٤٥٦٧٨"])
def test_phone_formats_are_the_same_number(a): assert same_phone(a, "01012345678")  # Review Focus 5
def test_spelling_variants_grade_equal():  # Review Focus 4
    assert grade_turn(case_expect(nameAr=["أحمد سمير"]), FormState(), draft(nameAr="احمد سمير"), V).fields_correct == 1
def test_filling_an_empty_expected_field_is_invented(): ...  # nameAr filled in case 6 → invented == ["nameAr"]
def test_changing_an_untouched_field_is_overwritten(): ...  # case 2 changes profession → overwritten == ["profession"]
def test_new_spelling_of_an_existing_skill_is_counted(): ...  # case 1 expects Backend (existing); draft has new "باك إند" → new_skill_when_existing == ["باك إند"]
def test_reply_asks_for_phone(): assert grade_turn(c_asks_phone, ..., draft(reply="رقمه إيه؟"), V).reply_ok
def test_cer(): assert cer("مهندس برمجيات", "مهندس برمجيات") == 0 and 0 < cer("أحمد", "احمدد") < 1
```

- [ ] **Step 2: Run them and see them fail**

Expected: FAIL.

- [ ] **Step 3: Implement `grade.py`**

- [ ] **Step 4: Run them and see them pass**

Expected: PASS.

- [ ] **Step 5: Commit**

`git commit -m "feat(trial): grading against the expected state"`

---

### Task 7: Gateway client, recording bundle and runner

**Files:**
- Create:
  - `scripts/voice_add_trial/{gateway.py,bundle.py,run.py}`
  - `scripts/voice_add_trial/tests/{test_bundle.py,test_run.py}`

**Interfaces:**
- Consumes:
  - `SYSTEM_PROMPT`, `build_context`, `build_messages`, `OUTPUT_SCHEMA` (Task 3);
  - `parse_draft` (Task 4);
  - `load_cases` and `start_state` (Task 5);
  - `grade_turn` and `cer` (Task 6).
- Produces:
  - `Bundle`: `{"version": 1, "cases": [{"id", "transcript": str | null, "audio": {"mime", "data_b64"} | null}]}`.
    - `load_bundle(path: Path) -> dict[str, BundleItem]`.
    - It validates the version, that every id is in `cases.yaml`, and that `data_b64` is valid
      base64.
    - Ids missing from the bundle count as missing.
  - `GatewayClient(base_url: str, key: str, transport: httpx.BaseTransport | None = None)`
    - `complete(*, model, effort, system, context, messages, schema) -> CallResult(output, cost_usd: Decimal, latency_s: float, error: str | None)`
    - `transcribe(*, audio: bytes, mime: str, provider: str, language: str = "ar") -> SpeechResult(text, cost_usd, latency_s, error)`
    - `usage(period: str) -> dict`
    - A 429 `budget_exhausted` raises `BudgetExhausted`.
    - Other 4xx/5xx come back as a result with `error=<code>`.
    - The key is sent only in `Authorization`.
  - `run.py` CLI:
    `python -m scripts.voice_add_trial.run [--bundle PATH] [--matrix haiku,sonnet-low,sonnet-medium,opus-low] [--speech openai,...] [--gateway URL] [--out DIR] [--yes]`
    - **Without `--yes`:** it prints the call count and the worst-case cost, then exits 0. The
      worst case is calls × `(input bytes + 4096) × max input price + 2000 × output price`, using
      the spec 3 prices hard-coded in a `PRICES` table, and speech seconds × the configured
      per-minute price as a placeholder.
    - **With `--yes`, in order:**
      1. speech: each bundle audio through each `--speech` provider;
      2. extraction: every case × matrix entry × source. The sources are `written` (the case's
         `say`) and `browser` (the bundle transcript, when present).
      3. It writes `out/results.json` after **every** call, so a crash loses nothing.
    - A missing transcript skips the browser source for that case and is recorded under
      `missing_transcripts`.
    - On `BudgetExhausted` it stops, marks `incomplete: true`, and still writes the results and
      calls `report.write`.
    - Run it from the repo root with `AG_TRIAL_KEY` in the environment.
  - `results.json` holds `{started_at, matrix, sources, incomplete, missing_transcripts, extraction: [{case_id, model, effort, source, grade: TurnGrade, cost_usd, latency_s, error}], speech: [{case_id, provider, cer, cost_usd, latency_s, error}], browser_speech: [{case_id, cer}]}`.

- [ ] **Step 1: Write the failing tests**

The fake gateway is a `MockTransport` handler that returns canned outputs per model and records
the request bodies.

```python
def test_without_yes_prints_plan_and_makes_no_calls(capsys, fake): ...
    assert fake.requests == [] and "worst case" in capsys.readouterr().out
def test_run_sends_the_shared_prompt_contract(fake, tmp_path):
    run(["--yes", ...]); body = fake.llm_bodies[0]
    assert body["system"] == SYSTEM_PROMPT and body["output_schema"] == OUTPUT_SCHEMA and body["use_case"] == "eval"
def test_missing_transcript_grades_written_only(fake, tmp_path):  # Review Focus 1
    r = run_with_bundle(without_transcript_for="7"); assert "7" in r["missing_transcripts"]
    assert {e["source"] for e in r["extraction"] if e["case_id"] == "7"} == {"written"}
def test_budget_exhausted_stops_and_writes_incomplete_report(fake_budget_after(3), tmp_path):  # Review Focus 2
    r = run_yes(); assert r["incomplete"] and len(r["extraction"]) == 3 and (tmp_path / "report.md").exists()
def test_key_never_printed(capsys, fake): assert TRIAL_KEY not in capsys.readouterr().out
def test_bundle_rejects_unknown_case_id_and_bad_base64(tmp_path): ...
```

- [ ] **Step 2: Run them and see them fail**

Expected: FAIL.

- [ ] **Step 3: Implement `gateway.py`, `bundle.py` and `run.py`**

Task 8 provides `report.write`. In this task, call it through an import; the test for incomplete
runs only checks that the file exists, so a stub in this task is acceptable until Task 8 replaces
it.

- [ ] **Step 4: Run them and see them pass**

Expected: PASS.

- [ ] **Step 5: Commit**

`git commit -m "feat(trial): gateway client, recording bundle and trial runner"`

---

### Task 8: Report and pick

**Files:**
- Create:
  - `scripts/voice_add_trial/report.py`
  - `scripts/voice_add_trial/tests/test_report.py`

**Interfaces:**
- Consumes: the `results.json` shape (Task 7).
- Produces:
  - `summarise(results: dict) -> Summary`. Each row is keyed by `(model, effort, source)`. Its
    columns are:
    - field accuracy, as Σcorrect / Σtotal;
    - required-field accuracy;
    - invented, as a count of fields;
    - overwritten;
    - new-skill-when-existing;
    - reply_ok rate;
    - average cost per case;
    - p50 and p95 latency;
    - error count.

    There is also one speech row per provider: mean CER, cost per minute (Σcost / Σseconds × 60),
    p50 latency. Browser CER is its own row.
  - `pick(summary: Summary) -> Pick(choice: tuple[model, effort] | None, reason: str)`. It applies
    the Global Constraints pick rule, with cost from the browser rows. When nothing passes on
    browser but something passes on written, `reason` says to try server speech.
  - `write(results: dict, out_dir: Path) -> Path`. It writes `report.md`:
    - an **Incomplete** banner when `incomplete` is set;
    - the extraction table, the speech table and the pick;
    - for each failing row, the case ids with invented or overwritten fields.

    Numbers use fixed decimals, so the report is stable for a given `results.json`.

- [ ] **Step 1: Write the failing tests**

```python
def test_pick_is_cheapest_passing_on_browser():
    s = summarise(results_where(haiku=dict(invented=1), sonnet_low=dict(ok=True, cost="0.004"), opus_low=dict(ok=True, cost="0.02")))
    assert pick(s).choice == ("claude-sonnet-5-5", "low")
def test_no_browser_pass_but_written_pass_points_at_server_speech():
    assert "server speech" in pick(summarise(results_where_only_written_passes())).reason
def test_nothing_passes(): assert pick(summarise(all_fail())).choice is None
def test_report_marks_incomplete_runs(tmp_path): assert "Incomplete" in write(incomplete_results(), tmp_path).read_text()
def test_report_is_stable(tmp_path): assert write(R, tmp_path).read_text() == write(R, tmp_path).read_text()
```

- [ ] **Step 2: Run them and see them fail**

Expected: FAIL.

- [ ] **Step 3: Implement `report.py`**

Replace any stub left by Task 7.

- [ ] **Step 4: Run all trial tests and ruff over `scripts/voice_add_trial`**

Run: `uv run --project apps/api pytest scripts/voice_add_trial/tests -q && uv run --project apps/api ruff check scripts/voice_add_trial`

Expected: PASS.

- [ ] **Step 5: Commit**

`git commit -m "feat(trial): report and model pick"`

---

### Task 9: The recording page and the owner's README

**Files:**
- Create:
  - `scripts/voice_add_trial/record.html`
  - `scripts/voice_add_trial/README.md`
  - `scripts/voice_add_trial/tests/test_record_page.py`

**Interfaces:**
- Consumes: `cases.yaml` (Task 5) and the bundle format (Task 7).
- Produces:
  - **`record.html`**, a self-contained page with no external scripts. Serve it with
    `python -m http.server 8765 --directory scripts/voice_add_trial` and open it in **desktop
    Chrome** at `http://localhost:8765/record.html`.
    - It fetches `out/cases.json`. The README's first step generates that file with
      `uv run --project apps/api python -m scripts.voice_add_trial.cases --json > scripts/voice_add_trial/out/cases.json`,
      so `cases.yaml` stays the single source. The JSON lists `[{id, say}]`. Add that `--json`
      entry point to `cases.py` in this task, with a test.
    - It shows one sentence at a time, right-to-left, with `dir="auto"`.
    - **Record** starts Web Speech (`lang ar-EG`, continuous, interim results) **and**
      MediaRecorder (`audio/webm;codecs=opus`) together. **Stop** ends both and keeps the final
      transcript and the audio. **Redo** re-records the current sentence; **Next** and **Back**
      move between sentences.
    - It shows the transcript after each take.
    - **Save bundle** downloads `bundle.json`, version 1, with the Task 7 shape.
    - A case with no take gets `null` for both transcript and audio.
    - It makes no network request beyond loading its own files.
  - **`README.md`**, the owner's steps:
    1. start a local gateway against local Postgres, and set `ANTHROPIC_API_KEY` (plus
       `OPENAI_API_KEY` for speech) on it;
    2. create the trial key and its hash (as in `docs/operations/assistant-gateway.md`);
    3. record and save `bundle.json` into `recordings/`;
    4. run `run.py` without `--yes`, read the planned cost, then run it with `--yes`;
    5. read `out/report.md`;
    6. set `person_add.model`, `effort` and the speech mode in
       `apps/assistant-gateway/config/production.yaml`.

    It states that recordings never leave the machine and that a full run costs about $1 under the
    $5 trial cap.

- [ ] **Step 1: Write the failing test**

A static check on the page, with no browser.

```python
def test_record_page_has_no_external_resources():
    html = (TRIAL / "record.html").read_text()
    assert not re.search(r'(src|href)="https?://', html)
def test_record_page_bundle_keys_match_the_loader():  # the page's JS builds {"version":1,"cases":[{"id","transcript","audio":{"mime","data_b64"}}]}
    assert all(k in html for k in ['"version"', "data_b64", "transcript"]) ...
```

- [ ] **Step 2: Run it and see it fail, then write the page and README, then see it pass**

Run: `uv run --project apps/api pytest scripts/voice_add_trial/tests/test_record_page.py -q`

- [ ] **Step 3: Manual check, by the implementer if a browser pane is available**

Serve the page, open it, and confirm:
- the first sentence shows;
- Next, Back and Save bundle work;
- with no takes, the downloaded `bundle.json` loads with `load_bundle` and every case reports
  missing.

Do not grant the microphone; the owner does the real recording.

- [ ] **Step 4: Commit**

`git commit -m "feat(trial): recording page and the owner's trial guide"`

---

### Task 10: Run the trial (owner-gated; agents do not execute it)

This task spends real money and uses the owner's voice and keys. Agents stop here and hand over.

- [ ] The owner follows `scripts/voice_add_trial/README.md`: record, plan, run with `--yes`, and read
  `out/report.md`.
- [ ] With the report in hand, the owner and Claude set `person_add.model`, `effort` and the speech
  mode in `config/production.yaml`.
- [ ] Record the result and the chosen setup, one paragraph with the key numbers, in
  `docs/superpowers/assistant-gateway-followups.md`. Commit that together with the config change.
