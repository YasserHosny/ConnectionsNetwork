# Assistant Gateway: owner setup and operations

The one-time setup for the Assistant Gateway (`apps/assistant-gateway/`), plus the two things you
do afterwards: change a cap or a model, and read spend. Nothing here is automated. The gateway is
the third container of the Connections bunny.net app (spec sections 6.3 and 6.6), next to
`connections-api` and `connections-web`.

## Order of work

The container is created from an image that only the deploy workflow pushes, so the merge comes
first. The workflow's gateway container-update step is guarded by the repository variable
`ASSISTANT_GATEWAY_ENABLED`, so that merge is green without the container existing yet.

- **Phase A, merge to `main`.** The Deploy workflow builds and pushes `ghcr.io/<owner>/assistant-gateway`
  (`latest` and the commit SHA) and updates the api and web containers. The gateway container
  update is skipped, because the variable is not set.
- **Phase B, the one-time setup:** steps 1 to 5 below, in order: the role and schema, the migrations (run
  from the pushed image), the app key, the Anthropic Console workspace and limit, then the
  bunny.net container with its public endpoint deleted.
- **Phase C, enable the update step.** In GitHub: Settings, Secrets and variables, Actions, **Variables**,
  add the repository variable `ASSISTANT_GATEWAY_ENABLED` = `true`. Then run **Actions, Deploy,
  Run workflow** from `main`. From then on every push to `main` also updates the gateway
  container.
- **Phase D, turn on voice add:** step 8 below, once the gateway container is healthy: size
  `person_add`, give the API its two settings, then check.

Placeholders: `<ref>` is the Supabase project reference, `<owner>` the GitHub account or
organisation (lower case), `<pooler host>` the host the dashboard's **Connect** dialog shows for
the pooler (copy it, do not guess it).

The gateway refuses to start, with a log line naming the cause, when its configuration is invalid
(a bad `config/*.yaml`, or a missing or malformed key-hash variable), or when a migration is
pending.

## 1. Create the database role and schema

The gateway owns one schema, `assistant_gateway`, and nothing else. In the Supabase **SQL editor**
of the hosted project, run:

```sql
create role assistant_gateway login password '<a long generated password>';
grant assistant_gateway to postgres;
create schema assistant_gateway authorization assistant_gateway;
```

The `grant` is needed on Postgres 16 and later: `create schema ... authorization` fails unless the
creating role may `set role` to the named one.

The role gets no `create` on the database, and needs none: the migration runner (step 2) only
creates the schema when it is missing, and here it already exists, owned by the role.

Check the result in the same editor:

```sql
select rolname, rolsuper, rolbypassrls from pg_roles where rolname = 'assistant_gateway';
select nspname, nspowner::regrole from pg_namespace where nspname = 'assistant_gateway';
```

The first must show `rolsuper` and `rolbypassrls` both `false`; the second must show the owner
`assistant_gateway`.

**Delete the saved SQL snippet.** The SQL editor keeps what you run, so remove the snippet that
holds the role password. Keep the password in your password manager; it goes only into the
container's `AG_DATABASE_URL` (step 5). The role is not a superuser and does not bypass row-level
security. The ledger does not use any Supabase table, so it needs no other grant.

`AG_DATABASE_URL` is the **transaction pooler** URL (port 6543), as that role. The role goes in
the user name, like `connections_api` in the deploy checklist, step 4:

```
postgresql://assistant_gateway.<ref>:<password>@<pooler host>:6543/postgres
```

## 2. Run the migrations

They are run by hand, like the API's migrations, and again after any release that adds a file to
`apps/assistant-gateway/migrations/`. From any machine with Docker, using the image the first merge pushed
(if its GHCR package is private, `docker login ghcr.io` first):

The URL holds the role password, so keep it out of the shell history and the process list: read it
without echo, hand it to Docker through a private env file, and delete the file afterwards.

```bash
umask 077
read -rs -p 'AG_DATABASE_URL: ' AG_URL; echo       # paste the step 1 URL; nothing is shown
printf 'AG_DATABASE_URL=%s\n' "$AG_URL" > ag.env   # mode 600 because of the umask
unset AG_URL
docker run --rm --env-file ag.env ghcr.io/<owner>/assistant-gateway python -m assistant_gateway.migrate
rm -f ag.env
```

Only `AG_DATABASE_URL` is needed. It prints `applied: 0001_ledger` the first time and
`no pending migrations` afterwards. Each file runs in its own transaction and is recorded in
`assistant_gateway.schema_migrations`, so a failure leaves the earlier files applied and the
failing one not. If you skip this after a release, the new container refuses to start and its log
names the pending version.

## 3. Make an app key

For each app that calls the gateway. `config/production.yaml` lists one, `connections`; the model
trial's `connections-trial` exists only in `config/local.yaml`, with its own hash variable
`AG_TRIAL_KEY_HASH`:

```bash
python -c "import secrets;print(secrets.token_urlsafe(48))"
```

The output is the **key**. Put it in your password manager now; it is shown only once. Then compute
its **sha256**, reading the key without echo so it never enters the shell history:

```bash
read -rs -p 'key: ' KEY; echo        # paste the key; nothing is shown
printf '%s' "$KEY" | sha256sum | cut -d' ' -f1
unset KEY
```

- The 64-character hash goes in `AG_CONNECTIONS_KEY_HASH` on the gateway container. The name is
  the app's `key_hash_env` value in `config/production.yaml`.
- The key itself goes in the Connections API's environment as `AG_GATEWAY_KEY` (see "Turn on voice
  add" below). It is never stored in the gateway, in the repository or in a log.

Rotating a key is the same steps with a new key: change the hash on the gateway container, then
the key in the caller, and restart both.

## 4. Anthropic Console: a dedicated workspace and a spend limit

This is the backstop outside the code (spec 6.3). If a bug in the ledger let spending run away, the
provider would still stop it.

1. In the Anthropic Console, create a **workspace** only for the gateway.
2. Create the gateway's API key **inside that workspace**. It is `ANTHROPIC_API_KEY` in step 5.
3. Set the workspace's **monthly spend limit just above the sum of the app caps** (the
   `budget.monthly_cap_usd` values in `config/production.yaml`). Not far above: the limit is the
   most a ledger bug can cost.
4. Do the same for the speech provider's key (`OPENAI_API_KEY`) wherever that provider supports a
   spend limit.

Raise the Console limit whenever you raise a cap (step 6), in the same sitting.

## 5. Create the bunny.net container

In the Connections Magic Containers app (the one with `connections-api` and `connections-web`),
add a third container:

- **Name:** `assistant-gateway`, exactly: it must match `BUNNY_GATEWAY_CONTAINER` in
  `.github/workflows/deploy.yml`.
- **Image:** `ghcr.io/<owner>/assistant-gateway`, tag `latest`. Use the same GHCR pull registry as
  the other two if the package is private.
- **Port:** 8100.
- **Delete the public endpoint bunny.net adds for port 8100.** Like port 8000, it is added on its
  own when the container is created: open the container's endpoints and delete it. The gateway is
  reached only from `connections-api` on `localhost:8100`; the app's only endpoint stays the web
  container's CDN endpoint on port 80.
- **Environment variables:**

  | Variable | Value |
  |---|---|
  | `AG_ENV` | `production` |
  | `AG_DATABASE_URL` | the URL from step 1 |
  | `AG_CONNECTIONS_KEY_HASH` | the hash from step 3 |
  | `ANTHROPIC_API_KEY` | the key from step 4 |
  | `OPENAI_API_KEY` | the speech provider's key, once server transcription is used |

  Every app in `config/production.yaml` needs its `key_hash_env` variable, or the container
  refuses to start. `AG_CONFIG_PATH` is baked into the image as `/app/config/production.yaml`; do not set it.
- The app stays at **minimum 1, maximum 1** instance (deploy checklist, step 1 item 3): the
  gateway's rate limits are kept in memory, like the API's.

Check: the container turns healthy (its health check is `GET /healthz` on 8100). From a shell in
the API container, `python -c "import urllib.request as u;print(u.urlopen('http://127.0.0.1:8100/healthz').read())"`
answers `{"status": ...}`. From outside the app, the gateway must not answer at all.

## 6. Changing a cap or a model

Caps, models, effort and prices live in `apps/assistant-gateway/config/production.yaml`. Edit it,
open a PR, merge, and let the deploy run: the config is copied into the image, so a change takes
effect when the new container starts. There is no admin API and no database setting.

- A model named under a use case must have an entry under `pricing`; otherwise the container
  refuses to start. Check a provider's current price before adding one.
- After raising a monthly cap, raise the Console workspace limit (step 4).
- `person_scan` (card scan) is a second use case of the connections app, so it shares that app's
  monthly and per-user caps. Its model and effort come from the card trial of 2026-12-07 (Sonnet 5.5,
  medium effort, 2000 output tokens; follow-ups V16); change them here the same way. `max_images` and `max_image_bytes` bound the photos it accepts.

## 7. Reading spend

Each app reads its own month, with its own key. Run it from the API container's shell, where the
gateway is on localhost and the key is in the environment. The API image has no `curl`; use Python:

```bash
python - <<'PY'
import os, urllib.request
req = urllib.request.Request(
    "http://127.0.0.1:8100/v1/usage?period=2026-11",
    headers={"Authorization": "Bearer " + os.environ["<the variable that holds the key>"]},
)
print(urllib.request.urlopen(req).read().decode())
PY
```

or, where `curl` exists: `curl -H "Authorization: Bearer $KEY" localhost:8100/v1/usage?period=YYYY-MM`.

The answer has the month's settled and reserved dollars, by use case and by end user. Reservations
still open after 15 minutes count at their reserved amount (spec 6.3), so the total can be a little
above what the provider billed, never below.

## 8. Turn on voice add

Voice add (the microphone panel on **Add person**) is off until the Connections API is given the
gateway's address and its app key. Nothing else switches it on. Do this only after steps 1 to 5
are done and the gateway container is healthy.

1. **Size `person_add` first.** Open `apps/assistant-gateway/config/production.yaml`, use case
   `person_add`, and set `model`, `effort` and `max_output_tokens` from the model trial's report
   (`scripts/voice_add_trial/README.md` says how to read it). It is set to `claude-sonnet-5-5`,
   `medium`, 2000 (largest answer 608 tokens). The 2026-12-05 report made no pick: no setting
   reached 90% on the browser transcripts, because speech failed on English and spoken emails.
   The owner chose Sonnet medium from its written-text result (97.9%, nothing invented); see
   `docs/superpowers/assistant-gateway-followups.md`. The trial raised its own cap to 4000 because
   thinking shares the cap, so do not copy 4000 either way: size `max_output_tokens` from the
   report's **max output tokens** column for the chosen setting, with headroom. Too low, and
   answers come back cut off (`provider_truncated`, which the API reports as a 502
   `assistant_failed`). Every model named there needs a `pricing` entry. Leave
   `max_input_chars` at 60000 or above: one turn is the system prompt (about 13 000
   characters), the network's skill and industry labels (about 85 characters a skill), the form,
   and up to ten earlier turns (2 500 characters each). The API trims the oldest turns to keep a
   turn under 55 000 characters; a turn that still does not fit says "That conversation got too
   long" (413 `assistant_input_too_large`). Merge and let the deploy run (step 6): the config is
   baked into the image.
2. **Give the API its two settings.** On the `connections-api` container (bunny.net: the
   container's environment variables; the gateway shares the app's network):

   | Variable | Value |
   |---|---|
   | `AG_GATEWAY_URL` | `http://127.0.0.1:8100` |
   | `AG_GATEWAY_KEY` | the Connections app **key** from step 3 (not its hash) |

   Then restart `connections-api` (or run the Deploy workflow again) so it reads them. Both must
   be set and non-blank; a blank value counts as unset.
3. **Check.** Signed in as the admin, open the web app's **Add person** page: the microphone panel
   shows. Or call `GET /api/v1/assistant/status` with the admin's session: it answers
   `{"available": true, ...}`. Otherwise it answers `available: false`, and `reason` says why:
   `not_configured` means one of the two variables is missing or blank on the API container, and
   `unavailable` that the gateway could not be reached or refused the key. `available: false`
   with `reason: null` (and `speech` and `budget` present) means the month's budget is used up.
   `cards` is true only when the assistant is available and `SUPABASE_STORAGE_KEY` is set on
   `connections-api`; the web app offers Scan card only then, and voice add does not depend on it.
4. **Request size.** Two upload routes take more than 1m: the audio upload (`POST
   /api/v1/assistant/transcribe`, 11m) and the card scan (`POST /api/v1/assistant/card-draft`,
   4m). Nginx allows both already (`infra/nginx/nginx.conf`) and the API enforces the same caps,
   so there is nothing to change. Anything you put in front of Nginx must allow 11 MB and 4 MB
   bodies on those paths.

**Card scan.** Scanning a business card needs nothing more on the gateway side than the
`person_scan` use case in `production.yaml`. The API-side switch comes with the card storage key;
the details are in the card-scan design, `docs/superpowers/specs/2026-12-07-card-scan-design.md`.

**Turn it off.** Unset `AG_GATEWAY_KEY` on `connections-api` and restart that container. The
status route then answers `available: false`, `person-draft`, `transcribe` and `card-draft` answer
503 `assistant_not_configured`, and the web app hides the panel on its next load. The gateway keeps
running; its caps and ledger are unaffected.

**Locally (`docker compose`).** Put the raw key in `AG_GATEWAY_KEY` and its sha256 in
`AG_CONNECTIONS_KEY_HASH` in `.env`, with a provider key, and `docker compose up`. Compose already
points `AG_GATEWAY_URL` at the gateway container; leaving `AG_GATEWAY_KEY` empty keeps voice add off.
