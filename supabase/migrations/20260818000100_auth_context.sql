-- ===========================================================================
-- 20260818000100_auth_context.sql
--
-- Establishes the identity boundary every later migration depends on.
--
-- Pulse enforces ownership in the database, not only in FastAPI. Every RLS
-- policy resolves the caller through pulse_auth.current_user_id(), which reads
-- the JWT claim the backend sets on the connection for the duration of a
-- transaction.
--
-- Why a Pulse-owned function rather than calling auth.uid() directly:
--   * it keeps migrations runnable on a plain PostgreSQL instance (local test
--     databases and CI) where the Supabase `auth` schema does not exist;
--   * it accepts both claim shapes Supabase has used
--     (`request.jwt.claim.sub` and `request.jwt.claims` -> 'sub');
--   * it gives one place to change if the claim source ever moves.
--
-- The semantics are identical to auth.uid(): the sub claim of the verified
-- JWT, or NULL when no authenticated context is present. NULL is the safe
-- default -- every policy compares user_id against this value, so an
-- unauthenticated connection matches no rows at all.
-- ===========================================================================

create schema if not exists pulse_auth;

comment on schema pulse_auth is
  'Pulse identity helpers used by row level security policies.';

-- ---------------------------------------------------------------------------
-- Roles
--
-- Supabase provides `authenticated`. Created here when absent so a local or CI
-- PostgreSQL instance can exercise the same policies. NOLOGIN: the backend
-- connects as its own database user and assumes this role per transaction.
-- ---------------------------------------------------------------------------
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then
    create role authenticated nologin;
  end if;
end
$$;

-- ---------------------------------------------------------------------------
-- pulse_auth.current_user_id()
--
-- STABLE, not VOLATILE: the value cannot change within a statement, which lets
-- the planner evaluate it once per query instead of once per row.
--
-- search_path is pinned to '' so the function body cannot be redirected by a
-- caller-controlled search_path.
-- ---------------------------------------------------------------------------
create or replace function pulse_auth.current_user_id()
returns uuid
language sql
stable
set search_path = ''
as $$
  select nullif(
    coalesce(
      nullif(current_setting('request.jwt.claim.sub', true), ''),
      nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub'
    ),
    ''
  )::uuid
$$;

comment on function pulse_auth.current_user_id() is
  'UUID of the authenticated user for the current transaction, or NULL when '
  'no authenticated context has been established. Every RLS policy compares '
  'against this value.';

-- ---------------------------------------------------------------------------
-- pulse_auth.set_updated_at()
--
-- Keeps updated_at honest: a client cannot hold it back, and application code
-- cannot forget it.
-- ---------------------------------------------------------------------------
create or replace function pulse_auth.set_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at := now();
  return new;
end
$$;

comment on function pulse_auth.set_updated_at() is
  'BEFORE UPDATE trigger: stamps updated_at with the transaction timestamp.';

grant usage on schema pulse_auth to authenticated;
grant execute on function pulse_auth.current_user_id() to authenticated;
