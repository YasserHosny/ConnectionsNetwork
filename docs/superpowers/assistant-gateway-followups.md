# Assistant Gateway: decisions and open follow-ups

This file is the durable record of two things from the gateway build:

- the decisions made on the owner's behalf;
- what is still open.

It replaces the build ledger, a git-ignored planning folder that has now been deleted. The final
whole-branch review fixed seven items, so they are not repeated here:

- reserve forces READ COMMITTED isolation;
- logs carry the exception class only;
- a settle above its reservation logs a warning;
- prices must be greater than zero;
- the runbook keeps secrets out of shell history;
- the role SQL grants membership before `create schema`;
- `end_user_id` rejects control characters.

The two-model pre-PR review then fixed ten more, also not repeated below:

- the migration runner works as a role that owns the schema but has no database-level CREATE;
- request bodies are capped (413 `request_too_large`) before anything parses them, so a multipart
  upload is no longer spooled to disk ahead of authentication;
- `docker-compose.yml` gives each service only its own variables instead of the whole `.env`;
- the integration fixture refuses to drop a schema `assistant_gateway` it did not create;
- audio is opened with a demuxer allow-list and no protocols, so a playlist or concat list cannot
  make FFmpeg read another file or URL;
- `status` and `usage` open their database connection after the rate-limit check;
- a blank or over-long `X-Trace-Id` is replaced instead of breaking the error envelope;
- a 500 carries the request's own trace id in its log line, envelope and header;
- the periods `9999-12` and `0001-01` answer 422;
- the web README's Angular upload example subscribes to the request.

Sources:

- Spec: `docs/superpowers/specs/2026-11-27-voice-assistant-design.md` (Part A and section 7)
- Plan: `docs/superpowers/plans/2026-11-27-assistant-gateway.md`
- Runbook: `docs/operations/assistant-gateway.md`

## 1. Decisions made on the owner's behalf

Each ruling says what it costs if the owner disagrees.

- **G1, import check.** The test that `src` never imports `connections_api` inspects the imports
  with `ast`. It does not grep the text, so comments may still cite `apps/api`. Cost if wrong:
  none.
- **G2, dependency pins.** `anthropic` is pinned `>=2.14,<3` and `av` `>=19,<20`. These are the
  latest majors that resolved; the plan's version guesses were out of date. Cost if wrong: a pin
  bump.
- **G3, config and migrations at startup.** `create_app()` loads the config from the settings, and
  the lifespan refuses to start while a migration is pending. Cost if wrong: a small refactor.
- **G4, local test database.** Integration tests run against a dedicated `postgres:17` on port
  54339. CI uses its own service database. Cost if wrong: none.
- **G5, rounding tests and the worst case.**
  - Cost rounding up is proven with fractional-remainder tests.
  - The worst case prices every input token at the dearest of the input, cache-write and
    cache-read rates, so it stays an upper bound for any price table.
  - Cost if wrong: none.
- **G6, NOT NULL columns.** `ledger_entry.kind` and `status` are `NOT NULL` as well as checked.
  Cost if wrong: none.
- **G7, no Claude retries.** The Anthropic client runs with `max_retries=0`, overriding the plan's
  `max_retries=1`. A retry would hide whether a timed-out first attempt had already been billed,
  and could then release its reservation. The calling app retries instead. Cost if wrong: one
  fewer automatic retry on transient errors.
- **G8, audio checks.** These make crafted files unable to under-report their length.
  - An upload must hold exactly one stream, and it must be audio; anything else gets 415.
  - The length is the larger of the decoded samples and the packet span, rounded up.
  - Decoding stops once the length passes the cap, so an oversized file cannot tie up a worker.
  - The price and the ledger `model` use the registry key the provider was resolved by.
  - Cost if wrong: some decode CPU per upload, which the 10 MB cap bounds.
- **G9, widget recording limit.** The widget stops at exactly `max-seconds`. Hosts must set it at
  least 1 s below the gateway's `max_audio_seconds`, because the gateway rounds durations up. Cost
  if wrong: a host that forgets gets a 413 at the limit.
- **G10, smoke script not run.** `scripts/smoke.py` was checked only without a key: a local
  gateway answered 502 and released the entry. **The real-money run (under $0.01) is the owner's
  to do.** Cost if wrong: none.

Also decided during the build:

- **Lazy providers.** They are built on first use, so the app boots without keys, and a missing
  key answers 502 `provider_unavailable`.
- **New error codes.** `model_required`, `provider_required`, `invalid_period` and
  `request_too_large` (413, a body over its route's cap) are new. `provider_not_allowed` is used
  for an unconfigured speech provider.
- **Deploy guard.** The gateway's container update in `deploy.yml` is skipped until the repository
  variable `ASSISTANT_GATEWAY_ENABLED` is `true`. See the runbook for the order.

## 2. Open follow-ups

### Before voice add (Part B) ships the widget

- **Live text direction.** The live span needs `dir="auto"`. Mixed Arabic and Latin text can show
  in the wrong order on a left-to-right page.
- **Screen reader announcements.**
  - Interim updates are re-read by the polite live region, and the final text is not announced.
  - Cancelling a pending microphone prompt is not announced.
  - `aria-pressed` together with a changing label is announced twice.
- **Pressed state in forced-colours mode.** The pressed state is shown by colour only, which
  forced-colours mode loses.
- **Lost text on error.** `unavailable` is terminal on a transient `network` error, and it
  discards any text already heard.
- **README.** It does not say how a host consumes the package. The package is private, has no
  `exports` field, and `dist` must be built first.
- **Lockfile side effect.** The root lockfile now resolves `@angular/build`'s optional `vitest`
  peer. This affects workspace installs only.

### Gateway hardening (can wait; there is no public endpoint)

**Config**
- Duplicate YAML keys silently keep the last value.
- A non-UTF-8 file raises `UnicodeDecodeError` instead of `ConfigError`.
- The schema-error message leaves out the file path.
- A server-speech provider with no `model` is accepted.
- Browser mode silently ignores a `provider`.

**Claude calls**
- The 30 s timeout does not fit `max_output_tokens` near its 64 000 ceiling, especially on
  Opus 5.5. Each timeout keeps counting the full worst case.
- A missing `stop_reason` is treated as a normal finish.
- The effort-capable models are a hard-coded allow-list.
- After a successful provider call, a database error leaves the entry `reserved`. That
  overcounts, which is safe, but the request returns 500 and the log line is lost.

**Routes**
- Failed authentication is never throttled.
- There is no `Retry-After` header.
- `output_schema` has no size limit of its own; only the request body cap (1 MB with the
  default `max_input_chars`) bounds it.
- `language` and `provider` have no length limit.

**Speech**
- Per-minute speech prices are placeholders. Some providers bill by token, so set a conservative
  figure before turning server mode on.

**Ops**
- CI never builds the gateway image, so a build failure would first show up in deploy and block
  the api and web updates.
- The empty key hashes in `.env.example` make a local `docker compose up` crash-loop the gateway.
- An invalid config prints a traceback at import rather than one log line.

**Tests**
- The migrations path inside the wheel is not tested.
- These cases have no tests: one key sent in different header formats, timer edges in the
  widget, and the 60 s boundary.
- The widget's spec files are not type-checked.

**Logging**
- uvicorn's access-log lines are written outside the request, so they carry a process-wide trace
  id rather than the request's.

**Smoke script**
- It uses bare indexing on the usage response.
- A `null` usage value crashes it.
- It loses the verdict if the usage request fails.
- A malformed URL gives a traceback instead of exit 2.

**Known limit**
- A WAV file whose header lies about its sample rate measures short. The provider reads the same
  header, so it would hear the audio sped up.

## 3. Voice-add model trial (spec Part C)

Plan: `docs/superpowers/plans/2026-11-28-voice-add-trial.md`. Owner guide:
`scripts/voice_add_trial/README.md`. The real run (Task 10) is the owner's, because it spends
money and uses the owner's voice.

### Decisions made on the owner's behalf

- **T1, local test databases.** Local runs use dedicated test databases: port 54339 for the
  gateway and 54349 for `apps/api`. Trial code is linted with `apps/api`'s ruff rules. Cost if
  wrong: none.
- **T2, prompt never guesses.**
  - Seniority and `availableFor` are set only when they are said outright. A job, a trade or a
    workplace never sets them.
  - `offers_service` needs a service business, so making or selling goods doesn't count.
  - A title that names a role sets that role: مدير gives manager, and "صاحب شركة/محل" gives owner.
    "صاحبي" and "صاحب القرار" are not ownership.
  - Praise never sets a skill level.
  - An utterance with no information changes nothing, including `declined`.
  - A manual trade or an activity counts as a stated skill. Any other profession is not a skill.
  - Titles such as عم, حاج and أستاذ are dropped from names.
  - Cost if wrong: one prompt edit and a re-run.
- **T3, case expectations.**
  - Case 14's strength passes when it is "strong", or when it is left empty and the reply asks
    for it (`or_ask`).
  - These fields are `any`: case 6 `connectionNote`, case 5 organization and skills, and case 15
    organization and profession. A fill that follows the prompt's rules is plausible for each.
  - `declined` is graded as an exact set. When nothing was or should be declined, declining
    anything counts as invented (it would suppress a later question).
  - Cost if wrong: those fields go unchecked in those cases.
- **T4, accuracy.** Field accuracy counts only fields that should hold a value. Fields expected to
  stay empty are graded through `invented`, which must be 0. Otherwise a model that does nothing
  scored 83%. The name counts as one required item. Cost if wrong: none.
- **T5, what counts as asking.** A reply asks for a field only in a sentence ending in "؟" or "?".
  The keywords are Egyptian Arabic and English, and loose ones such as "تعرف" and "contact" are not
  used. Cost if wrong: a model that asks without a question mark loses `reply_ok`.
- **T6, the runner.**
  - Billed failures are tagged as model failures: `provider_bad_output`, `provider_refused` and
    the new `provider_truncated`. They count as failed turns.
  - Total spend comes from the gateway's usage ledger.
  - The plan shows both the worst case and a rough expected cost.
  - It refuses to overwrite paid results without `--overwrite`.
  - A `--yes` run owns its output directory through `<out>/.run.lock` (created exclusively, with
    the pid and start time, removed when the run ends). A second run or a regrade on that directory
    refuses; a stale lock is cleared by hand. Each checkpoint goes through its own temporary file.
  - A grading exception never loses a paid answer: the row keeps its draft, records the
    exception's class name as `grade_error`, and counts as a model failure.
  - The preflight prices speech at `--speech-price` (default the 0.006 placeholder). The gateway
    bills at its YAML rate; the guide says to set both to the same value.
  - It stops after repeated identical infrastructure errors.
  - Settings run cheapest first.
  - Cost if wrong: an extra flag.
- **T7, what makes a setting ineligible.** A setting can't be picked if it has infrastructure
  errors or turns that never ran. No pick is made from browser transcripts unless every case with
  graded items has one.
  - Turns not run are counted against the plan that `results.json` records (`planned_sources`,
    `planned_browser_cases`, `case_ids`). Only a run that planned no browser extraction is picked
    on written text. A planned setting and source with no rows shows "planned but not run — re-run".
  - A graded case added to `cases.yaml` after the run is unmeasured. `regrade` names it, and it
    counts as a turn not run for every setting.
  - A passing setting is held (no pick) while a cheaper setting is incomplete: a lower measured
    cost, or earlier in matrix order when it has none. Incomplete dearer settings don't hold it.
    This applies on browser rows and to the written-only pick.
  - While browser rows are incomplete and nothing passes, the reason leads with the re-run.
    Server-speech advice needs a complete browser comparison that fails on quality.
  - Cost if wrong: a re-run, or re-recording a few cases.
- **T8, regrading.** `results.json` keeps each parsed answer. It is gitignored and stays local, so
  `regrade` and `report` can recompute the grades and the report for free after any grader or
  expectation change. Cost if wrong: none.
- **T9, longer answers in the trial.** The trial's `eval` output cap is 4000 tokens, because
  thinking shares the cap. Production `person_add` stays at 2000 until the trial shows the real
  maximum. The gateway now returns `provider_truncated` for an answer cut off at the cap. Cost if
  wrong: a higher worst-case estimate.

### Open follow-ups

- **Part B handling of `provider_truncated`:** Part B must treat it like `provider_bad_output`.
- **Part B hardening of `parse_draft`:** cap the length of `dropped` names, cap list lengths and
  dedupe industries and `availableFor`, and reject NUL.
- **Grader: lost strength-ask credit.** It no longer credits "تعرفه كويس؟" or "بتعرفه قد إيه؟", or
  "قريب" with a و in front.
- **Report clarity:**
  - The usage total is month to date.
  - A failing row can print a rounded 90.0%.
- **Recording page:**
  - A Redo whose speech fails keeps the old transcript next to the new audio, with a notice.
  - The `beforeunload` prompt still shows after saving.

## 4. Voice add (spec 8.1 to 8.4, 10 and 11)

Plan: `docs/superpowers/plans/2026-12-03-voice-add.md`. Turning it on:
`docs/operations/assistant-gateway.md`, section 8.

### Decisions made on the owner's behalf

- **V1, off by default.** Voice add is on only when `AG_GATEWAY_URL` and `AG_GATEWAY_KEY` are both
  set and non-blank; `docker-compose.yml` passes the key empty, and the API treats a blank value as
  unset. The API does not `depend_on` the gateway. Cost if wrong: one line in compose.
- **V2, vocabulary in a short transaction.** The route loads the skill and industry vocabulary in
  its own short `db.user_tx` rather than the `admin_tx` dependency, so no transaction stays open
  during the gateway call (up to 45 s). Cost if wrong: none.
- **V3, strength dropped server-side.** When `form.connectedToAdmin` is false, the API removes any
  `strength` from the parsed changes, whatever the model returned. Cost if wrong: a stray strength
  is shown to the admin, who can clear it.
- **V4, upload cap in two places.** `POST /api/v1/assistant/transcribe` has its own 11m Nginx
  location (the other `/api/` routes keep 1m) and a matching 11 MiB guard in the API middleware
  (`shared/body_limit.py`, error envelope 413 `request_too_large`). Cost if wrong: one more Nginx
  location.
- **V5, markers mark real changes only, and are not kept in drafts.** A "Changed by the assistant"
  marker appears only on a field whose value actually changed. Markers are not saved with the
  local draft, so they are gone after a reload. Cost if wrong: the admin loses a hint after a
  reload; the values stay.
- **V6, a locked form refuses changes.** While the form is locked (waiting for Try again or Start
  over) or saving, `applyAssistantChanges` applies nothing and returns false; the panel says
  nothing changed and Send is disabled. Cost if wrong: none.
- **V7, Send disabled while recording.** Cost if wrong: none.
- **V9, a blank reply is not sent back to the model.** When the model answers with an empty reply,
  that turn's reply is left out of the history. The gateway and Anthropic both reject empty
  messages, so keeping it would stop every later turn. Cost if wrong: none.
- **V10, long conversations are trimmed from the oldest turn.** The prompt, the context and the
  messages must fit a budget of 55,000 characters. `person_add.max_input_chars` is raised to 60,000
  to make room for a real vocabulary: at 20,000 it would fail at about 100 skills. If even a turn
  with no history doesn't fit, the answer is 413 `assistant_input_too_large`. If the cap is raised,
  raise the budget in `service.py` with it. Cost if wrong: older turns are forgotten sooner.
- **V11, your edits win over an answer that arrives late.** A field you change while a request is
  running keeps your value. The answer is applied only to fields that are unchanged since it was
  sent. Cost if wrong: none.
- **V12, rows that could never be saved are left out of what the model sees.** Examples are a
  social link that isn't a link, or an empty contact. The form itself is not touched, but if the
  model then returns that list, the unsaveable row disappears from it. Cost if wrong: you may have
  to retype a half-finished row.
- **V8, no auto-send (spec 8.1).** The transcript goes into the text box and the admin presses
  Send. Cost if wrong: one extra tap per utterance.
- **V13, a speech language switch (2026-12-06).** Browser speech hears one language at a time, and
  the trial showed `ar-EG` turns English into Arabic gibberish. A switch next to the mic, عربي /
  English, picks the recogniser's language: Arabic is the status's language when that is an Arabic
  locale (`ar-EG` otherwise), English is `en-US`. It is shown for browser speech only: server speech
  takes its language from the gateway's config (the provider detects it only when none is set). It
  is disabled while the mic listens (the recogniser takes its language when it
  starts), and is remembered on the device in `localStorage` (`assistant.speechLanguage`; Arabic
  when storage is blocked or holds anything else). The model needs no change: it already reads
  both. Cost if wrong: one tap before speaking English. Spoken emails are V14.
- **V14, spoken emails become an address; a guessed spelling is quoted back (2026-12-06).** Browser
  speech heard "noha dot ali at gmail dot com" as "نهى دوت علي الجيميل.com". Rule 7 now reads
  spoken separators in either script (دوت, آت, اندرسكور, ...), maps providers heard in Arabic
  letters (الجيميل is gmail), puts the @ before the provider when no "at" was heard, and writes a
  name heard in Arabic letters in its most common Latin spelling. That is the one value the model
  may spell itself (the owner chose a best guess plus a confirmation over leaving the email out),
  so the reply quotes the address and asks the admin to check it. The trial gained cases 18-20
  and `reply_quotes` (written rows only; a quote of the model's own spelling counts). The prompt's
  example is not case 18, so the trial measures the rule. The exception is stated in rule 7 only:
  a note about it in rule 2 ("Never invent"), in either of two wordings, made the model drop
  stated values too (case 15's industry: 2 of 5 calls with it, 5 of 5 without). Final prompt, two
  Sonnet medium runs on the 20 written cases: 98.0% field accuracy both times, replies 100%, 0
  invented; all four email cases right both times. The reply also quotes an address heard in
  Latin letters (cases 13 and 20), which is harmless. The one failure left is case 3 (a lone
  first name). Cost if wrong: an email to fix by hand, flagged in the reply.
- **V15, Just met strength (2026-12-07, owner's decision).** The card-scan design set a fourth
  connection strength `just_met` (spec §3) for contacts where "I have their details, but they may
  not know who I am" — card givers only. The voice trial measured it on 21 written cases, using
  two Sonnet 5.5 medium runs. Both scored 98.1% field accuracy (required 94.1%), 0 invented
  values, and replies ok 100% and 95.2%. Case 21 set strength correctly in both runs. The only
  failure is case 3 (a lone first name), unchanged. Trial cost about $0.19. Cost if wrong: a
  contact's strength is left unset where the owner did set it.
- **V16, card scan (2026-12-07).** A photo of a business card (up to two images, front and back)
  becomes a draft person through the `person_scan` use case, which shares the connections app's
  caps. From a person's page the same scan updates a saved person. The card prompt is the voice
  prompt plus a card section, so voice add is unchanged.
  - *Card trial (2026-12-07, the owner's two real cards, both on one page and cropped).* Cases:
    card-01 (a Latin business card), card-02 (an Arabic car-dealer card: title م., one number
    marked WhatsApp, a landline, an email, an address) and card-01-update (an update scan over a
    saved person). Sonnet 5.5 medium: 100% field accuracy, 0 invented, $0.0080 a card, at most
    565 output tokens. Sonnet 5.5 low: 94.7%. Haiku 4.5: 73.7% with 2 invented values (a website
    and a city), not fit. So `person_scan` is `claude-sonnet-5-5`, effort `medium`,
    `max_output_tokens` 2000 (the values it started with).
  - *Voice trial on the final prompt.* Sonnet medium, 23 written cases, two runs: 98.2% and
    98.2%, 0 invented. A clause about a secondhand contact (someone the owner heard of but has
    not met) was tried in rule 4 and measurably stopped lone first names being filled in (case 14:
    5 of 5 calls on main, 1 of 5 with the clause; case 22: 5 of 5 against 0 of 5), so it was
    reverted. Rule 4 is main's wording. A secondhand contact may therefore come out `just_met`,
    which is the owner's meaning ("may know nothing about this person"); it is marked and
    editable.
  - *The builder's calls.* The service-role key is held only by the API (`SUPABASE_STORAGE_KEY` on
    `connections-api`); the web container never has it. The bucket `person-cards` is created by
    migration `20261207000003` (private, `image/jpeg` only, 1.5 MB). The thumbnail is made on the
    device. Cards are attached after the person is saved, and a failed attach never fails the
    save. The server accepts JPEG only. A `card_upload` claim marker (`claimed_at`, `card_prefix`)
    means every stored object is covered by the 24-hour sweep, even when a save stops half-way.
    The sweep runs on the scan request, before the gateway call, so it takes at most two expired
    uploads a scan (oldest first): an expired upload goes with the network's next scans, not at
    the 24-hour mark.
    Images are served only through the API, as `data:` URLs, so the CSP is unchanged. Update scans
    merge on the server: items the model dropped are added back, strength is never changed, and
    the notes guard applies. Cost if wrong: a card to re-scan, or a detail to fix by hand.
  - *Done (2026-12-08, the owner's choice).* The Arabic button label is "صوّر كارت"
    (photograph a card): "مسح كارت" could read as "erase a card" (مسح can mean wipe).
  - *Done (2026-12-08).* The date on the notes block ("From the card (YYYY-MM-DD)") is today in
    Cairo (`Africa/Cairo`), not UTC: a scan between midnight and 02:00/03:00 Cairo time showed
    the day before.
  - *Open: card photos a failed delete leaves behind.* Log redaction masks digit runs, so the
    UUIDs in the prefix that `card objects delete failed` logs cannot be read back, and nothing
    retries that delete. For now the reconciliation query in `docs/operations/backup-restore.md`
    finds such folders by hand. Later: log the ids in a form the redaction filter passes, or keep
    failed deletes in a durable retry table that a sweep works through.
  - *For the v0.3 members work.* A member can read the `admin_notes` of the people they created
    (RLS is per row, not per column; see the note in migration `20261119000005`). A card scan now
    puts the card's ID block (national ID, date of birth, blood type) into `admin_notes`, so a
    member who reads a person they created would see it. Decide before members get API access to
    people: hide `admin_notes` from members in the API, or keep the ID block somewhere else.

### Turned on in production (2026-12-05)

Runbook sections 1 to 8, in order:

- **Database:** the `assistant_gateway` role (not a superuser, no `bypassrls`) owns the
  `assistant_gateway` schema; `0001_ledger` is applied. `AG_DATABASE_URL` uses the transaction
  pooler, `aws-1-eu-west-1.pooler.supabase.com:6543`.
- **Caps:** `connections` is capped at $10 a month and $2 a user a day (#21). With Sonnet medium a
  person costs about $0.02, so about 500 people a month.
- **Anthropic:** the key `connections-gateway-prod` is in the `connections-assistant` workspace and
  never expires; the caps and the workspace limit bound the spend. The workspace limit is $16, just
  above this app's $10 and the trial's $5, which share the workspace. Raise it with any cap.
- **bunny.net:** the `assistant-gateway` container runs `ghcr.io/yasserhosny/assistant-gateway:latest`
  with no endpoint, so only `connections-api` reaches it on `127.0.0.1:8100`. Its variables are
  `AG_ENV`, `AG_DATABASE_URL`, `AG_CONNECTIONS_KEY_HASH` and `ANTHROPIC_API_KEY`; it has no health
  checks, like the other two containers. `connections-api` has `AG_GATEWAY_URL` and `AG_GATEWAY_KEY`.
- **Deploy:** the repository variable `ASSISTANT_GATEWAY_ENABLED` is `true`. A manual Deploy run
  updated the gateway container successfully.
- **Check:** the Add person page shows the assistant panel. One typed turn ("ضيف تجربة اختبار،
  مهندس، وعلاقتي بيه عادية") came back through Sonnet: it asked for the name and a phone or
  WhatsApp, set strength to normal, and did not take "تجربة اختبار" as a name. Nothing was saved.
- **Secrets:** the database password and the app key were generated on the owner's machine and
  pasted by the owner; they were never shown in a terminal or in a transcript, and the local copies
  are deleted. Rotating either one follows runbook sections 1 and 3.

Still to watch:

- The bunny.net account balance read $0.06 on the day; a prepaid account that runs dry stops the
  containers.
- The Supabase SQL editor may hold an unsaved tab with the role's `create role ... password` line;
  close it without saving.
- **Cost per turn.** The owner's first production turn cost $0.021 against the trial's ~$0.0045:
  the request carries the network's real vocabulary, and a session's first call writes the prompt
  cache. At $0.02 a turn and about 4 turns a person, the $10 cap covers about 120 people a month,
  not 500. Check a run of consecutive turns in the gateway's logs (`llm call` lines, `cost_usd`)
  before raising the cap or trimming the vocabulary.

### Accepted (2026-12-06)

The owner tested voice add in production with the microphone and accepted it as done. Live:
voice add on Add person (Sonnet 5.5 medium through the gateway, caps $10 a month and $2 a user a
day), the عربي/English switch (V13, #23) and spoken emails (V14, #24).

Not part of this feature, left for later on purpose:

- search and export by voice (a new gateway use case);
- adding someone the admin knows through another person ("connect via Mohamed");
- server speech (OpenAI or ElevenLabs), built and configurable but never run end to end: the
  OpenAI account's billing was not active.

Known weak spots, none blocking: a lone first name ("ضيف كريم") gets a question for the full name
instead of being filled; the trial grader misses "قرب" and "قوي" as asking about strength; and the
deferred minors below.

### Open follow-ups

Deferred minors from the build review, by area:

- **API client:** the `lru_cache` of gateway clients does not close an evicted httpx client; a
  `from None` re-raise keeps `__context__`; `get_gateway` uses `assert` to narrow a type; the
  status route is not rate limited; an `AssistantError` log line is skipped for other failures
  in `person-draft`.
- **Vocabulary:** no test where an alias's category differs from its root's; industry aliases are
  fetched and then discarded.
- **Prompt and parse:** the `_NEVER_CHANGED` comment is wrong or redundant.
- **Upload path:** the body-limit docstring overstates the bounding; `content_type` parameters
  are forwarded to the gateway; the logged byte count is capped at the limit; the middleware cap
  skips non-canonical path forms (Nginx still caps at 11m, and the route 404s without reading);
  "MB" and "MiB" are used loosely; `nginx.conf` has a stale SPA comment.
- **Web form:** `newSkills` is appended even when skills did not change; `applyAssistantChanges`
  returns true when every field was an unchanged echo; the `tslib` tsconfig path has no
  explanatory comment.
- **Panel and widget:**
  - the microphone stays hidden after `budget_exhausted` until a reload (matches spec 10);
  - a recogniser that revises earlier words after a mid-speech edit appends a fragment;
  - a trailing space remains when the interim text shrinks;
  - `withoutSent` compares strings, not words;
  - the widget has no timeout if the recogniser never fires `end` after `stop()`, so Send stays
    disabled until a reload;
  - Start over's reset has no test of its own.
- **Copy:** Arabic style tweak for "تم رفض الوصول".
- **Section 3's Part B items.** `provider_truncated` is handled: the API maps it to 502
  `assistant_failed`. The `parse_draft` hardening in section 3 was not part of this ledger and is
  still open (for instance, `dropped` names are not length-capped).
- **`person_add` is set from the trial report (2026-12-05): `claude-sonnet-5-5`, `medium`, 2000.**
  Written sentences: Haiku 89.4% field accuracy, Sonnet low and medium 97.9%, Opus low 100%, none
  invented. On the owner's recordings (browser Web Speech, `ar-EG`): Haiku 76.6% with 3 invented
  values, Sonnet 83.0% with none, Opus 89.4% with 1. Sonnet medium matched low on accuracy and
  cost (~$0.0045 a turn) with better replies. Nothing passed the 90% browser bar, and the cause is
  speech, not the model: the fully English sentence (case 6) came out as Arabic gibberish (CER
  100%) and a spoken email (case 13) as "نهى دوت علي الجيميل.com". Without case 6, Sonnet scores
  92.9% on the recordings. Open: English and spoken emails by voice (a language switch on the
  microphone, or server speech). Server speech was tried on 2026-12-05 and stopped at the first
  call: the OpenAI account's billing is not active (`billing_not_active`, a 429 that the gateway
  reports as `provider_unavailable`). The owner dropped it for now; nothing was transcribed or
  billed.
- **Linux Chrome hears the system default input.** Web Speech ignores Chrome's own microphone
  choice there, so a silent default (a USB device with no mic) gives "the browser heard nothing"
  while the page's recording is fine. Worth a line in the voice-add help.
