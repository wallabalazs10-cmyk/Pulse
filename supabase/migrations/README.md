# Migrations

SQL migrations applied in filename order. **Immutable once applied to a shared
environment** — corrections land as new migrations, never as edits.

| Migration | Contents |
| --- | --- |
| `20260818000100_auth_context.sql` | `pulse_auth` schema, `current_user_id()`, `set_updated_at()`, `authenticated` role |
| `20260818000200_core_tables.sql` | Core tables, constraints, foreign keys, indexes, triggers |
| `20260818000300_rls_policies.sql` | RLS enabled and forced, policies, grants |
| `20260818000400_content_lifecycle.sql` | Orphaned-content cleanup trigger |
| `20260818000500_supabase_auth_link.sql` | `profiles.id` → `auth.users(id)`, guarded, Supabase-only |
| `20261128000100_usage_daily.sql` | Beta daily allowance: `usage_daily` (a count per person, UTC day and kind), RLS, no delete |
| `20261129000100_delete_own_account.sql` | Beta account deletion: `pulse_auth.delete_own_account()` (security definer, no argument; deletes the caller's profile cascade and sign-in) |

Apply:

```bash
supabase db push      # development project
supabase db reset     # drop, recreate, re-apply
```

Order of application is always development → staging → production. Never
directly to production.

Full schema documentation, ON DELETE rationale and the RLS design:
**[`docs/database.md`](../../docs/database.md)**.

Not created here: memory tables, pgvector and HNSW (TASK 11); `permission_events`
(TASK 05); the `languages` registry.
