# First deploy checklist (owner-run)

The one-time setup that connects the repository to hosted Supabase, GitHub Container Registry
(GHCR) and bunny.net Magic Containers. Nothing here is automated, and none of it was done by the
agent that wrote this file. After it, every push to `main` redeploys through
`.github/workflows/deploy.yml`.

The Assistant Gateway, the third container of the bunny.net app, has its own one-time setup:
`docs/operations/assistant-gateway.md` (its first section gives the order: merge first, then
the setup, then enable the gateway update step with a repository variable). Voice add, which
needs the gateway, is off until you follow its section 8, "Turn on voice add".

Work top to bottom. Each step ends with how to check it. Steps 2, 4 and 5 end with smoke tests that
need a running stack; those are run after step 9 (marked below).

Placeholders: `<ref>` is the Supabase project reference, `<owner>` the GitHub account or
organisation (lower case), `$SESSION_URL` the **session pooler** connection string (port 5432,
user `postgres.<ref>`), used for migrations and the bootstrap only. The API uses the **transaction pooler** (port 6543) as `connections_api` (step 4).
`<pooler host>` is the host the dashboard's **Connect** dialog shows for the pooler; copy it, do not
guess it: it varies by project (the first deploy's was `aws-1-eu-west-1.pooler.supabase.com`, not
`aws-0-...`).

## 1. GHCR, GitHub secrets and the bunny.net app

The images are `ghcr.io/<owner>/connections-api` and `ghcr.io/<owner>/connections-web`, tagged
`latest` and with the commit SHA. The container names `deploy.yml` updates are `connections-api`
and `connections-web` (the `BUNNY_API_CONTAINER` / `BUNNY_WEB_CONTAINER` values at the top of the
workflow); the containers must be created with exactly these names.

1. GitHub Environment `production`, created **before the first run** (a run that names a missing
   environment creates it with no branch rule): Settings, Environments, New environment.
   `deploy.yml`'s job runs in it, and only from `main` (`if: github.ref == 'refs/heads/main'`),
   because a manually started run can otherwise be pointed at any branch by anyone with write
   access, and would push `latest` and use the bunny.net key.
   - Deployment branches and tags: **Selected branches and tags**, add the rule `main`.
   - Environment secrets (not repository secrets, so no other workflow or branch can read them):
     `BUNNY_API_KEY` (bunny.net account API key) and `BUNNY_APP_ID` (the app's id). The app id
     exists only after item 3, so add that secret then.
   - Optionally add yourself as a required reviewer. This is for `production` only: the nightly
     backup workflow has its own `backup` environment (backup-restore.md), which must **never**
     have required reviewers, or a scheduled run waits for an approval that never comes and no
     backup is taken.

   `GITHUB_TOKEN` is provided by Actions.
2. The images do not exist until the workflow has run once. Run **Actions, Deploy, Run workflow**
   **from `main`** (the branch selector in the dialog). It builds and pushes both images, then its
   deploy steps fail because the app and containers are not there yet (and `BUNNY_APP_ID` is not
   set). That first failure is expected.
3. In bunny.net create **one Magic Containers app** with **two containers** in it, `connections-api`
   (port 8000) and `connections-web` (port 80), pulling the two images above. Only the web
   container's port 80 may be published as the app's endpoint. **Never publish port 8000**: the API is
   reached only through Nginx, and uvicorn trusts forwarded headers from localhost. **The bunny.net
   form adds a public endpoint for port 8000 on its own** when the API container is created: open
   the API container's endpoints and delete it, so the app's only endpoint is the web container's
   CDN endpoint on port 80. Then add
   `BUNNY_APP_ID` to the `production` environment's secrets and run the workflow again, from `main`.

   Scaling: set the app to **minimum 1, maximum 1** instance. The rate limits (SlowAPI) are kept in
   the API's memory, so a second instance would double every limit and split the counts.
4. Registry: if the GHCR packages are private, add a GHCR pull registry in bunny.net (a GitHub
   token with `read:packages`) and select it for both containers (needed already when creating
   them in item 3). Alternatively make both packages public.
5. Custom domain: in your DNS provider, a **CNAME** from the site's name (e.g. `connections`) to the
   app's CDN address, **`mc-<id>.b-cdn.net`**. Not the `mc-<id>.bunny.run` name, which bunny.net
   also shows: its custom-hostname check accepts only the `b-cdn.net` target. Once public DNS
   returns the `b-cdn.net` name, add the hostname in bunny.net and press **Verify & Activate SSL**
   (Let's Encrypt).

Verify: the second workflow run is green, and the bunny.net dashboard shows both containers on the
commit SHA tag, one instance, and a single endpoint (port 80). `https://<site>/api/v1/health`
answers 200 over the custom domain. Also check the guard: starting the workflow from any other branch shows the deploy job as
skipped.

## 2. Hosted Supabase: pg_trgm, then the migrations

The Free plan allows **two active free projects per owner, counted across all organisations**: a
new organisation does not help. If you are at the limit, pause another project first (its data is
kept) or upgrade.

The SQL in this and the following steps runs in the Supabase SQL editor, or through
`psql "$SESSION_URL"`.

**Before the migrations**, check where `pg_trgm` lives. The tag autocomplete calls
`public.similarity(...)` and an index uses `gin_trgm_ops`; hosted Supabase likes to install
extensions into the `extensions` schema, where `public.similarity` does not exist.

```sql
select e.extname, n.nspname as schema
from pg_extension e join pg_namespace n on n.oid = e.extnamespace
where e.extname = 'pg_trgm';
```

- No row: fine, the first migration installs it into `public`.
- `public`: fine.
- Any other schema: `alter extension pg_trgm set schema public;` and check again. (The first
  migration refuses to run while pg_trgm sits elsewhere, with this same hint.)

Then, from the repository root, with the Supabase CLI, against the **session pooler**:

```bash
supabase migration up --db-url "$SESSION_URL"
```

Never run migrations from the deploy workflow and never through the transaction pooler (it does not
keep session state). Verify: `supabase migration list --db-url "$SESSION_URL"` shows all twelve
migrations (`20261119000001` to `20261207000003`) as applied, locally and remotely, and:

```sql
select public.similarity('ahmed', 'ahmad');   -- a number, not an error
```

**Upgrades after the first deploy: apply a new migration before the merge.** A release that adds a
migration must have it applied and verified on the hosted database **before** the merge to `main`:
the merge deploys the API at once, and the deploy workflow never runs migrations. Run
`supabase migration up --db-url "$SESSION_URL"` as above, then `supabase migration list --db-url
"$SESSION_URL"` and check the new version shows as applied remotely, and only then merge. The
current example is the card-scan release: `20261207000002_person_cards.sql` (the `card_upload` and
`person_card` tables) and `20261207000003_person_cards_bucket.sql` (the private `person-cards`
storage bucket) must both show as applied remotely before the merge. If the API goes live first,
a card scan or a card save fails, because the tables and the bucket do not exist yet, and so does
deleting any person: the delete reads `person_card` to find the person's card photos, so it answers
HTTP 500 until the table exists. After the
migrations, open the Supabase dashboard (Storage) and check that the `person-cards` bucket exists
and is **private** (not public; image/jpeg only, 1.5 MB limit). The earlier example was
`20261207000001_just_met_strength.sql` (the fourth strength, `just_met`): if the API goes live
first, saving a `just_met` connection fails with HTTP 500 (the `::connection_strength` cast in
`people/service.py` meets an enum value that does not exist yet).

**Rollback: never to an image older than the release that added a stored value.** Once any
`just_met` connection is saved, rolling the API back to an image older than the `just_met` release
breaks search and paths for the whole network, not only for that person: `graph/loader.py` converts
every stored strength through the `Strength` enum and raises on a value it does not know. After this
release the rollback target must be this release or later. If a later release is bad, fix forward
(or roll back to a release that already knows `just_met`); do not roll back past it.

Smoke test **after step 9**, once the stack is up: signed in as the admin (aal2), open the app's tag
field, or call `GET /api/v1/tags?kind=skill&q=a`, and expect 200 with a list; then, with a
contributor link from step 8, `GET /api/v1/contribute/tags?kind=skill&q=a` with the
`X-Contributor-Token` header and expect 200 (`kind` is required: without it the answer is 422) (the
web page does this when a contributor types a tag).

## 3. Turn off the Data API and GraphQL

Nothing in this project uses Supabase's Data API (PostgREST) or GraphQL: the web app talks to
Supabase for sign-in only, and the API connects to Postgres itself. Left on, they serve every table
in `public` to anyone holding the anon key (it ships in the web app) plus a session, past the API's
checks and rate limits. RLS still holds there (the admin policies require `aal2` in the token), but
it must not be the only wall.

1. Project Settings, **Data API**: turn the Data API **off**. If the dashboard only offers the
   exposed-schema list, remove **`public`** (and `graphql_public`) from **Exposed schemas** and save.
2. Database, Extensions: **disable `pg_graphql`** (`drop extension if exists pg_graphql;` does the
   same).

Verify, with the anon key:

```bash
ANON=<the project's anon key>
curl -s -o /dev/null -w '%{http_code}\n' -H "apikey: $ANON" "https://<ref>.supabase.co/rest/v1/person?select=id"
curl -s -H "apikey: $ANON" -H 'content-type: application/json' \
  -d '{"query":"{ __typename }"}' "https://<ref>.supabase.co/graphql/v1"
```

The first must not be `200` (a disabled Data API answers 404, or an error naming the exposed schemas);
the second must not return `{"data":...}`. A `200` with `[]` from the first means `public` is still
exposed: RLS hid the rows, but the table is reachable.

## 4. The API's database login: `connections_api`

The API never connects as `postgres`: the owner bypasses row-level security, so one query that
escaped the API's per-request transaction would read everything. Migration `20261119000009` creates
`connections_api`: NOLOGIN, no privileges of its own, allowed only to `set role authenticated`
(admin requests, under RLS) and `set role contributor_api` (contributor links). `postgres` stays the
role for migrations, `bootstrap_admin.py` (step 8) and the nightly backup.

Give it a login with a generated password (keep it in your password manager; it goes only into the
container environment of step 9):

```sql
alter role connections_api login password '<a long generated password>';
```

Verify:

```sql
select rolname, rolcanlogin, rolinherit, rolbypassrls, rolsuper
from pg_roles where rolname in ('connections_api', 'contributor_api');
-- connections_api: rolcanlogin true, rolinherit false, rolbypassrls false, rolsuper false
-- contributor_api: rolcanlogin false

select r as role,
       pg_has_role('connections_api', r, 'SET')   as can_set,
       pg_has_role('connections_api', r, 'USAGE') as inherits
from unnest(array['authenticated', 'contributor_api', 'anon', 'service_role', 'postgres']) as r;
-- authenticated and contributor_api: can_set true, inherits false; the other three: both false
```

If `can_set` is false for `authenticated` or `contributor_api`, run
`grant authenticated, contributor_api to connections_api with inherit false, set true;` (it is what
the migration does; it needs the `postgres` role). PG 16 and later split membership from the right
to `set role`.

No other role may be able to become `contributor_api`:

```sql
select r as role, pg_has_role(r, 'contributor_api', 'MEMBER') as member
from unnest(array['anon', 'authenticated', 'service_role', 'authenticator']) as r;
-- all four rows: member = false
```

The connection string for step 9 is the transaction pooler's, with the role in the user name:
`postgresql://connections_api.<ref>:<password>@<pooler host>:6543/postgres`. Check it once from a
machine with `psql`:

```bash
psql "postgresql://connections_api.<ref>:<password>@<pooler host>:6543/postgres" \
  -c 'select 1' -c 'select count(*) from public.person'
# select 1 answers 1; the count is refused: permission denied for table person
```

Smoke a contributor submission end to end **after step 9**: create a link (step 8 gives you the
admin), open `https://<site>/c#<token>` in a private window, submit a person, and confirm that the
person shows up in the admin's lists. Together with the admin's lists loading, that proves the API
works under `connections_api` (both role switches).

## 5. SECURITY DEFINER functions bypass RLS on hosted

The contributor functions and the sign-in token hook read tables the caller cannot. That works only
if the function owner bypasses RLS (the `postgres` role does, being the table owner with
`bypassrls`):

```sql
select p.proname, pg_get_userbyid(p.proowner) as owner, r.rolbypassrls
from pg_proc p
join pg_namespace n on n.oid = p.pronamespace and n.nspname = 'public'
join pg_roles r on r.oid = p.proowner
where p.prosecdef;
-- every owner is `postgres`, rolbypassrls = true
```

The end-to-end proof is the pair of checks that need a running stack: the contributor submission of
step 4, and a successful admin sign-in whose access token carries `network_id`, `member_role` and
`person_id` (step 7). Either failing means the owner does not bypass RLS.

## 6. Verify: no excess privileges for `anon` and `authenticated`

Hosted Supabase's default privileges give `anon` and `authenticated` ALL on new tables, `TRUNCATE`
included (it ignores RLS and would empty a table for any signed-in user), and EXECUTE on new
functions. The migrations take that back (`20261119000003_rls.sql`, `revoke` and
`alter default privileges`); this step only checks it.

```sql
select grantee, table_name, privilege_type
from information_schema.role_table_grants
where table_schema = 'public' and grantee in ('authenticated', 'anon')
  and privilege_type not in ('SELECT', 'INSERT', 'UPDATE', 'DELETE')
union all
select grantee, table_name, privilege_type
from information_schema.role_table_grants
where table_schema = 'public' and grantee = 'anon';
-- no rows

select p.proname, has_function_privilege('anon', p.oid, 'execute') as anon,
       has_function_privilege('authenticated', p.oid, 'execute') as authenticated
from pg_proc p join pg_namespace n on n.oid = p.pronamespace and n.nspname = 'public'
where p.proname in ('custom_access_token_hook', 'contribute_person', 'contributor_link_info',
                    'contributor_tag_suggest', 'merge_persons', 'upsert_tag');
-- anon false everywhere; authenticated true only for merge_persons and upsert_tag
```

Any row in the first query means a migration did not apply as written: stop and find out why before
going on. (`service_role` is never used on a request path, so its grants are not what protects the
data.)

## 7. Supabase Auth settings (dashboard)

Authentication in the project dashboard:

- Sign In / Providers, Email: **turn off "Allow new users to sign up"** (the app has no
  self-registration; users are created by the owner).
- Multi-Factor: **TOTP enabled** (enrol and verify).
- Policies: **minimum password length 12 or more**; **"Secure password change" on**.
- Hooks, Customize Access Token (JWT) Claims: enable it and choose the Postgres function
  **`public.custom_access_token_hook`**.
- URL Configuration: **Site URL** = the site's public origin (e.g.
  `https://connections.example.com`), and **Redirect URLs** = that origin only (remove
  `localhost` entries). Password-reset and invite emails link there; any other origin would receive
  the one-time token.

Verify: sign-up through `POST https://<ref>.supabase.co/auth/v1/signup` is refused; after step 8 the
admin's access token (decode it at jwt.io or with `cut -d. -f2 | base64 -d`) has `network_id`,
`member_role` and `person_id`, and `aal: aal2` once TOTP is verified. A token without
`network_id` means the hook is not registered: the app then looks empty rather than broken.

## 8. Create the admin and bootstrap the network

1. Dashboard, Authentication, Users, **Add user**: the admin's email and a password of 12 or more
   characters (auto-confirm).
2. Bootstrap the network from the repository root, against the **session pooler** with the owner's
   connection string (the script bypasses RLS on purpose; it needs the database owner):

   ```bash
   DATABASE_URL="$SESSION_URL" uv run --project apps/api python apps/api/scripts/bootstrap_admin.py \
       --email admin@example.com --name-ar "الاسم" --name-latin "Name"
   ```

   Run it once. It is idempotent: a second run prints "already bootstrapped" and exits 0.
3. Sign in to the deployed site as the admin and **enrol TOTP** when asked (QR code, then the
   6-digit code). Admin pages and endpoints need `aal2`.

Verify: the admin lands on the search page after the TOTP step, and the lists load (not an empty,
silent page).

## 9. Container environment

Set these on the containers in the bunny.net app (never in the repository or in the images):

| Container | Variable | Value |
| --- | --- | --- |
| `connections-api` | `DATABASE_URL` | the **transaction pooler** (port 6543) as `connections_api` (step 4): `postgresql://connections_api.<ref>:<password>@<pooler host>:6543/postgres`. Never `postgres` |
| `connections-api` | `SUPABASE_URL` | `https://<ref>.supabase.co` |
| `connections-api` | `SUPABASE_ANON_KEY` | the project's **publishable** key (`sb_publishable_...`, Project Settings, API Keys); the legacy `anon` JWT also works, but Supabase is retiring those. Never a secret or `service_role` key |
| `connections-api` | `SUPABASE_JWT_AUDIENCE` | `authenticated` |
| `connections-api` | `SUPABASE_JWT_ISSUER` | `https://<ref>.supabase.co/auth/v1` |
| `connections-api` | `API_ENV` | `production` |
| `connections-api` | `SUPABASE_STORAGE_KEY` | the project's **service-role** key (Project Settings, API Keys: the secret key). It is held by the API only, to read and write the private `person-cards` bucket; never on `connections-web`, never in the repository or an image. Until it is set, card scan stays off: `card-draft` and the card routes answer 503 `cards_not_configured`, and the rest of the app is unaffected |
| `connections-api` | `API_CORS_ORIGINS` | the site's public origin, e.g. `https://connections.example.com` |
| `connections-api` | `WEB_PUBLIC_URL` | the same public origin (contributor links are built from it) |
| `connections-web` | `SUPABASE_URL` | `https://<ref>.supabase.co`: a bare origin, no path and no trailing slash |
| `connections-web` | `SUPABASE_ANON_KEY` | the same publishable key |
| `connections-web` | `TRUST_CDN_REAL_IP` | `true`: Nginx takes the visitor's address from the `X-Real-IP` header bunny.net's edge sets, so the per-address rate limits are per visitor. Only here, behind the CDN; unset (the default) Nginx uses its peer, which on bunny.net is the edge and puts all visitors in one budget. Step 10 checks it |
| `connections-web` | `BACKEND_HOST` | `127.0.0.1` (the image default, so it may be left unset): both containers share one network in the app. Not `localhost`, which can resolve to `::1`, where uvicorn does not listen |

Do not set `SUPABASE_JWT_SECRET` (hosted tokens are verified against the project's published signing
keys, and any HS256 token is refused), and leave `FORWARDED_ALLOW_IPS` unset (the image default,
`127.0.0.1`, is Nginx in the same app). Never set it to `*`.

Request body caps: Nginx limits `/api/` to 1m, except two uploads (`infra/nginx/nginx.conf`): the
voice upload `POST /api/v1/assistant/transcribe` takes up to 11m (10 MB of audio plus form
framing), and the card scan `POST /api/v1/assistant/card-draft` up to 4m (two photos and a
thumbnail). The API enforces the same caps on those paths itself (`shared/body_limit.py`). Any
proxy or CDN in front of Nginx must allow those sizes on those paths too.

Verify: both containers are healthy in the dashboard. A web container that restarts in a loop
prints the reason (`SUPABASE_URL must be a bare origin` and similar); an API container that restarts
prints which setting is missing. Then run the workflow once more (or restart) so the new settings
apply.

The smoke tests of steps 3 and 4 run now.

## 10. After the deploy: check the response headers and the logs

```bash
SITE=https://connections.example.com
curl -sI "$SITE/"
```

Expect all of these on the response:

- `Content-Security-Policy:` with `script-src 'self'`, `connect-src 'self' https://<ref>.supabase.co`,
  `frame-ancestors 'none'`
- `Strict-Transport-Security: max-age=31536000; includeSubDomains`
- `X-Frame-Options: DENY`
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: no-referrer`
- `Cache-Control: no-store`

The no-store files:

```bash
for p in /index.html /ngsw-worker.js /ngsw.json /runtime-config.json /assets/i18n/ar.json /api/v1/health; do
  printf '%s  ' "$p"; curl -sI "$SITE$p" | grep -i '^cache-control'
done
curl -s "$SITE/runtime-config.json"   # your project URL and anon key, nothing else
```

Every line must say `no-store` or `no-cache`, exactly once, and the API line must say `no-store`
(`/api/v1/health` stands for every API response: they carry contact data).

bunny.net's CDN sits in front of the app (the Magic Containers endpoint is a pull zone). With the
server cache set to respect the origin's `Cache-Control`, it never shares a cached copy between
visitors, but it rewrites the header browsers receive to `no-cache`, and that pull zone's
browser-cache setting is locked in the dashboard. `no-cache` is acceptable for the static files
(the browser re-checks them every time); it is **not** for API responses, which must not be written
to the browser's disk. Add an edge rule on the pull zone:

- Action **Set Response Header**, `Cache-Control` = `no-store`;
- Condition **Request URL** matches `*/api/*`.

It applies within a minute; then the loop above shows `no-store` once on `/api/v1/health`.

Logs (bunny.net dashboard, container logs). Make a request that carries a query string, then
read both containers' logs:

```bash
curl -s -o /dev/null "$SITE/api/v1/health?x=querycheck"
```

- Nginx (`connections-web`): the line is `GET /api/v1/health 200`.
- uvicorn (`connections-api`): the JSON line's message is `GET /api/v1/health 200`.

Neither may contain `querycheck`, a client address, or any contributor token.

bunny.net keeps its own request logs at the edge (the pull zone or the Magic Containers endpoint in
front of the app), and those record the full URL, query string included (search text and tag
queries travel there). In the bunny.net dashboard, for every pull zone or endpoint in front of the
app: **turn logging off**, or, if you keep it, turn on log anonymisation and make sure query strings
are not logged. Check with the `querycheck` request above: it must not appear in the edge log
either. Also check that the
API sees the real client address: the per-address limit is only as good as it. With
`TRUST_CDN_REAL_IP=true` (step 9), Nginx takes the visitor from the `X-Real-IP` header bunny.net's
edge sets, and never from `X-Forwarded-For` (`infra/nginx/nginx.conf`, `infra/nginx/entrypoint.sh`;
`scripts/test-real-ip.sh` checks the chain locally and in CI). On hosted,
check three things against a contributor endpoint (`/api/v1/contribute/tags?kind=skill&q=a`, a
different made-up `X-Contributor-Token` on each request, so the per-link budget of 30 a minute is not
what trips):

- From one machine, 70 requests: the 61st to the 70th answer 429.
- **Another address is not blocked meanwhile.** It must keep answering 404 while the first is over
  its limit. Two GitHub-hosted runners in one throwaway workflow do this well (one sends requests
  in a loop, the other one request every 5 s, each printing its public address and the `Server`
  response header, which names the bunny.net edge server, e.g. `BunnyCDN-FR1-1072`). If the second
  gets 429, every visitor behind an edge shares one budget: Nginx is keying on the edge. The check
  only counts when both runners went through the **same** edge server: through different ones,
  edge-keyed limits would also look separate. GitHub runners land in different US regions, so pin
  both to one edge: resolve the site's IPv4 address once and pass
  `--resolve <site host>:443:<that address>` to every `curl`. Results (2026-11-25): before the fix,
  two runners on different addresses shared one budget; after it, two runners pinned to one edge
  server (`BunnyCDN-FR1-1317`) kept separate budgets.
- **The header cannot be forged.** While the first machine is over its limit, one more request
  from it with `-H 'X-Real-IP: 203.0.113.9'` must still answer 429 (2026-11-25: 429 for forged
  IPv4 and IPv6 values; a 429 means something only once the previous check shows the setting is
  active, since with it off every request is keyed on the edge anyway). A 404 means the edge passed
  the visitor's own `X-Real-IP` through, and anyone could reset their budget per request: set
  `TRUST_CDN_REAL_IP=false` on the web container at once (step 9; the container restarts with it)
  and leave it off until that is understood. To confirm the rollback, start over: the budget is now
  keyed on the edge, so send a fresh burst until requests answer 429, then, within the same minute,
  the request with the forged `X-Real-IP` must answer 429 too.

Last, the product smoke: sign in as the admin with TOTP, add a person, create a contributor link,
use it in a private window. (Do not send a link to anyone else yet: step 11 comes first.)

Card scan, once `SUPABASE_STORAGE_KEY` is set (step 9): scan a card on Add person and save; the
person's page shows the card's thumbnail; a scan from that page fills empty fields and replaces
others, and clears none. Then delete that test person and, in the Supabase dashboard (Storage,
`person-cards`, the network's folder), check that the person's folder is gone or empty. The API
finds the files to delete by listing the folder, and it takes an entry without an `id` to be a
sub-folder; if Storage ever lists folders differently, the delete succeeds but the photos stay.
A folder left behind here means exactly that: stop and report it before anyone scans a real card.

## 11. Before sending the first contributor link: back up and run the restore drill

The Free plan has no backups. Set up the nightly encrypted backup and **run the restore drill before
the first contributor link is sent** (spec section 10): `docs/operations/backup-restore.md`, sections
1 and 2. Fill in the first row of its drill log; the row is the evidence that a backup can be read
and restored with equal `person`, `connection` and `contact_value` counts. Its secrets go in a
separate `backup` GitHub Environment, never one with required reviewers. The same job's keepalive
stops the project pausing after 7 days without activity.
