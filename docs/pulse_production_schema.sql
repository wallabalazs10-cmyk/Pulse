-- Pulse: all migrations in order, for a NEW empty Supabase project (SQL Editor).
-- Generated from supabase/migrations; do not edit, regenerate instead.

-- ===== 20260818000100_auth_context.sql =====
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


-- ===== 20260818000200_core_tables.sql =====
-- ===========================================================================
-- 20260818000200_core_tables.sql
--
-- The six core tables, their constraints, relationships and indexes.
--
-- ON DELETE behaviour is chosen deliberately and documented in
-- docs/database.md §4. Summary:
--
--   *.user_id                     -> profiles.id              CASCADE
--   conversation_turns.conversation_id -> conversations.id    CASCADE
--   conversation_turns.content_ref     -> conversation_contents.id
--                                        NO ACTION DEFERRABLE INITIALLY DEFERRED
--
-- The deferred constraint is the interesting one. RESTRICT would block deleting
-- a profile: a cascade may reach conversation_contents before it reaches the
-- conversation_turns that reference them, and RESTRICT is checked immediately.
-- Deferring the check to commit means a turn may never be left pointing at a
-- missing content row, while a full user deletion -- which removes both in the
-- same transaction -- still succeeds.
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- profiles
--
-- id is the authenticated user's identity. It is never supplied by the client
-- as an ownership claim; RLS binds it to pulse_auth.current_user_id().
-- TASK 04 adds the foreign key to auth.users (see 20260818000500).
-- ---------------------------------------------------------------------------
create table public.profiles (
  id            uuid primary key,
  display_name  text,
  locale        text,
  timezone      text,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),

  -- BCP-47 shaped, deliberately permissive: the MVP ships 15 languages and the
  -- registry is designed to grow without a migration.
  constraint profiles_locale_format
    check (locale is null or locale ~ '^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$'),

  -- IANA zone names are long but not unbounded.
  constraint profiles_timezone_length
    check (timezone is null or char_length(timezone) between 1 and 64),

  constraint profiles_display_name_length
    check (display_name is null or char_length(display_name) between 1 and 120)
);

comment on table public.profiles is
  'One row per authenticated user. id equals the Supabase auth user id.';

-- ---------------------------------------------------------------------------
-- devices
-- ---------------------------------------------------------------------------
create table public.devices (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null
                references public.profiles (id) on delete cascade,
  platform      text not null,
  device_name   text,
  last_seen_at  timestamptz,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),

  -- Android is the primary MVP target and Windows the secondary. The remaining
  -- values are accepted so a deferred platform does not require a migration.
  constraint devices_platform_valid
    check (platform in ('android', 'windows', 'ios', 'macos', 'linux', 'web')),

  constraint devices_device_name_length
    check (device_name is null or char_length(device_name) between 1 and 120)
);

comment on table public.devices is
  'Registered devices per user. Revocation is added in TASK 04.';

-- ---------------------------------------------------------------------------
-- permissions
--
-- Pulse-level authorization, stored and enforced independently of any
-- operating-system permission. Capability, scope and state are closed sets:
-- these are invariants that must never be violated, so they are constraints
-- rather than application-layer validation.
--
-- CAMERA and SCREEN_VISION are registered but inert in the MVP -- Vision is out
-- of scope. They exist as capability definitions only, with no code path that
-- can activate them.
-- ---------------------------------------------------------------------------
create table public.permissions (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null
              references public.profiles (id) on delete cascade,
  capability  text not null,
  scope       text not null default 'GLOBAL',
  state       text not null default 'DENIED',
  granted_at  timestamptz,
  updated_at  timestamptz not null default now(),

  constraint permissions_capability_valid check (
    capability in (
      'MICROPHONE',
      'LONG_TERM_MEMORY',
      'FILES',
      'CALENDAR',
      'CONTACTS',
      'LOCATION',
      'NOTIFICATIONS',
      'CONNECTED_SERVICES',
      'CAMERA',
      'SCREEN_VISION'
    )
  ),

  constraint permissions_scope_valid
    check (scope in ('GLOBAL', 'FEATURE', 'APP', 'SESSION')),

  constraint permissions_state_valid
    check (state in ('DENIED', 'SESSION', 'ALWAYS', 'PAUSED')),

  -- A granted permission must record when. A denied one must not pretend to.
  constraint permissions_granted_at_consistent check (
    (state = 'DENIED' and granted_at is null)
    or (state <> 'DENIED' and granted_at is not null)
  ),

  -- One state per capability per scope, per user.
  constraint permissions_unique_per_scope
    unique (user_id, capability, scope)
);

comment on table public.permissions is
  'Pulse-level capability grants. Independent of OS permissions: an OS grant '
  'is never a Pulse grant. Fail-closed -- absence of a row means DENIED.';

-- ---------------------------------------------------------------------------
-- conversations
-- ---------------------------------------------------------------------------
create table public.conversations (
  id                uuid primary key default gen_random_uuid(),
  user_id           uuid not null
                    references public.profiles (id) on delete cascade,
  title             text,
  started_at        timestamptz not null default now(),
  last_activity_at  timestamptz not null default now(),
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now(),

  constraint conversations_title_length
    check (title is null or char_length(title) between 1 and 200),

  constraint conversations_activity_after_start
    check (last_activity_at >= started_at)
);

comment on table public.conversations is
  'A conversation thread owned by one user.';

-- ---------------------------------------------------------------------------
-- conversation_contents
--
-- Turn payloads live here, separated from turn metadata. Separating content
-- from metadata simplifies synchronization and auditing, and gives deletion a
-- single place to purge text.
--
-- user_id is denormalised deliberately: it makes the RLS policy a single
-- indexable predicate instead of a join through turns and conversations.
-- ---------------------------------------------------------------------------
create table public.conversation_contents (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null
                references public.profiles (id) on delete cascade,
  content       text not null,
  content_type  text not null default 'text',
  language      text,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),

  constraint conversation_contents_type_valid
    check (content_type in ('text', 'audio_transcript')),

  constraint conversation_contents_language_format
    check (language is null or language ~ '^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$')
);

comment on table public.conversation_contents is
  'Turn payloads. Referenced by conversation_turns.content_ref.';

-- ---------------------------------------------------------------------------
-- conversation_turns
--
-- Turn metadata. Immutable by design: there is no updated_at, because a turn
-- that has been said cannot be unsaid. Corrections are new turns.
-- ---------------------------------------------------------------------------
create table public.conversation_turns (
  id               uuid primary key default gen_random_uuid(),
  user_id          uuid not null
                   references public.profiles (id) on delete cascade,
  conversation_id  uuid not null
                   references public.conversations (id) on delete cascade,
  role             text not null,
  content_ref      uuid not null
                   references public.conversation_contents (id)
                   on delete no action
                   deferrable initially deferred,
  language         text,
  created_at       timestamptz not null default now(),

  constraint conversation_turns_role_valid
    check (role in ('user', 'assistant', 'system')),

  constraint conversation_turns_language_format
    check (language is null or language ~ '^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$'),

  -- One turn per content row. Prevents a content row being silently shared
  -- between turns, which would make the cleanup rule in 20260818000400
  -- ambiguous and make deletion incomplete.
  constraint conversation_turns_content_ref_unique unique (content_ref)
);

comment on table public.conversation_turns is
  'Turn metadata. content_ref -> conversation_contents.id is the canonical '
  'relationship and must not be replaced by an alternative.';

-- ---------------------------------------------------------------------------
-- Indexes
--
-- Every user-owned table is indexed on user_id: RLS adds a user_id predicate
-- to every query, so this is the single most important access path in the
-- schema. Composite indexes cover the ordering each list view will use.
--
-- No vector indexes here. Vector infrastructure belongs to TASK 11.
-- ---------------------------------------------------------------------------
create index devices_user_id_idx
  on public.devices (user_id);

create index permissions_user_id_capability_idx
  on public.permissions (user_id, capability);

create index conversations_user_id_last_activity_idx
  on public.conversations (user_id, last_activity_at desc);

create index conversation_contents_user_id_created_at_idx
  on public.conversation_contents (user_id, created_at desc);

create index conversation_turns_user_id_idx
  on public.conversation_turns (user_id);

create index conversation_turns_conversation_id_created_at_idx
  on public.conversation_turns (conversation_id, created_at);

-- ---------------------------------------------------------------------------
-- updated_at triggers
-- ---------------------------------------------------------------------------
create trigger profiles_set_updated_at
  before update on public.profiles
  for each row execute function pulse_auth.set_updated_at();

create trigger devices_set_updated_at
  before update on public.devices
  for each row execute function pulse_auth.set_updated_at();

create trigger permissions_set_updated_at
  before update on public.permissions
  for each row execute function pulse_auth.set_updated_at();

create trigger conversations_set_updated_at
  before update on public.conversations
  for each row execute function pulse_auth.set_updated_at();

create trigger conversation_contents_set_updated_at
  before update on public.conversation_contents
  for each row execute function pulse_auth.set_updated_at();


-- ===== 20260818000300_rls_policies.sql =====
-- ===========================================================================
-- 20260818000300_rls_policies.sql
--
-- Row level security for every user-owned table.
--
-- The rule is always the same: user_id = pulse_auth.current_user_id().
--
-- Three properties this file is responsible for:
--
-- 1. Ownership is enforced by the database, not by FastAPI. Knowing another
--    user's row id must be useless.
--
-- 2. Ownership cannot be reassigned. Every UPDATE policy carries both USING
--    (which row may be touched) and WITH CHECK (what it may become), so
--    rewriting user_id to another user is rejected rather than silently moving
--    the row out of view.
--
-- 3. Child tables are protected in their own right. conversation_turns is not
--    considered safe merely because conversations is protected: a turn carries
--    its own user_id policy *and* must prove that the conversation and content
--    it points at belong to the same caller. Otherwise a caller could attach a
--    turn they own to a conversation they do not, or point it at another
--    user's content -- an ownership bypass through a foreign key.
--
-- The explicit `c.user_id = pulse_auth.current_user_id()` inside the EXISTS
-- subqueries is deliberately redundant: RLS already filters those subqueries,
-- but stating the predicate makes the guarantee independent of that behaviour.
--
-- NULL identity: an unauthenticated connection resolves current_user_id() to
-- NULL, and `user_id = NULL` is never true. Every policy therefore fails
-- closed with zero accessible rows.
-- ===========================================================================

alter table public.profiles              enable row level security;
alter table public.devices               enable row level security;
alter table public.permissions           enable row level security;
alter table public.conversations         enable row level security;
alter table public.conversation_contents enable row level security;
alter table public.conversation_turns    enable row level security;

-- Force RLS so the table owner is subject to policies too. Without this, the
-- role that owns the tables silently bypasses every policy -- which would make
-- the entire test matrix pass for the wrong reason.
alter table public.profiles              force row level security;
alter table public.devices               force row level security;
alter table public.permissions           force row level security;
alter table public.conversations         force row level security;
alter table public.conversation_contents force row level security;
alter table public.conversation_turns    force row level security;

-- ---------------------------------------------------------------------------
-- profiles
--
-- The ownership column is the primary key itself. No DELETE policy: account
-- deletion is a privileged operation (TASK 04+), not something a normal
-- session performs against its own profile row.
-- ---------------------------------------------------------------------------
create policy profiles_select_own on public.profiles
  for select to authenticated
  using (id = pulse_auth.current_user_id());

create policy profiles_insert_own on public.profiles
  for insert to authenticated
  with check (id = pulse_auth.current_user_id());

create policy profiles_update_own on public.profiles
  for update to authenticated
  using (id = pulse_auth.current_user_id())
  with check (id = pulse_auth.current_user_id());

-- ---------------------------------------------------------------------------
-- devices
-- ---------------------------------------------------------------------------
create policy devices_select_own on public.devices
  for select to authenticated
  using (user_id = pulse_auth.current_user_id());

create policy devices_insert_own on public.devices
  for insert to authenticated
  with check (user_id = pulse_auth.current_user_id());

create policy devices_update_own on public.devices
  for update to authenticated
  using (user_id = pulse_auth.current_user_id())
  with check (user_id = pulse_auth.current_user_id());

create policy devices_delete_own on public.devices
  for delete to authenticated
  using (user_id = pulse_auth.current_user_id());

-- ---------------------------------------------------------------------------
-- permissions
-- ---------------------------------------------------------------------------
create policy permissions_select_own on public.permissions
  for select to authenticated
  using (user_id = pulse_auth.current_user_id());

create policy permissions_insert_own on public.permissions
  for insert to authenticated
  with check (user_id = pulse_auth.current_user_id());

create policy permissions_update_own on public.permissions
  for update to authenticated
  using (user_id = pulse_auth.current_user_id())
  with check (user_id = pulse_auth.current_user_id());

create policy permissions_delete_own on public.permissions
  for delete to authenticated
  using (user_id = pulse_auth.current_user_id());

-- ---------------------------------------------------------------------------
-- conversations
-- ---------------------------------------------------------------------------
create policy conversations_select_own on public.conversations
  for select to authenticated
  using (user_id = pulse_auth.current_user_id());

create policy conversations_insert_own on public.conversations
  for insert to authenticated
  with check (user_id = pulse_auth.current_user_id());

create policy conversations_update_own on public.conversations
  for update to authenticated
  using (user_id = pulse_auth.current_user_id())
  with check (user_id = pulse_auth.current_user_id());

create policy conversations_delete_own on public.conversations
  for delete to authenticated
  using (user_id = pulse_auth.current_user_id());

-- ---------------------------------------------------------------------------
-- conversation_contents
--
-- Protected in its own right. Knowing another user's content id -- for example
-- from a leaked content_ref -- grants nothing.
-- ---------------------------------------------------------------------------
create policy conversation_contents_select_own on public.conversation_contents
  for select to authenticated
  using (user_id = pulse_auth.current_user_id());

create policy conversation_contents_insert_own on public.conversation_contents
  for insert to authenticated
  with check (user_id = pulse_auth.current_user_id());

create policy conversation_contents_update_own on public.conversation_contents
  for update to authenticated
  using (user_id = pulse_auth.current_user_id())
  with check (user_id = pulse_auth.current_user_id());

create policy conversation_contents_delete_own on public.conversation_contents
  for delete to authenticated
  using (user_id = pulse_auth.current_user_id());

-- ---------------------------------------------------------------------------
-- conversation_turns
--
-- Own ownership plus referential ownership. A turn may only be created when
-- the caller owns the turn, the conversation it belongs to, and the content it
-- points at -- all three.
-- ---------------------------------------------------------------------------
create policy conversation_turns_select_own on public.conversation_turns
  for select to authenticated
  using (user_id = pulse_auth.current_user_id());

create policy conversation_turns_insert_own on public.conversation_turns
  for insert to authenticated
  with check (
    user_id = pulse_auth.current_user_id()
    and exists (
      select 1
      from public.conversations c
      where c.id = conversation_id
        and c.user_id = pulse_auth.current_user_id()
    )
    and exists (
      select 1
      from public.conversation_contents cc
      where cc.id = content_ref
        and cc.user_id = pulse_auth.current_user_id()
    )
  );

-- UPDATE is permitted only for corrections that keep every ownership link
-- intact. Turns are conceptually immutable; this policy exists so that if a
-- later task does update one, it cannot move the row across an ownership
-- boundary.
create policy conversation_turns_update_own on public.conversation_turns
  for update to authenticated
  using (user_id = pulse_auth.current_user_id())
  with check (
    user_id = pulse_auth.current_user_id()
    and exists (
      select 1
      from public.conversations c
      where c.id = conversation_id
        and c.user_id = pulse_auth.current_user_id()
    )
    and exists (
      select 1
      from public.conversation_contents cc
      where cc.id = content_ref
        and cc.user_id = pulse_auth.current_user_id()
    )
  );

create policy conversation_turns_delete_own on public.conversation_turns
  for delete to authenticated
  using (user_id = pulse_auth.current_user_id());

-- ---------------------------------------------------------------------------
-- Privileges
--
-- RLS restricts *rows*; grants decide whether the role may touch the table at
-- all. Both are required: without the grant the policies never run, and
-- without the policies the grant would expose everything.
--
-- No grants to anon or public: the client never reaches PostgreSQL directly.
-- It talks only to the Pulse API, which connects as its own database user and
-- assumes the authenticated role per transaction.
-- ---------------------------------------------------------------------------
grant usage on schema public to authenticated;

grant select, insert, update, delete on
  public.profiles,
  public.devices,
  public.permissions,
  public.conversations,
  public.conversation_contents,
  public.conversation_turns
to authenticated;

revoke all on
  public.profiles,
  public.devices,
  public.permissions,
  public.conversations,
  public.conversation_contents,
  public.conversation_turns
from public;


-- ===== 20260818000400_content_lifecycle.sql =====
-- ===========================================================================
-- 20260818000400_content_lifecycle.sql
--
-- Prevents orphaned conversation content.
--
-- The problem this solves: conversation_contents has no foreign key *to* a
-- conversation -- it is reached only through conversation_turns.content_ref.
-- So deleting a conversation cascades its turns and leaves the content rows
-- behind, referenced by nothing and never reachable again. Storage that can
-- never be read is exactly the kind of residue a memory-and-deletion product
-- must not accumulate.
--
-- The rule: when a turn is deleted, delete the content it pointed at, provided
-- no other turn still references it. The uniqueness constraint on
-- content_ref means "no other turn" is currently always true, but the check
-- is written anyway so the trigger stays correct if that constraint is ever
-- relaxed.
--
-- SECURITY INVOKER (the default) is deliberate. The trigger runs with the
-- caller's privileges, so it deletes content through the same RLS policies as
-- any other statement. A SECURITY DEFINER trigger here would be a standing
-- privilege-escalation surface for no benefit: a caller can only delete their
-- own turns, and their turns can only reference their own content.
--
-- No recursion risk: deleting a content row does not delete turns
-- (content_ref is ON DELETE NO ACTION), so the trigger cannot re-enter.
-- ===========================================================================

create or replace function pulse_auth.delete_orphaned_content()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  delete from public.conversation_contents cc
   where cc.id = old.content_ref
     and not exists (
       select 1
       from public.conversation_turns t
       where t.content_ref = cc.id
     );
  return old;
end
$$;

comment on function pulse_auth.delete_orphaned_content() is
  'AFTER DELETE on conversation_turns: removes the referenced content row once '
  'no turn references it, so deleting a conversation leaves no unreachable '
  'payload behind.';

create trigger conversation_turns_delete_orphaned_content
  after delete on public.conversation_turns
  for each row execute function pulse_auth.delete_orphaned_content();

grant execute on function pulse_auth.delete_orphaned_content() to authenticated;


-- ===== 20260818000500_supabase_auth_link.sql =====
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


-- ===== 20260820000100_memory_schema.sql =====
-- ===========================================================================
-- 20260820000100_memory_schema.sql
--
-- TASK 11. The memory tables, their ownership model and the vector column.
--
-- Deliberately NOT here:
--   * the HNSW index      -- TASK 13, with measured recall
--   * embedding writes    -- TASK 12/13
--   * similarity queries  -- TASK 13
--
-- Creating the index now would mean building it for an empty table and tuning
-- it with no data to tune against. Worse, HNSW recall interacts with the RLS
-- user_id predicate in ways that only measurement settles, and that
-- measurement belongs with the task that can act on it.
--
-- The TASK 03 migrations are untouched. This is a new file.
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- pgvector
--
-- Enabled here rather than in TASK 03 because this is the first schema that
-- stores a vector. On Supabase the extension is available; on a plain
-- PostgreSQL used for tests it must be installed, and a missing extension
-- fails loudly here rather than silently degrading the column to something
-- else.
-- ---------------------------------------------------------------------------
create extension if not exists vector;

-- ---------------------------------------------------------------------------
-- memories
--
-- Column notes where the choice is not obvious:
--
-- tags / device_origin   Required by Master §11 and Smart Memory v0.2/v0.6.
--                        Absent from the Blueprint's sketch of this table;
--                        included because "metadata filtering" is a canonical
--                        requirement and tags are the mechanism.
--
-- embedding              vector(1536), NULLABLE. Nullable is the honest shape:
--                        a memory is real the moment it is saved, and whether
--                        it has been indexed yet is a separate fact. A NOT NULL
--                        column would force TASK 12 to either block a save on a
--                        provider call or write a placeholder vector -- and a
--                        placeholder vector is exactly the "zero vector as
--                        failure" confusion the Embedding Gateway refuses to
--                        allow.
--
-- deleted_at             Tombstone. Deleting purges the content and keeps the
--                        row so peers can converge (TASK 26). Content is
--                        destroyed; only the fact of deletion survives.
--
-- revision               Monotonic per memory. Every edit writes a revision
--                        row rather than overwriting (Smart Memory v0.6 §29).
-- ---------------------------------------------------------------------------
create table public.memories (
  id                  uuid primary key default gen_random_uuid(),
  user_id             uuid not null
                      references public.profiles (id) on delete cascade,
  category            text not null,
  title               text,
  summary             text,
  source_type         text not null default 'EXPLICIT',
  tags                text[] not null default '{}',
  device_origin       uuid
                      references public.devices (id) on delete set null,
  importance          smallint not null default 50,
  confidence          text not null default 'MEDIUM',
  confirmation_state  text not null default 'UNCONFIRMED',
  embedding           vector(1536),
  expires_at          timestamptz,
  deleted_at          timestamptz,
  created_at          timestamptz not null default now(),
  updated_at          timestamptz not null default now(),
  revision            integer not null default 1,

  constraint memories_category_valid check (
    category in (
      'PERSONAL',
      'PREFERENCE',
      'RELATIONSHIP',
      'TASK',
      'HEALTH',
      'WORK',
      'LOCATION',
      'OTHER'
    )
  ),

  constraint memories_source_type_valid
    check (source_type in ('EXPLICIT', 'AUTOMATIC', 'IMPORTED')),

  constraint memories_confidence_valid
    check (confidence in ('HIGH', 'MEDIUM', 'LOW')),

  -- Smart Memory v0.4 §21: a memory can be pending confirmation, confirmed by
  -- the user, or superseded by newer information.
  constraint memories_confirmation_state_valid
    check (confirmation_state in ('UNCONFIRMED', 'CONFIRMED', 'SUPERSEDED')),

  constraint memories_importance_range
    check (importance between 0 and 100),

  constraint memories_revision_positive check (revision >= 1),

  -- A live memory must say something. A tombstone must not: deletion purges
  -- the content, and this constraint is what makes that purge mandatory rather
  -- than merely intended.
  constraint memories_live_has_content check (
    deleted_at is not null
    or (title is not null and char_length(trim(title)) > 0)
  ),
  constraint memories_tombstone_is_empty check (
    deleted_at is null
    or (title is null and summary is null and embedding is null and tags = '{}')
  ),

  constraint memories_title_length
    check (title is null or char_length(title) between 1 and 200),
  constraint memories_summary_length
    check (summary is null or char_length(summary) between 1 and 4000)
);

comment on table public.memories is
  'Long-term memories. Deletion purges content and retains a tombstone so '
  'peers can converge without the data outliving the delete.';

comment on column public.memories.embedding is
  'Semantic vector, populated by TASK 13. Nullable: a memory is real before it '
  'is indexed, and a placeholder vector would be indistinguishable from a '
  'genuine one.';

-- ---------------------------------------------------------------------------
-- memory_revisions
--
-- Every edit appends. Nothing is silently overwritten, so "why does Pulse
-- think this?" always has an answer (Smart Memory v0.3 §16).
--
-- payload_json holds the memory as it was. It is user content, so it is purged
-- by the same cascade as the memory itself.
-- ---------------------------------------------------------------------------
create table public.memory_revisions (
  id           uuid primary key default gen_random_uuid(),
  user_id      uuid not null
               references public.profiles (id) on delete cascade,
  memory_id    uuid not null
               references public.memories (id) on delete cascade,
  revision     integer not null,
  payload_json jsonb not null,
  changed_at   timestamptz not null default now(),
  changed_by   text not null default 'USER',

  constraint memory_revisions_changed_by_valid
    check (changed_by in ('USER', 'SYSTEM', 'IMPORT')),

  constraint memory_revisions_revision_positive check (revision >= 1),

  -- One row per revision per memory. Makes an append idempotent under retry
  -- rather than producing two records of the same change.
  constraint memory_revisions_unique unique (memory_id, revision)
);

comment on table public.memory_revisions is
  'Append-only history. An edit adds a revision; it never overwrites.';

-- ---------------------------------------------------------------------------
-- Indexes
--
-- user_id first on every one: RLS adds a user_id predicate to every query, so
-- it leads each composite.
--
-- NO VECTOR INDEX. TASK 13 adds HNSW together with the recall measurement that
-- makes its parameters meaningful.
-- ---------------------------------------------------------------------------
create index memories_user_id_created_at_idx
  on public.memories (user_id, created_at desc);

create index memories_user_id_category_idx
  on public.memories (user_id, category);

-- Partial: almost every read wants live memories, and excluding tombstones
-- keeps the index proportional to real data rather than to history.
create index memories_user_id_live_idx
  on public.memories (user_id, updated_at desc)
  where deleted_at is null;

create index memories_tags_idx
  on public.memories using gin (tags);

create index memory_revisions_memory_id_revision_idx
  on public.memory_revisions (memory_id, revision desc);

create index memory_revisions_user_id_idx
  on public.memory_revisions (user_id);

-- ---------------------------------------------------------------------------
-- updated_at
-- ---------------------------------------------------------------------------
create trigger memories_set_updated_at
  before update on public.memories
  for each row execute function pulse_auth.set_updated_at();

-- ---------------------------------------------------------------------------
-- Row level security
--
-- Same rule as every other user-owned table, and forced so the table owner is
-- subject to it too.
--
-- memory_revisions is protected in its own right. Knowing a memory id must not
-- expose its history: the revision payload contains the memory's content, so a
-- policy that only guarded the parent would leak exactly what deletion is
-- supposed to remove.
-- ---------------------------------------------------------------------------
alter table public.memories          enable row level security;
alter table public.memory_revisions  enable row level security;
alter table public.memories          force row level security;
alter table public.memory_revisions  force row level security;

create policy memories_select_own on public.memories
  for select to authenticated
  using (user_id = pulse_auth.current_user_id());

create policy memories_insert_own on public.memories
  for insert to authenticated
  with check (user_id = pulse_auth.current_user_id());

create policy memories_update_own on public.memories
  for update to authenticated
  using (user_id = pulse_auth.current_user_id())
  with check (user_id = pulse_auth.current_user_id());

create policy memories_delete_own on public.memories
  for delete to authenticated
  using (user_id = pulse_auth.current_user_id());

create policy memory_revisions_select_own on public.memory_revisions
  for select to authenticated
  using (user_id = pulse_auth.current_user_id());

-- A revision must belong to the caller AND to a memory the caller owns.
-- Without the second check, a caller could attach history to someone else's
-- memory -- a foreign key becoming an ownership bypass.
create policy memory_revisions_insert_own on public.memory_revisions
  for insert to authenticated
  with check (
    user_id = pulse_auth.current_user_id()
    and exists (
      select 1
      from public.memories m
      where m.id = memory_id
        and m.user_id = pulse_auth.current_user_id()
    )
  );

create policy memory_revisions_delete_own on public.memory_revisions
  for delete to authenticated
  using (user_id = pulse_auth.current_user_id());

-- No UPDATE policy on memory_revisions: history is append-only, so there is no
-- legitimate path that rewrites a past revision.

grant select, insert, update, delete on public.memories to authenticated;
grant select, insert, delete on public.memory_revisions to authenticated;

revoke all on public.memories, public.memory_revisions from public;


-- ===== 20260821000100_memory_retrieval.sql =====
-- ===========================================================================
-- 20260821000100_memory_retrieval.sql
--
-- TASK 13. The vector index and the settings that make it safe under row level
-- security.
--
-- A new file. TASK 03 and TASK 11 migrations are untouched.
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- HNSW index
--
-- Cosine, matching the canonical decision and the distance operator retrieval
-- uses (`<=>`). An index built for a different operator class is simply not
-- used by the planner -- silently, with no error and no warning, which is the
-- worst way to discover a mismatch.
--
-- Partial on `deleted_at is null`: tombstones have their embedding purged, so
-- indexing them would waste space on rows that can never match. It also keeps
-- the index proportional to live data rather than to history.
--
-- m and ef_construction are pgvector's defaults (16 / 64). They are not tuned,
-- and tuning them without measured recall on real data would be guesswork
-- dressed as engineering. The retrieval layer compensates at query time
-- instead, where the cost of being wrong is a slower query rather than a
-- rebuilt index.
-- ---------------------------------------------------------------------------
create index memories_embedding_hnsw_idx
  on public.memories
  using hnsw (embedding vector_cosine_ops)
  with (m = 16, ef_construction = 64)
  where deleted_at is null;

comment on index public.memories_embedding_hnsw_idx is
  'Approximate nearest neighbour over live memories, cosine distance. Query '
  'time uses hnsw.iterative_scan so RLS filtering cannot starve the result '
  'set; small corpora bypass this index entirely for exact recall.';

-- ---------------------------------------------------------------------------
-- Supporting index for filtered retrieval
--
-- Structured search filters on category and importance and orders by recency.
-- Leading with user_id because RLS adds that predicate to every query.
-- ---------------------------------------------------------------------------
create index memories_user_category_importance_idx
  on public.memories (user_id, category, importance desc, updated_at desc)
  where deleted_at is null;

-- ---------------------------------------------------------------------------
-- Backlog index
--
-- The indexer repeatedly asks "which of my memories have no vector yet?".
-- Without this that question is a sequential scan on every pass.
-- ---------------------------------------------------------------------------
create index memories_pending_embedding_idx
  on public.memories (user_id, created_at)
  where deleted_at is null and embedding is null;


-- ===== 20260925000100_turn_sequence.sql =====
-- ===========================================================================
-- 20260925000100_turn_sequence.sql
--
-- M6. A total order for conversation turns.
--
-- `conversation_turns.created_at` defaults to now(), which is the transaction
-- start time: every turn written inside one transaction carries the same
-- timestamp, and `order by created_at` then has no defined order between them.
-- The repository reverses a descending fetch to hand a model the tail of a
-- conversation oldest-first; with tied timestamps that reversal is undefined
-- and was observed returning the newest turn first.
--
-- An identity column is monotonic within the table regardless of clock or
-- transaction boundaries, so `(created_at, sequence)` is a total order that
-- agrees with insertion order. Existing rows are back-filled in physical order
-- when the column is added, which for rows with distinct timestamps changes
-- nothing about their relative order.
--
-- Additive only. Earlier migrations are untouched.
-- ===========================================================================

alter table public.conversation_turns
  add column sequence bigint generated always as identity;

comment on column public.conversation_turns.sequence is
  'Monotonic insertion order. Tie-breaker for created_at, which is the '
  'transaction start time and is shared by turns written in one transaction.';

-- Supports both `order by created_at, sequence` directions alongside the
-- existing (conversation_id, created_at) index.
create index conversation_turns_conversation_id_sequence_idx
  on public.conversation_turns (conversation_id, sequence);


-- ===== 20261128000100_usage_daily.sql =====
-- ===========================================================================
-- 20261128000100_usage_daily.sql
--
-- Beta: a daily allowance per person.
--
-- One row per person, per UTC day, per kind of use ('turn' for a message or a
-- spoken utterance, 'document' for a file read or asked about). The row holds a
-- number and nothing else -- no content, no text, no file name -- so the counter
-- says how much was used and never what for.
--
-- Why a table and not memory in the API process: a process-local counter starts
-- again at zero on every restart, and every deploy restarts the process. The
-- allowance exists to cap cost, so it has to survive that.
--
-- Ownership follows the rule of every other table: user_id =
-- pulse_auth.current_user_id(), enforced by row level security. The API only
-- ever touches the caller's own row. Deleting the person (profiles) deletes the
-- counters with them. There is no delete policy: a person cannot reset their
-- own allowance.
--
-- Additive only. Earlier migrations are untouched.
-- ===========================================================================

create table public.usage_daily (
  user_id  uuid not null
           references public.profiles (id) on delete cascade,
  day      date not null,
  kind     text not null,
  used     integer not null default 0,

  primary key (user_id, day, kind),

  constraint usage_daily_kind_valid check (kind in ('turn', 'document')),
  constraint usage_daily_used_nonnegative check (used >= 0)
);

comment on table public.usage_daily is
  'Daily use per person and kind, counted in whole actions. A number only, never content.';
comment on column public.usage_daily.day is
  'The UTC calendar day the use happened on.';

alter table public.usage_daily enable row level security;
alter table public.usage_daily force row level security;

create policy usage_daily_select_own on public.usage_daily
  for select to authenticated
  using (user_id = pulse_auth.current_user_id());

create policy usage_daily_insert_own on public.usage_daily
  for insert to authenticated
  with check (user_id = pulse_auth.current_user_id());

create policy usage_daily_update_own on public.usage_daily
  for update to authenticated
  using (user_id = pulse_auth.current_user_id())
  with check (user_id = pulse_auth.current_user_id());

grant select, insert, update on public.usage_daily to authenticated;
revoke all on public.usage_daily from public;


-- ===== 20261129000100_delete_own_account.sql =====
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

