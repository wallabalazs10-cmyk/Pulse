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
