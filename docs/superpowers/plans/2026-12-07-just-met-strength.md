# "Just met" Connection Strength Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a fourth connection strength, `just_met` ("Just met" / "عابرة"), below `weak`, everywhere strength works today.

**Architecture:** Strength values come from three central lists: the Postgres enum `connection_strength`, the Python `Strength` StrEnum, and the TypeScript `STRENGTHS` tuple. Extending them covers most consumers. What's left is the path weight (4), the web options list and labels, the assistant prompt's strength rules, and the voice trial.

**Tech Stack:** Postgres 17 / Supabase migrations, Python 3 FastAPI (apps/api), Angular (apps/web), shared `@connections/domain-types` and `@connections/i18n` packages, the voice-add trial (scripts/voice_add_trial).

**Spec:** `docs/superpowers/specs/2026-12-07-card-scan-design.md`, section 3 (Part 1). Part 2 (card scan) is a separate plan.

## Global Constraints

- Value `just_met`, placed **after** `weak` in the enum (the enum is strongest first; `merge_persons` keeps `least(...)`).
- Labels: en "Just met", ar "عابرة".
- Path weight: strong 1, normal 2, weak 3, **just_met 4**. A just_met link is a valid route, the most expensive one.
- Existing data is unchanged: no existing link becomes `just_met`.
- Strength help line gains one sentence. en: "Someone who only gave you a card, and may not know who you are: Just met." ar: "من أعطاك كارته فقط وقد لا يعرف من أنت: عابرة."
- Assistant prompt: never mention exceptions in rule 2 ("Never invent"); keep the heading `4. Strength:` (a test splits on it).
- Any SYSTEM_PROMPT change ships only after the voice trial: two Sonnet medium runs on the written cases, no regression against 98% field accuracy, 0 invented.
- Migrations follow `YYYYMMDDNNNNNN_snake_name.sql`; never edit an applied migration.

## Review Focus

1. **A draft saved in the browser before the release, with strength `weak`, restored after it:** it must load unchanged, and a draft holding `just_met` must restore too (`oneOf(STRENGTH_OPTIONS, ...)` in person-form.model.ts). Test in Task 3.
2. **Merging two people who both know the same neighbour, one link `just_met`:** the merged link keeps the stronger strength, and `just_met` + `just_met` stays `just_met`. Test in Task 1.
3. **A route that exists only through a `just_met` link:** it is found and costs 4 per such hop. When a cheaper route exists, the cheaper one wins. Test in Task 2.
4. **A contributor link submission with `"strength": "just_met"`:** accepted, and an unknown value is still refused. Test in Task 1.
5. **The voice assistant asked about strength:** it offers four choices, and sets `just_met` only when the admin says they only got a card or the person may not know them. It never sets it from "met once" (that stays weak). Trial case in Task 4.

---

### Task 1: Database value and its SQL behaviour

**Files:**
- Create: `supabase/migrations/20261207000001_just_met_strength.sql`
- Modify: `apps/api/tests/integration/test_duplicates.py:514-524` (merge parametrize table)
- Modify: the contributor-link integration test file that posts strength payloads (find it with `grep -rln "contribute" apps/api/tests/integration`)
- Modify: `docs/operations/deploy-checklist.md:105-106` (migration count: ten, `20261119000001` to `20261207000001`)

**Interfaces:**
- Produces: enum value `public.connection_strength 'just_met'`, ordered after `'weak'`.

- [ ] **Step 1: Write the failing tests**

Add to the `test_merge_shared_neighbor_keeps_stronger` parametrize list:

```python
("just_met", "weak", "weak"),
("weak", "just_met", "weak"),
("just_met", "strong", "strong"),
("just_met", "just_met", "just_met"),
```

In the contributor-link integration tests, add `test_contribute_accepts_just_met_strength`: posting the existing valid payload with `"strength": "just_met"` creates the connection with strength `just_met`. Keep the existing test that an unknown strength value is refused.

- [ ] **Step 2: Run them to verify they fail**

Run: `pnpm db:test && TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:54329/postgres uv run --project apps/api pytest apps/api/tests/integration/test_duplicates.py -k keeps_stronger -q`
Expected: FAIL with `invalid input value for enum connection_strength: "just_met"`

- [ ] **Step 3: Write the migration**

The file contains a header comment (why: card-only contacts, see the spec) and exactly `alter type public.connection_strength add value 'just_met' after 'weak';`. Postgres cannot use a new enum value in the same transaction, so nothing else goes in this file.

- [ ] **Step 4: Run the tests to verify they pass**

Run the same command as in Step 2, plus the contributor-link test file.
Expected: PASS

- [ ] **Step 5: Update the deploy checklist count and commit**

```bash
git add supabase/migrations/20261207000001_just_met_strength.sql apps/api/tests/integration docs/operations/deploy-checklist.md
git commit -m "feat(db): just_met connection strength after weak"
```

### Task 2: API enum and path weight

**Files:**
- Modify: `apps/api/src/connections_api/modules/people/schemas.py:24-27` (`Strength`)
- Modify: `apps/api/src/connections_api/modules/graph/paths.py:5` (docstring) and `:26` (`WEIGHTS`)
- Modify: `apps/api/src/connections_api/modules/search/schemas.py:35` (comment)
- Modify: `packages/domain-types/src/index.ts:15` (`STRENGTHS`) and `:261` (comment)
- Test: `apps/api/tests/unit/test_paths.py`

**Interfaces:**
- Consumes: the enum value from Task 1.
- Produces: `Strength.just_met = "just_met"`; `WEIGHTS[Strength.just_met] == 4`; TS `STRENGTHS = ['strong', 'normal', 'weak', 'just_met'] as const` (so `Strength` includes `'just_met'`).

- [ ] **Step 1: Write the failing tests** in `test_paths.py`

```python
J = Strength.just_met

def test_weights_are_strong_1_normal_2_weak_3_just_met_4() -> None:  # replaces the 3-value test
    assert WEIGHTS == {S: 1, N: 2, W: 3, J: 4}

def test_a_route_only_through_just_met_is_found_at_cost_4() -> None:
    # edges: (u(1), u(2), J)  ->  path u(1)->u(2), cost 4

def test_a_cheaper_route_beats_a_just_met_link() -> None:
    # edges: (u(1), u(3), J), (u(1), u(2), S), (u(2), u(3), N)
    # -> path u(1)->u(2)->u(3), cost 3 (strong 1 + normal 2 < just_met 4)
```

Use the module's existing helpers (`u(n)`, the graph builder and `shortest_paths_from` the other tests use) and assert on `PathResult.cost` and `.path`.

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run --project apps/api pytest apps/api/tests/unit/test_paths.py -q`
Expected: FAIL with `AttributeError: just_met`

- [ ] **Step 3: Add `just_met` to `Strength` (after `weak`), `WEIGHTS[Strength.just_met] = 4`, and `'just_met'` to `STRENGTHS`; update the docstring and the two comments to name the fourth weight.**

- [ ] **Step 4: Run the API unit tests and the web type check**

Run: `uv run --project apps/api pytest apps/api/tests/unit -q && pnpm --filter web exec tsc --noEmit -p tsconfig.app.json`
Expected: PASS. `test_system_prompt_names_every_enum_value` passes, because the prompt builds its strength list from the enum. If the TS check fails on an exhaustive switch or record keyed by `Strength`, add the `just_met` entry there.

- [ ] **Step 5: Commit**

```bash
git add apps/api packages/domain-types
git commit -m "feat(api): just_met strength with path weight 4"
```

### Task 3: Web options, labels and help

**Files:**
- Modify: `apps/web/src/app/features/people/person-form.model.ts:102-106` (`STRENGTH_OPTIONS`)
- Modify: `packages/i18n/en.json`, `packages/i18n/ar.json` (`person.strength.just_met`, `person.strength.help`)
- Test: `apps/web/src/app/features/people/person-form.component.spec.ts` (and update `AR_STRENGTH_HELP` at `:18`), `person-form.model.spec.ts`, `review/connect.dialog` spec if present, `people/person.page.spec.ts`
- Modify: the unions `'strong' | 'normal' | 'weak'` in `contribute/contribute.page.spec.ts:70,74` and `people/person-form.component.spec.ts:36` (use the `Strength` type)

**Interfaces:**
- Consumes: `Strength` including `'just_met'` (Task 2).
- Produces: `STRENGTH_OPTIONS` with a 4th entry `{ value: 'just_met', labelKey: 'person.strength.just_met' }`. The form, the connect dialog and the person page `<select>` all read this list.

- [ ] **Step 1: Write the failing tests**
  - person form: `it('offers four strengths, Just met last')`: the radio labels read `['Strong', 'Normal', 'Weak', 'Just met']` in English, and the last is `عابرة` in Arabic.
  - person form: update `AR_STRENGTH_HELP` to the new Arabic help, which is the old text plus " من أعطاك كارته فقط وقد لا يعرف من أنت: عابرة.". The existing help test must then fail.
  - model spec: `it('restores a draft with just_met, and an old draft with weak')` (Review Focus 1).
  - person page: the strength `<select>` has 4 options, and choosing `just_met` sends it in the update request.

- [ ] **Step 2: Run them to verify they fail**

Run: `cd apps/web && npx ng test --watch=false --browsers=ChromeHeadless --include='src/app/features/people/**/*.spec.ts'`
Expected: the new tests FAIL (three options; old help text)

- [ ] **Step 3: Add the option entry, the `just_met` labels (en "Just met", ar "عابرة") and the extended help sentences (Global Constraints) to both catalogues.**

- [ ] **Step 4: Run all web tests and the lint (i18n key check included)**

Run: `cd apps/web && pnpm test && pnpm lint`
Expected: all pass. `i18n keys: en and ar match`

- [ ] **Step 5: Commit**

```bash
git add apps/web packages/i18n
git commit -m "feat(web): Just met strength option and labels"
```

### Task 4: Voice assistant and trial

**Files:**
- Modify: `apps/api/src/connections_api/modules/assistant/prompt.py:163-166` (rule 4) and `:226-227` (reply rule)
- Test: `apps/api/tests/unit/test_assistant_prompt.py`
- Modify: `scripts/voice_add_trial/grade.py:71-84` (strength ask keywords), `scripts/voice_add_trial/cases.yaml` (one new case; canned reply at `:122`), `scripts/voice_add_trial/tests/test_grade.py:391,400,425`, `tests/test_cases.py` (case count)

**Interfaces:**
- Consumes: `Strength.just_met` (Task 2).

- [ ] **Step 1: Write the failing tests**

```python
def test_system_prompt_strength_rule_covers_just_met() -> None:
    rule = SYSTEM_PROMPT.split("4. Strength:")[1].split("5. Skills:")[0]
    assert "just_met" in rule
    assert "card" in rule                       # the card-only case
    assert "weak for a slight one" in rule      # a single meeting stays weak
    never_invent = SYSTEM_PROMPT.split("2. Never invent.")[1].split("3. Names:")[0]
    assert "just_met" not in never_invent

def test_system_prompt_asks_strength_with_four_choices() -> None:
    assert "offer the four choices" in SYSTEM_PROMPT
```

In the trial: `test_committed_cases_load_and_match_the_spec_count` expects 21 cases. A new case, `"21"`, says `"ضيف حسن، ادّاني الكارت بتاعه بس ومش متأكد إنه فاكرني."`. It expects `nameAr: [حسن]`, `strength: [just_met]`, everything else `empty`, and `reply_asks: []`. The grader's `strength` keywords gain `"عابرة"` and `"just met"`, with a test asserting `asks("قوية ولا عادية ولا ضعيفة ولا عابرة؟", "strength")`.

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run --project apps/api pytest apps/api/tests/unit/test_assistant_prompt.py scripts/voice_add_trial/tests -q`
Expected: the new tests FAIL

- [ ] **Step 3: Edit rule 4 and the reply rule**

Rule 4 adds: "just_met when the admin says they only got the person's card, or that the person may not know who the admin is". A single meeting stays weak. The reply rule changes "offer the three choices" to "offer the four choices". The canned history reply in cases.yaml becomes "قوية ولا عادية ولا ضعيفة ولا عابرة؟". Nothing goes into rule 2.

- [ ] **Step 4: Run the tests and lint**

Run: `uv run --project apps/api pytest apps/api/tests/unit scripts/voice_add_trial/tests -q && pnpm lint:api && uv run --project apps/api ruff check --config apps/api/pyproject.toml scripts/voice_add_trial`
Expected: PASS

- [ ] **Step 5: Run the voice trial (owner-assisted)**

This step needs a temporary Anthropic key: create it in the Console in the `connections-assistant` workspace, expiring in 7 days; the owner pastes it into `store-key.sh` (project memory: secrets-handoff). Start the trial gateway, then run `--matrix sonnet-medium` twice into separate `--out` folders.

Expected: field accuracy ≥ 98% both runs, 0 invented, case 21 right. If any case regresses, isolate it with repeated single-case calls before changing wording (project memory: prompt-rule-side-effects). Afterwards delete the key, `scripts/voice_add_trial/out` and the `ag-trial-pg` container.

- [ ] **Step 6: Commit**

```bash
git add apps/api scripts/voice_add_trial
git commit -m "feat(api): the voice assistant knows Just met"
```

### Task 5: Docs and the decision record

**Files:**
- Modify: `docs/superpowers/specs/2026-11-19-connections-network-design.md:157-159,303-304` (values and weights)
- Modify: `docs/superpowers/specs/2026-11-27-voice-assistant-design.md:401,408` (four choices)
- Modify: `docs/superpowers/assistant-gateway-followups.md` (section 4: a V15 entry with the trial numbers from Task 4)

- [ ] **Step 1: Update the strength values and weights in both specs, and add V15** ("Just met" strength, weight 4, card-only meaning, the two trial runs' numbers).

- [ ] **Step 2: Check no doc still says three strengths**

Run: `grep -rn "strong, normal\|strong / normal / weak\|three choices" docs --include=*.md | grep -v plans/ | grep -v .claude`
Expected: only lines that now name all four, or historical plan files.

- [ ] **Step 3: Commit**

```bash
git add docs
git commit -m "docs: Just met strength in the specs and follow-ups (V15)"
```
