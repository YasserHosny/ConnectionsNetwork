# The voice-add model trial: the owner's steps

This trial decides which Claude model and effort the "add a person by voice" feature uses, and
whether the browser's own speech recognition is good enough or the gateway should transcribe on the
server. You record 20 sentences once (in Arabic, about 12 minutes), then one command runs the models
over them and writes a report.

Everything runs on **your machine**, against a **local** Assistant Gateway and a local Postgres.
Nothing touches the hosted gateway or its ledger. Spec: section 9 of
`docs/superpowers/specs/2026-11-27-voice-assistant-design.md`.

**Where your voice goes.** Your recordings are *stored* only on this machine: `recordings/` and `out/`
are gitignored, so never commit them or attach them anywhere. But the trial does send data to
providers, so be clear about who sees what:

- **Google** hears your voice while you record in step 4: Chrome's Web Speech recognition streams the
  audio to Google's servers. The recorder page itself sends nothing anywhere (it only loads its own
  files), but Chrome does.
- **Anthropic** receives the text: the written sentences and the browser transcripts (never the
  audio), in steps 6 and 7.
- **OpenAI** receives the audio recordings only if you add `--speech openai` (step 7).

`out/results.json` also keeps what each model answered (the fields it filled and its reply), so a
run can be graded again later for free (step 8). It is as private as your recordings. `report.md`
never shows it.

The trial key is read from the environment, never from a command-line argument.

**What it costs.** The plan (step 5) prints the numbers for your own bundle. Expect roughly **$2** for
a full run with recordings (about $1 of it without recordings, because the sentences are then sent
once instead of twice). That figure is **rough**: it counts every byte as a token, and it assumes
the system prompt is cached after each setting's first call, which Haiku does not do for a prompt
under its 4096-token minimum (so Haiku pays the full input rate). Whatever it comes to, you pay no
more than **$5**: the gateway refuses further calls once the trial app has spent
`monthly_cap_usd: 5.00` (the `connections-trial` app in `apps/assistant-gateway/config/local.yaml`).
That is a hard stop, not an estimate.

You need: Docker, `uv`, Python 3, desktop **Chrome** (Web Speech and the recorder are tested there),
a microphone, and an `ANTHROPIC_API_KEY`. An `OPENAI_API_KEY` is optional (step 7).

Run every command from the **repository root**.

## 1. Start a local Postgres and apply the gateway's migrations

Open the terminal that will be your **main shell**: every step but the recorder page's server
(step 4) runs in it, and the `export` below must happen there, because the gateway you start in
step 3 reads `AG_DATABASE_URL` from it. The gateway keeps its spend ledger in Postgres. A throwaway
container on a loopback port is enough:

```bash
docker run -d --name ag-trial-pg -e POSTGRES_PASSWORD=postgres \
  -p 127.0.0.1:54350:5432 postgres:17

export AG_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:54350/postgres
uv run --project apps/assistant-gateway python -m assistant_gateway.migrate
```

The first run prints `applied: 0001_ledger`; a second one prints `no pending migrations`. (Give the
database a few seconds to start if the first try cannot connect.)

## 2. Make the trial key and its hash

The runner sends the **key**; the gateway only knows the **sha256 hash** of it (the same scheme as
`docs/operations/assistant-gateway.md`, step 3). In the **main shell** from step 1 (the recorder
page's server in step 4 gets its own terminal):

```bash
export AG_TRIAL_KEY=$(python3 -c "import secrets;print(secrets.token_urlsafe(48))")
export AG_TRIAL_KEY_HASH=$(printf '%s' "$AG_TRIAL_KEY" | sha256sum | cut -d' ' -f1)
# local.yaml also requires a hash for the Connections app. Any 64-hex value does, but it must
# differ from the trial's (the gateway refuses to start when two apps share a hash).
export AG_CONNECTIONS_KEY_HASH=$(python3 -c "import secrets,hashlib;print(hashlib.sha256(secrets.token_bytes(32)).hexdigest())")
```

`AG_TRIAL_KEY` is the runner's secret and `AG_TRIAL_KEY_HASH` the gateway's: step 3 starts the gateway
without the raw key. These values exist only in this shell: close it, and make new ones next time. Read your Anthropic key without echo, so it never
enters the shell history (add `OPENAI_API_KEY` the same way if you will use step 7):

```bash
read -rs -p 'Anthropic API key: ' ANTHROPIC_API_KEY; echo
read -rs -p 'OpenAI API key (Enter to skip): ' OPENAI_API_KEY; echo
```

Both are shell variables, not exported: only the gateway command below receives them.

Before you rely on a key, the Anthropic Console should have a spend limit on the key's workspace
(`docs/operations/assistant-gateway.md`, step 4): it is the backstop if anything in this trial is
wrong.

## 3. Start the gateway locally

Main shell. It runs in the background and logs to `out/` (gitignored). `env -u AG_TRIAL_KEY` keeps
the raw key out of the gateway process, which needs only the hashes:

```bash
mkdir -p scripts/voice_add_trial/out
env -u AG_TRIAL_KEY AG_ENV=local AG_CONFIG_PATH=apps/assistant-gateway/config/local.yaml \
  ANTHROPIC_API_KEY="$ANTHROPIC_API_KEY" OPENAI_API_KEY="$OPENAI_API_KEY" \
  uv run --project apps/assistant-gateway uvicorn assistant_gateway.main:app \
  --host 127.0.0.1 --port 8100 > scripts/voice_add_trial/out/gateway.log 2>&1 &
sleep 5
curl -s http://127.0.0.1:8100/healthz        # {"status":"ok"}
```

If it does not answer, read `scripts/voice_add_trial/out/gateway.log`: a refusal to start names the
cause (a missing `AG_*` variable, two equal hashes). With `OPENAI_API_KEY` empty, only server speech
(`--speech openai`) is unavailable.

*Docker Compose alternative.* `docker compose up --build assistant-gateway` runs the same gateway in
a container, with the values in `.env` (`AG_ENV=local`, `AG_DATABASE_URL`, `AG_CONNECTIONS_KEY_HASH`,
`AG_TRIAL_KEY_HASH`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`; see `.env.example`). Note that a container
cannot reach a database on the host's `127.0.0.1`, so point its `AG_DATABASE_URL` at a Postgres the
container can reach. The uvicorn command above avoids that.

## 4. Record the 20 sentences (Chrome)

In the **main shell**, make the sentences file:

```bash
mkdir -p scripts/voice_add_trial/out scripts/voice_add_trial/recordings
uv run --project apps/api python -m scripts.voice_add_trial.cases --json \
  > scripts/voice_add_trial/out/cases.json
```

Then, in a **second terminal** (it needs no secrets, and it stays running), from the repository root:

```bash
python3 -m http.server 8765 --bind 127.0.0.1 --directory scripts/voice_add_trial
```

Keep the main shell for the later steps: it holds the key and the gateway job. (`localhost` matters:
Web Speech needs a secure context, and `localhost` counts as one.) In **desktop Chrome** open
**http://localhost:8765/record.html**. The page is in Arabic (English in brackets); it shows one
sentence at a time.

1. Allow the microphone when Chrome asks.
2. Press **Record** (تسجيل), read the sentence aloud the way you would say it to the app, press
   **Stop** (إيقاف). The page shows what Chrome heard, and you can play your take back.
3. Wrong take, or Chrome misheard badly because of noise: **Redo** (إعادة). Do not "fix" a
   mishearing by speaking unnaturally: the trial is measuring exactly this.
4. **Next** / **Back** move between sentences. "3 / 20 recorded" is your progress; you can stop and
   continue in the same tab, but the takes live only in the page's memory: **do not close or reload
   the tab before saving**.
5. When all 20 are done press **Save bundle** (حفظ الملف). Chrome downloads `bundle.json`; move it:

   ```bash
   mv ~/Downloads/bundle.json scripts/voice_add_trial/recordings/bundle.json
   ```

   If you save a second time (after more takes), Chrome names the new file `bundle (1).json`. Delete
   the old `~/Downloads/bundle.json` first, or move the newest one:
   `mv "$(ls -t ~/Downloads/bundle*.json | head -1)" scripts/voice_add_trial/recordings/bundle.json`.

If a sentence shows "no transcript: the audio is kept" (Chrome's recognition failed, usually
`network`), the audio is still saved, and the report lists that case under its missing transcripts.
**Redo it until Chrome shows a transcript**: the report makes no browser pick while any case with
something to grade has no browser transcript. It says "N cases have no browser transcript —
re-record them, or try server speech" instead, and shows the written-text result as information
only. (A Redo that gets no transcript keeps the one you had, with the new audio.)

Cases 6, 12 and 13 carry Latin-script content (an English sentence, a LinkedIn address, an email
address). Chrome listens in Egyptian Arabic (`ar-EG`), so it may mangle those parts. That is what the
trial measures, so do not respell them: if a model fails one of them only on browser transcripts, the
report shows that case's browser error rate next to it, and a high one points to server speech, not
to the model.

Stop the page's server (Ctrl+C in the second terminal, then close it) once the bundle is saved.

## 5. Plan: see the cost before spending anything

```bash
uv run --project apps/api python -m scripts.voice_add_trial.run \
  --bundle scripts/voice_add_trial/recordings/bundle.json
```

Without `--yes` the runner sends nothing and exits 0. It prints the number of calls, a **worst case**
and an **expected** cost:

- the **worst case** assumes every call uses its largest possible input and output. It can be higher
  than $5, and that is fine: it is an upper bound, not a forecast;
- the **expected** cost is a rough estimate with the system prompt cached after each setting's first
  call. This is the number to compare with your budget.

Whatever the plan says, the gateway enforces the $5 trial cap on every call. A run that reaches it
stops early, is marked **Incomplete**, and still writes its results and report (the settings run
cheapest first, so the cheap ones are whole).

## 6. A first, cheap check

Before the full run, try one model on the written sentences only (no bundle, so no browser
transcripts: 20 calls, about $0.1):

```bash
uv run --project apps/api python -m scripts.voice_add_trial.run --yes --matrix haiku
```

Then open `scripts/voice_add_trial/out/report.md`. You should see a table with one row, no errors,
and a **Spend** section with a usage total from the gateway. If you see errors, fix them now, while
it is cheap:

- `auth.unauthenticated` (the runner stops at once): the key and its hash do not match. Redo step 2
  in this shell and restart the gateway (step 3).
- `unreachable`: the gateway is not running. Read `scripts/voice_add_trial/out/gateway.log` and redo
  step 3.
- `provider_unavailable`: the gateway runs but cannot reach Anthropic, usually because it was
  started without `ANTHROPIC_API_KEY` or with a wrong one. Check the key (step 2) and
  `scripts/voice_add_trial/out/gateway.log`, then restart the gateway (`kill %1`, step 3). After five
  identical errors in a row the runner stops on its own, marked incomplete.

This run leaves a `results.json` behind, which is why the full run in step 7 uses `--overwrite`.

## 7. The full run

```bash
uv run --project apps/api python -m scripts.voice_add_trial.run \
  --yes --overwrite --bundle scripts/voice_add_trial/recordings/bundle.json
```

It tries the four settings from the plan (`haiku`, `sonnet-low`, `sonnet-medium`, `opus-low`), each on
every sentence as written and as Chrome heard it. It takes **10–20 minutes** (the calls run one at a
time) and rewrites `results.json` after every call. Add
`--matrix sonnet-low,opus-low` to run fewer settings.

While it runs it holds `out/` with a lock file, `out/.run.lock`: a second run (or a regrade) on
the same directory refuses to start, so two runs never overwrite each other's paid answers. Use
another `--out` for a parallel run. If a run was killed and left the lock behind, the refusal says
how to clear it (check that no run is going, then delete the file).

**Server speech (recommended when you have an OpenAI key).** Add `--speech openai` to this first
full run to also send each recording to OpenAI's transcription through the gateway, so the report
compares its error rate with Chrome's from the start (20 short calls, about $0.13 at the placeholder
price). Do this only with `OPENAI_API_KEY` set in step 2, and after checking OpenAI's current
per-minute price. Two numbers use it, and both start at the placeholder `0.006`:

- the gateway **bills** each speech call (and counts it against the $5 cap) at
  `pricing.speech.openai` in `apps/assistant-gateway/config/local.yaml`. Change it there and
  restart the gateway (`kill %1`, then repeat step 3);
- the runner's **plan** (the run without `--yes`) estimates speech at `--speech-price` (USD per
  minute; it does not read the gateway's file). Pass the same value, for example
  `--speech openai --speech-price 0.006`, so the estimate matches what the gateway will charge.

## 8. Read the report

Open `scripts/voice_add_trial/out/report.md`. It holds counts, field names, case numbers and gateway
error codes only: never what you said and never what a model answered.

- **Pick.** The section "Pick" names the cheapest model and effort with no invented fields, no
  overwritten fields and at least 90% field accuracy on **browser** transcripts, with the cost per
  case. That is your answer for step 9. It needs a browser transcript of every case with something
  to grade.
- **"N cases have no browser transcript — re-record them, or try server speech".** Chrome gave no
  transcript for those cases, so there is no browser pick. Re-record them (step 4, then step 7
  again), or measure server speech as below. The written-text result is shown as information only.
- **"try server speech".** Nothing passed on browser transcripts, but a setting did on written text:
  the models are fine and Chrome's recognition is the weak link. The reason names that written-text
  setting: it is the model and effort to use with server speech. If your full run did not include
  `--speech openai`, measure speech cheaply (about $0.35), into `out/speech/` (gitignored with
  `out/`) so your first results stay:

  ```bash
  uv run --project apps/api python -m scripts.voice_add_trial.run --yes \
    --bundle scripts/voice_add_trial/recordings/bundle.json \
    --speech openai --matrix haiku --out scripts/voice_add_trial/out/speech
  ```

  Pick server mode in step 9, with the named setting, if OpenAI's error rate in that report's
  **Speech** table is clearly lower than the browser's.
- **Failing cases.** Each failing case lists the fields it got wrong and, when the reply missed a
  question or asked one it should not, which (by field, never the reply itself). Each failing
  browser case shows its browser error rate (CER). A case that fails
  only on browser transcripts with a high CER (cases 6, 12 and 13 are the likely ones) is a speech
  problem, not a model one.
- **Max output tokens and Truncated.** The most output a call used, thinking included, and how many
  answers were cut off at the trial's 4000-token cap. Step 9 sizes the production cap from it.
- **"Nothing passes on browser transcripts or on written text".** The report lists the failing cases by
  field. That is a prompt or model problem to bring back to the team, not something to configure.
- **Incomplete / "re-run".** The run stopped before finishing (the cap, the gateway stopped
  answering, or it gave the same error five times in a row: fix that one first, as in step 6), and
  a setting with turns not run is not eligible for the pick. "browser extraction planned but not
  run — re-run" means the run stopped before that setting's first browser call: the written
  result alone is never the pick of a run that planned browser transcripts. While anything is
  incomplete and nothing passes, the reason starts with "The browser comparison is incomplete —
  re-run": re-run before thinking about server speech. A passing setting is not picked while a
cheaper one is incomplete ("… passes, but the cheaper … was not measured whole — re-run before
choosing"): the cheaper one might have passed. The $5 cap is monthly and
  already partly spent: either raise `connections-trial` `monthly_cap_usd` in `local.yaml` (placeholder
  value; restart the gateway, step 3) or start from a fresh ledger: `docker rm -f ag-trial-pg`, step 1
  again, then **restart the gateway** (`kill %1`, step 3), since it holds a connection to the old
  database. Then re-run.
  `--overwrite` *replaces* `results.json`, and the report and the pick are made from that file alone.
  So re-running only the unfinished settings drops the earlier ones from the report. Either copy
  `out/results.json` aside first and compare the two reports yourself, or (simplest) re-run the
  **whole** matrix on a fresh ledger.
- **Spend.** The usage total at the end is the gateway's own count for the month. It is the true
  figure, including calls where a model answered unusably (which providers still bill).

**Changed `cases.yaml` or the grader?** Grade the stored answers again, with no calls and no cost;
it rewrites `results.json` and `report.md`:

```bash
uv run --project apps/api python -m scripts.voice_add_trial.regrade scripts/voice_add_trial/out/results.json
```

It measures the cases, not the models: when a change alters what a model was given (a sentence, or
an expectation that a later case starts from), the report names those cases under "Inputs changed",
and only a re-run measures them. A case **added** to `cases.yaml` since the run was never sent to
a model: the report names it under "Cases added since the run", and when it has something to
grade no setting is eligible until a re-run. To rebuild `report.md` alone, run
`python -m scripts.voice_add_trial.report` on the same file the same way.

## 9. Apply the result

1. In `apps/assistant-gateway/config/production.yaml`, under `apps.connections.use_cases.person_add`,
   set `model` and `effort` to the pick (for `claude-haiku-4-5` leave `effort` as it is: it is ignored
   by models without effort), and set `speech` to `{mode: browser, language: ar-EG}`, or, when server
   speech won, `{mode: server, provider: openai}` (the provider needs its entry under `providers`
   and a price under `pricing.speech`). Set `max_output_tokens` with room above the report's
   **Max output tokens** for the picked setting (it is 2000 now; thinking shares it), and above
   that if any of its answers were **Truncated**.
2. Commit that change (a normal PR, as in `docs/operations/assistant-gateway.md`, step 6). Do not
   commit anything from `out/` or `recordings/`.
3. Note the numbers (the picked setting, its accuracy and cost per case, and the speech result) in
   `docs/superpowers/assistant-gateway-followups.md`.

## Card trial

The same runner measures the card scan (photos of a business, job or ID card in, the Add person
form out), to choose the model of the gateway's `person_scan` use case. It needs steps 1-3 above
(local Postgres, the trial key, the gateway with `ANTHROPIC_API_KEY`), and nothing from steps 4-5
(no recordings).

**Where the photos go.** Put the owner's card photos (JPEG, one or two per card, front first) in
`scripts/voice_add_trial/cards/`, next to a `cards.yaml` that describes them. The folder is
gitignored: it holds real people's data, so it stays on this machine. The photos are sent to the
gateway and on to Anthropic when you run with `--yes`, and nowhere else; `out/results.json` keeps a
hash of them, never the images, but it does keep what each model read from the cards (the parsed
answers), so treat `out/` like the photos.

**Resize the photos first.** A phone photo is 2-6 MB, and the gateway's eval use case refuses an
image over 1 500 000 bytes (the run would stop on 413s), so the runner refuses such a photo up
front, naming the file. Pillow is not a project dependency; use it for this one step:

```bash
uv run --project apps/api --with pillow python -m scripts.voice_add_trial.resize_cards scripts/voice_add_trial/cards
```

For every `.jpg`, `.jpeg`, `.png`, `.webp`, `.heic` and `.heif` file directly in the folder (add
`--with pillow-heif` for HEIC) it writes a JPEG with the longest side at most 1600 px, the EXIF
orientation applied and a white background behind any transparency, trying quality 85, 75, 65 and
55 and shrinking by x0.8 until it is within the limit. A JPEG already small enough is left alone,
any other JPEG is replaced in place, and another type becomes `<name>.jpg` beside the original.
It prints only file names and sizes and touches nothing outside the folder. Name the files in
`cards.yaml` after the converted `.jpg`.

**`cards.yaml`.** The same format as `cases.yaml` (a `vocabulary` and `cases` with an `expect` per
form field), with `images` instead of `say`. [`cards.example.yaml`](cards.example.yaml) is a
fictional case showing every field. In short:

```yaml
vocabulary: {skills: [], industries: []}
cases:
  - id: card-01
    images: [card-01-front.jpg, card-01-back.jpg]   # relative to this folder; JPEG; one or two
    mode: add                                   # or update, with start_from: a saved person
    expect:
      nameLatin: ["Karim Samir"]
      contacts: [{kind: phone, value: "+201001234567"}]
      adminNotes: {contains: ["From the card"]}
      # ...every other form field: a list of acceptable values, `empty` (not printed on the
      # card: the model must not invent it) or `any`
```

Give cards neutral ids (`card-01`, `business-ar-1`), not a real person's name: case ids and field
names appear in `report.md`. A card case has no `say` and no `history_reply`. For `mode: update`, `start_from` names an earlier
case whose `expect` is the person already saved (it can be a case without photos: it is never
sent, it only gives the update its start). A photo that is missing, or not a JPEG, stops the run
before any call, naming the case and file.

**Run it** (the plan first, without `--yes`, to see the cost with the photos counted):

```bash
AG_TRIAL_KEY=$(cat scripts/voice_add_trial/out/.trial-key) uv run --project apps/api python -m scripts.voice_add_trial.run --matrix haiku,sonnet-low,sonnet-medium --cards scripts/voice_add_trial/cards/cards.yaml
```

That also runs the 23 voice cases (written) for each setting. Add `--cards-only` to run just the
cards, and `--yes` to really send. Each card is one call per setting, with the card prompt and the
photos as image blocks. A photo costs about width x height / 750 tokens after scaling to 1568 px
on its longest side (the plan counts that), so a two-sided card is a few thousand tokens.

The report gets its own **Card extraction** table and **Card pick** (the same rule as the voice
pick: the cheapest setting with invented 0, overwritten 0 and field accuracy >= 90%), apart from
the voice results. If you correct an expectation in `cards.yaml` after seeing a run, grade the
stored answers again, free: `... regrade out/results.json --cards scripts/voice_add_trial/cards/cards.yaml`.

When done, delete `scripts/voice_add_trial/cards` with the rest (see Clean up).

## Clean up

```bash
kill %1                                   # the gateway (main shell, where you started it)
docker rm -f ag-trial-pg                  # the trial's Postgres and its ledger
rm -rf scripts/voice_add_trial/recordings scripts/voice_add_trial/out scripts/voice_add_trial/cards   # your voice and card photos, when you are done
```

Stop the page's server in the second terminal (Ctrl+C) if it still runs. Then close the main shell, or `unset AG_TRIAL_KEY AG_TRIAL_KEY_HASH AG_CONNECTIONS_KEY_HASH ANTHROPIC_API_KEY OPENAI_API_KEY`.
