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
