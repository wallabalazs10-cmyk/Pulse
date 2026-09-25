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
