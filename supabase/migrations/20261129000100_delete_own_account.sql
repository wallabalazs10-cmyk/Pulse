-- ===========================================================================
-- 20261129000100_delete_own_account.sql
--
-- Beta: a person can delete their own account, and everything they own goes
-- with it.
--
-- Every table that holds a person's data references public.profiles with
-- ON DELETE CASCADE, and (where Supabase is present) profiles.id references
-- auth.users the same way. So deleting the person is one delete: the profile
-- and everything under it, then the sign-in itself.
--
-- Why a function rather than the Supabase admin API: the admin API needs the
-- service-role key on the server, a key that bypasses row level security for
-- everything. This function needs no new secret. It takes no argument -- the
-- person it deletes is the one the database already knows from the request's
-- own identity claim, so it cannot be pointed at anyone else.
--
-- SECURITY DEFINER because the `authenticated` role cannot delete from
-- auth.users, and must not be given the right to. search_path is pinned to ''
-- so the body cannot be redirected. It lives in pulse_auth, not public, so it
-- is not published as a REST function; EXECUTE is revoked from everyone and
-- given to `authenticated` alone.
--
-- On a plain PostgreSQL instance (local tests, CI) there is no auth schema, so
-- only the profile is deleted; the statement against auth.users is run
-- dynamically so this loads either way.
--
-- Additive only. Earlier migrations are untouched.
-- ===========================================================================

create or replace function pulse_auth.delete_own_account()
returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  me uuid := pulse_auth.current_user_id();
begin
  if me is null then
    raise exception 'delete_own_account requires an authenticated user'
      using errcode = '28000';
  end if;

  delete from public.profiles where id = me;

  if to_regclass('auth.users') is not null then
    execute 'delete from auth.users where id = $1' using me;
  end if;
end
$$;

comment on function pulse_auth.delete_own_account() is
  'Deletes the calling person (from the request identity claim only): their '
  'profile, everything that cascades from it, and their sign-in where '
  'Supabase Auth is present.';

revoke all on function pulse_auth.delete_own_account() from public;
grant execute on function pulse_auth.delete_own_account() to authenticated;
