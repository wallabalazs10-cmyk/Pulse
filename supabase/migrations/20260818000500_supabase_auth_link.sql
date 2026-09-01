-- ===========================================================================
-- 20260818000500_supabase_auth_link.sql
--
-- Links profiles.id to the Supabase auth user, where Supabase is present.
--
-- Guarded by an existence check so the migration is a no-op on a plain
-- PostgreSQL instance -- local test databases and CI have no `auth` schema.
-- The result is deterministic for a given environment: on Supabase the
-- constraint always exists, elsewhere it never does.
--
-- Scope note: authentication itself belongs to TASK 04. What is added here is
-- referential integrity only -- no sign-up, no session handling, no trigger
-- that creates profiles. It lives in TASK 03 because deletion completeness is
-- a schema property: without this constraint, removing an auth user leaves the
-- entire profile subtree behind, and "complete deletion of user-owned data" is
-- an explicit requirement of this task.
--
-- ON DELETE CASCADE: deleting the auth user removes the profile, and the
-- profile cascades to devices, permissions, conversations, contents and turns.
-- One delete removes everything the user owns.
-- ===========================================================================

do $$
begin
  if exists (
    select 1 from information_schema.tables
    where table_schema = 'auth' and table_name = 'users'
  ) then
    if not exists (
      select 1 from pg_constraint where conname = 'profiles_id_fkey'
    ) then
      alter table public.profiles
        add constraint profiles_id_fkey
        foreign key (id) references auth.users (id) on delete cascade;

      raise notice 'profiles.id linked to auth.users(id)';
    end if;
  else
    raise notice
      'auth.users not present -- skipping profiles.id foreign key. '
      'Expected on a plain PostgreSQL instance (local tests, CI).';
  end if;
end
$$;
