-- The private storage bucket for business-card images (see 20261207000002_person_cards.sql for
-- the rows that name the objects).
--
-- Private (public = false), and no storage.objects policy is added: only the API reaches it,
-- with the service-role key, which bypasses RLS. No browser or signed URL is ever involved.
--
-- Guarded: the test database (scripts/test-db.sh) has no storage schema, so there the statement
-- is skipped. On Supabase (hosted, or local with [storage] enabled) the bucket is created.
do $$
begin
  if to_regclass('storage.buckets') is not null then
    insert into storage.buckets (id, name, public)
    values ('person-cards', 'person-cards', false)
    on conflict (id) do nothing;
  end if;
end
$$;
