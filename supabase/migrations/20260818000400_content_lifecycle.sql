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
