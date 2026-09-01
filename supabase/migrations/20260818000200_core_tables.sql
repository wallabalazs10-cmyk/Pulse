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
