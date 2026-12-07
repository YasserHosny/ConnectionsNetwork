-- The private storage bucket for business-card images (see 20261207000002_person_cards.sql for
-- the rows that name the objects).
--
-- Private (public = false; re-asserted if the bucket already exists), and no storage.objects policy is added: only the API reaches it,
-- with the service-role key, which bypasses RLS. No browser or signed URL is ever involved.
--
-- Guarded: the test database (scripts/test-db.sh) has no storage schema, so there the statement
-- is skipped. On Supabase (hosted, or local with [storage] enabled) the bucket is created.
do $$
begin
  if to_regclass('storage.buckets') is not null then
    -- A bucket made earlier by hand as public becomes private.
    insert into storage.buckets (id, name, public)
    values ('person-cards', 'person-cards', false)
    on conflict (id) do update set public = false;

    -- Cards are JPEGs the API re-encodes (at most 1.5 MB). Set only where the columns exist.
    if exists (
      select 1 from information_schema.columns
      where table_schema = 'storage' and table_name = 'buckets' and column_name = 'file_size_limit'
    ) then
      update storage.buckets set file_size_limit = 1500000 where id = 'person-cards';
    end if;
    if exists (
      select 1 from information_schema.columns
      where table_schema = 'storage' and table_name = 'buckets' and column_name = 'allowed_mime_types'
    ) then
      update storage.buckets set allowed_mime_types = '{image/jpeg}' where id = 'person-cards';
    end if;
  end if;
end
$$;
