-- Business card images: `card_upload` (a scan waiting to be saved onto a person) and
-- `person_card` (a saved card, one row per scanned card of a person).
--
-- Who may read them: the network's admins, and nobody else. Card images carry a national ID
-- number, date of birth and the like, so the rule is stricter than for the rest of a profile:
-- no member policy exists on either table (not even the person's own, after they claim it),
-- contributor links reach neither table, and the export leaves both out. The admin policy is
-- the one every table gets (20261119000003_rls.sql): the caller's network, the admin role, and
-- aal2 (the role claim is only 'admin' after MFA).
--
-- The images themselves live in a private storage bucket created by a later migration; these
-- rows name their objects (`upload_prefix`: `{network_id}/{person_id}/{card_id}`, with
-- front.jpg, back.jpg and thumb.jpg below it). A pending scan's objects sit under
-- `{network_id}/pending/{upload_id}/`; `card_upload` exists so the cleanup can find them
-- (uploads older than 24 hours are deleted).
--
-- Save attaches an upload in three steps: it claims the row (`claimed_at`, and `card_prefix`,
-- the card folder the objects are moving to), moves the objects, then inserts the person_card
-- and deletes the claimed row in one transaction. A row left claimed (the API stopped mid-way)
-- is swept like any other expired upload, card folder included, once an hour has also passed
-- since the claim. `person_card.card_upload_id` remembers the upload a card was saved from, so
-- a repeated Save answers with that card.
--
-- Deleting a person deletes their cards' rows (the objects are the API's to remove). The
-- creator references are set null instead, like every other `created_by`: removing the person
-- who scanned must not remove the card.
--
-- merge_persons is re-created below with ONE added statement (marked), moving the dropped
-- person's cards to the kept one; everything else in it is the body of
-- 20261119000007_merge_persons.sql, unchanged, and its header comment still applies.

create table public.card_upload (
  id                   uuid primary key default gen_random_uuid(),
  network_id           uuid not null references public.network (id) on delete cascade,
  has_back             boolean not null,
  created_at           timestamptz not null default now(),
  created_by_person_id uuid,
  claimed_at           timestamptz,
  card_prefix          text,

  constraint card_upload_claim_check check ((claimed_at is null) = (card_prefix is null)),
  constraint card_upload_created_by_fk foreign key (network_id, created_by_person_id)
    references public.person (network_id, id) on delete set null (created_by_person_id)
);

-- The 24-hour cleanup reads the oldest uploads of a network.
create index card_upload_created_at_idx on public.card_upload (network_id, created_at);
create index card_upload_created_by_idx on public.card_upload (created_by_person_id);

create table public.person_card (
  id                   uuid primary key default gen_random_uuid(),
  network_id           uuid not null references public.network (id) on delete cascade,
  person_id            uuid not null,
  upload_prefix        text not null,
  has_back             boolean not null,
  scanned_at           timestamptz not null default now(),
  created_by_person_id uuid,
  -- The upload the card was saved from (that row is gone; no foreign key). One card per upload.
  card_upload_id       uuid unique,

  constraint person_card_person_fk foreign key (network_id, person_id)
    references public.person (network_id, id) on delete cascade,
  constraint person_card_created_by_fk foreign key (network_id, created_by_person_id)
    references public.person (network_id, id) on delete set null (created_by_person_id)
);

create index person_card_person_idx on public.person_card (person_id);
create index person_card_created_by_idx on public.person_card (created_by_person_id);

-- RLS and grants, exactly as the loop in 20261119000003_rls.sql gives every table: forced RLS,
-- the admin policy, select/insert/update/delete for `authenticated` (the API's request role),
-- and nothing for anon. No member policy is added.
do $$
declare
  t text;
begin
  foreach t in array array['card_upload', 'person_card'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('alter table public.%I force  row level security', t);
    execute format(
      'create policy %I on public.%I for all to authenticated'
      '  using      (network_id = (select public.current_network_id())'
      '              and (select public.current_member_role()) = ''admin'')'
      '  with check (network_id = (select public.current_network_id())'
      '              and (select public.current_member_role()) = ''admin'')',
      t || '_admin', t);
    execute format('grant select, insert, update, delete on public.%I to authenticated', t);
    execute format('revoke truncate, references, trigger on public.%I from authenticated', t);
    execute format('revoke all on public.%I from anon', t);
  end loop;
end
$$;

create or replace function public.merge_persons(p_keep uuid, p_drop uuid)
returns void
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_drop public.person;
begin
  if (select public.current_member_role()) is distinct from 'admin' then
    raise exception 'merging people requires the admin role'
      using errcode = '42501';
  end if;

  if p_keep is null or p_drop is null or p_keep = p_drop then
    raise exception 'keep and drop must be two different people'
      using errcode = '22023';
  end if;

  -- Lock both rows, in id order so two merges over the same pair cannot deadlock. RLS hides a
  -- person of another network, which is reported like a missing one.
  perform 1 from public.person where id in (p_keep, p_drop) order by id for update;

  perform 1 from public.person where id = p_keep;
  if not found then
    raise exception 'the person to keep was not found' using errcode = 'P0002', hint = 'keep';
  end if;
  select * into v_drop from public.person where id = p_drop;
  if not found then
    raise exception 'the person to drop was not found' using errcode = 'P0002', hint = 'drop';
  end if;

  if exists (select 1 from public.member m where m.person_id = p_drop) then
    raise exception 'the person to drop has an account' using errcode = '55000';
  end if;

  -- Provenance first, so every later comparison sees the final authorship.
  update public.contact_value set added_by_person_id = p_keep where added_by_person_id = p_drop;
  update public.connection set created_by_person_id = p_keep where created_by_person_id = p_drop;
  update public.person set created_by_person_id = p_keep
    where created_by_person_id = p_drop and id <> p_keep;

  -- Profile fields: keep's non-empty value wins, an empty one is filled from drop.
  update public.person k set
    name_ar      = case when nullif(btrim(k.name_ar), '') is not null then k.name_ar
                        when nullif(btrim(v_drop.name_ar), '') is not null then v_drop.name_ar
                        else k.name_ar end,
    name_latin   = case when nullif(btrim(k.name_latin), '') is not null then k.name_latin
                        when nullif(btrim(v_drop.name_latin), '') is not null then v_drop.name_latin
                        else k.name_latin end,
    headline     = case when nullif(btrim(k.headline), '') is not null then k.headline
                        when nullif(btrim(v_drop.headline), '') is not null then v_drop.headline
                        else k.headline end,
    organization = case when nullif(btrim(k.organization), '') is not null then k.organization
                        when nullif(btrim(v_drop.organization), '') is not null then v_drop.organization
                        else k.organization end,
    profession   = case when nullif(btrim(k.profession), '') is not null then k.profession
                        when nullif(btrim(v_drop.profession), '') is not null then v_drop.profession
                        else k.profession end,
    city         = case when nullif(btrim(k.city), '') is not null then k.city
                        when nullif(btrim(v_drop.city), '') is not null then v_drop.city
                        else k.city end,
    country      = case when nullif(btrim(k.country), '') is not null then k.country
                        when nullif(btrim(v_drop.country), '') is not null then v_drop.country
                        else k.country end,
    admin_notes  = case when nullif(btrim(k.admin_notes), '') is not null then k.admin_notes
                        when nullif(btrim(v_drop.admin_notes), '') is not null then v_drop.admin_notes
                        else k.admin_notes end,
    photo_path   = case when nullif(btrim(k.photo_path), '') is not null then k.photo_path
                        when nullif(btrim(v_drop.photo_path), '') is not null then v_drop.photo_path
                        else k.photo_path end,
    seniority    = coalesce(k.seniority, v_drop.seniority),
    available_for = array(
                      select distinct a from unnest(k.available_for || v_drop.available_for) a
                      order by a),
    last_confirmed_at = greatest(k.last_confirmed_at, v_drop.last_confirmed_at)
  where k.id = p_keep;

  -- Contact values: drop the exact repeats (same kind, same normalized value, same added_by,
  -- whether against keep's rows or among drop's own), then move the rest.
  delete from public.contact_value cv
  where cv.person_id = p_drop
    and exists (
      select 1 from public.contact_value o
      where o.kind = cv.kind
        and coalesce(o.value_norm, o.value) = coalesce(cv.value_norm, cv.value)
        and o.added_by_person_id is not distinct from cv.added_by_person_id
        and o.id <> cv.id
        and (o.person_id = p_keep or (o.person_id = p_drop and o.id < cv.id))
    );
  update public.contact_value set person_id = p_keep where person_id = p_drop;

  -- Social links: one per normalized URL.
  delete from public.social_link sl
  where sl.person_id = p_drop
    and exists (
      select 1 from public.social_link o
      where coalesce(o.url_norm, o.url) = coalesce(sl.url_norm, sl.url)
        and o.id <> sl.id
        and (o.person_id = p_keep or (o.person_id = p_drop and o.id < sl.id))
    );
  update public.social_link set person_id = p_keep where person_id = p_drop;

  -- Skills: union, the higher level wins (greatest ignores an unset level). Industries: union.
  insert into public.person_skill as ps (network_id, person_id, tag_id, level)
  select s.network_id, p_keep, s.tag_id, s.level
  from public.person_skill s where s.person_id = p_drop
  on conflict (person_id, tag_id) do update set level = greatest(ps.level, excluded.level);
  delete from public.person_skill where person_id = p_drop;

  insert into public.person_industry (network_id, person_id, tag_id)
  select i.network_id, p_keep, i.tag_id from public.person_industry i where i.person_id = p_drop
  on conflict (person_id, tag_id) do nothing;
  delete from public.person_industry where person_id = p_drop;

  -- Connections. The edge between the two would become a self-loop: delete it.
  delete from public.connection
  where person_a = least(p_keep, p_drop) and person_b = greatest(p_keep, p_drop);

  -- Where keep and drop are both connected to N, keep the stronger strength (the enum is ordered
  -- strongest first, so least() is the stronger) and keep's note, else drop's.
  update public.connection k set
    strength = least(k.strength, d.strength),
    note     = case when nullif(btrim(k.note), '') is not null then k.note
                    when nullif(btrim(d.note), '') is not null then d.note
                    else k.note end
  from (
    select case when person_a = p_drop then person_b else person_a end as other,
           strength, note
    from public.connection where p_drop in (person_a, person_b)
  ) d
  where k.person_a = least(p_keep, d.other) and k.person_b = greatest(p_keep, d.other);

  delete from public.connection d
  where p_drop in (d.person_a, d.person_b)
    and exists (
      select 1 from public.connection k
      where k.person_a = least(p_keep, case when d.person_a = p_drop then d.person_b else d.person_a end)
        and k.person_b = greatest(p_keep, case when d.person_a = p_drop then d.person_b else d.person_a end)
    );

  -- The rest become keep's, stored in order. The right-hand side reads the old row.
  update public.connection set
    person_a = least(p_keep, case when person_a = p_drop then person_b else person_a end),
    person_b = greatest(p_keep, case when person_a = p_drop then person_b else person_a end)
  where p_drop in (person_a, person_b);

  update public.contributor_link set person_id = p_keep where person_id = p_drop;

  -- Business card images follow the person they were scanned for (admin only, 20261207000002).
  update public.person_card set person_id = p_keep where person_id = p_drop;

  -- A retried create request (Idempotency-Key) that made drop now answers with keep.
  update public.idempotency_key set person_id = p_keep where person_id = p_drop;

  -- Dismissed pairs involving drop become keep's, except the pair of the two themselves.
  insert into public.duplicate_dismissal (network_id, person_a, person_b)
  select network_id, least(p_keep, other), greatest(p_keep, other)
  from (
    select network_id, case when person_a = p_drop then person_b else person_a end as other
    from public.duplicate_dismissal where p_drop in (person_a, person_b)
  ) d
  where other <> p_keep
  on conflict (person_a, person_b) do nothing;
  delete from public.duplicate_dismissal where p_drop in (person_a, person_b);

  delete from public.person where id = p_drop;
end
$$;

comment on function public.merge_persons(uuid, uuid) is
  'Fold person p_drop into p_keep and delete it. Admin only, invoker rights; see the file header.';

-- Signed-in callers only; the admin check is inside. anon never merges.
revoke all on function public.merge_persons(uuid, uuid) from public, anon;
grant execute on function public.merge_persons(uuid, uuid) to authenticated;
