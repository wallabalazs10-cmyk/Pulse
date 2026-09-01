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
