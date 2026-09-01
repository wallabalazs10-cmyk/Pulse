# Pulse Database

Schema, ownership model and row level security for the Pulse backend.

> **The rule everything else follows:** ownership is enforced by PostgreSQL, not
> by FastAPI. Knowing another user's row id must be worthless. Application-layer
> checks are defence in depth, never the boundary.

---

## 1. Migrations

All schema lives in `supabase/migrations/`, applied in filename order.
Deterministic, ordered, and repeatable in a fresh environment.

| Migration | Contents |
|---|---|
| `20260818000100_auth_context.sql` | `pulse_auth` schema, `current_user_id()`, `set_updated_at()`, `authenticated` role |
| `20260818000200_core_tables.sql` | Six core tables, constraints, foreign keys, indexes, `updated_at` triggers |
| `20260818000300_rls_policies.sql` | RLS enabled and forced, policies, grants |
| `20260818000400_content_lifecycle.sql` | Orphaned-content cleanup trigger |
| `20260818000500_supabase_auth_link.sql` | `profiles.id` → `auth.users(id)`, guarded, Supabase-only |

**A migration applied to a shared environment is immutable.** Corrections land
as new migrations, never as edits. Order of application is always development →
staging → production, never directly to production.

There is **no seed data**. Nothing in the schema requires it, and fabricated
users would be indistinguishable from real ones in a database whose whole
purpose is holding personal memory.

### Applying migrations

```bash
supabase db push                    # development project
supabase db reset                   # drop, recreate, re-apply everything
supabase migration list             # what is applied where
```

Against a plain PostgreSQL instance (local tests, CI):

```bash
for f in supabase/migrations/*.sql; do psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f "$f"; done
```

`20260818000500` detects the absence of the Supabase `auth` schema and skips its
foreign key with a notice, so the same set applies cleanly to both.

---

## 2. Tables

```
profiles ──┬── devices
           ├── permissions
           ├── conversations ──── conversation_turns
           ├── conversation_contents ──┘ (via content_ref)
           └── conversation_turns
```

| Table | Ownership column | Purpose |
|---|---|---|
| `profiles` | `id` | One row per authenticated user |
| `devices` | `user_id` | Registered devices |
| `permissions` | `user_id` | Pulse-level capability grants |
| `conversations` | `user_id` | Conversation threads |
| `conversation_contents` | `user_id` | Turn payloads |
| `conversation_turns` | `user_id` | Turn metadata |

The canonical relationship is `conversation_turns.content_ref` →
`conversation_contents.id`. It must not be replaced by an alternative.

**Why content is separate from turn metadata:** separating them simplifies
synchronization and auditing, and gives deletion one place to purge text while
metadata survives long enough to converge across devices.

**Why `conversation_contents.user_id` is denormalised:** it makes the RLS policy
a single indexable predicate instead of a join through turns and conversations,
on a table that every conversation read touches.

**Why `conversation_turns` has no `updated_at`:** a turn that has been said
cannot be unsaid. Corrections are new turns.

### Types

`uuid` for entity ids, `timestamptz` for every timestamp, `text` for
user-facing strings. No `jsonb` in this schema — none of these entities has
genuinely extensible structure, and using it here would replace relational
structure rather than complement it.

---

## 3. Constraints

Closed sets are enforced in the database because they are invariants that must
never be violated:

| Column | Allowed |
|---|---|
| `conversation_turns.role` | `user`, `assistant`, `system` |
| `permissions.state` | `DENIED`, `SESSION`, `ALWAYS`, `PAUSED` |
| `permissions.scope` | `GLOBAL`, `FEATURE`, `APP`, `SESSION` |
| `permissions.capability` | The 10 canonical capabilities |
| `conversation_contents.content_type` | `text`, `audio_transcript` |
| `devices.platform` | `android`, `windows`, `ios`, `macos`, `linux`, `web` |

Deliberately **not** over-constrained:

- Language and locale use a permissive BCP-47 pattern
  (`^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$`) rather than an enum of the 15 MVP
  languages. Adding a language must stay a data change.
- `platform` accepts deferred targets, so shipping iOS later needs no migration.

Two consistency constraints worth naming:

- `permissions_granted_at_consistent` — a granted permission records *when*, and
  a denied one does not pretend to.
- `conversation_turns_content_ref_unique` — one turn per content row, which is
  what makes the orphan-cleanup rule in §5 unambiguous.

---

## 4. ON DELETE behaviour

| Foreign key | Behaviour | Why |
|---|---|---|
| `devices.user_id` → `profiles.id` | `CASCADE` | Meaningless without its owner |
| `permissions.user_id` → `profiles.id` | `CASCADE` | Same |
| `conversations.user_id` → `profiles.id` | `CASCADE` | Same |
| `conversation_contents.user_id` → `profiles.id` | `CASCADE` | Same |
| `conversation_turns.user_id` → `profiles.id` | `CASCADE` | Same |
| `conversation_turns.conversation_id` → `conversations.id` | `CASCADE` | A turn cannot outlive its thread |
| `conversation_turns.content_ref` → `conversation_contents.id` | **`NO ACTION DEFERRABLE INITIALLY DEFERRED`** | See below |
| `profiles.id` → `auth.users.id` | `CASCADE` (Supabase only) | One delete removes everything a user owns |

**The deferred constraint is the deliberate one.** `RESTRICT` looks like the
obvious choice — a turn should never point at missing content. But it would make
deleting a profile fail: the cascade may reach `conversation_contents` before it
reaches the `conversation_turns` that reference them, and `RESTRICT` is checked
immediately, row by row.

Deferring the check to commit gives both properties at once. Within a
transaction a turn may never be left pointing at content that is gone, and a
full user deletion — which removes turns and contents together — still succeeds.

`test_deleting_a_profile_removes_all_owned_data` exists specifically to catch a
regression here.

---

## 5. Orphaned content

`conversation_contents` has no foreign key *to* a conversation; it is reached
only through `conversation_turns.content_ref`. So deleting a conversation
cascades its turns and would leave content rows behind, referenced by nothing
and unreachable forever.

`conversation_turns_delete_orphaned_content` (AFTER DELETE on turns) removes the
referenced content once no turn references it. Storage that can never be read is
exactly the residue a memory-and-deletion product must not accumulate.

The trigger runs `SECURITY INVOKER` — the caller's own privileges, through the
same policies as any other statement. A `SECURITY DEFINER` trigger here would be
a standing privilege-escalation surface for no benefit.

---

## 6. Row level security

Enabled **and forced** on all six tables. `FORCE` matters: without it the table
owner bypasses every policy, and the entire test matrix would pass for the wrong
reason.

Every policy resolves the caller through `pulse_auth.current_user_id()`, which
reads the JWT `sub` claim set on the connection.

```
user_id = pulse_auth.current_user_id()
```

### Three properties

**1. Ownership is enforced in the database.** Knowing another user's
`conversation_id`, `content_ref`, device id or permission id grants nothing.

**2. Ownership cannot be reassigned.** Every `UPDATE` policy carries both
`USING` (which row may be touched) and `WITH CHECK` (what it may become), so
rewriting `user_id` is rejected rather than silently moving the row out of view.

**3. Child tables are protected in their own right.** `conversation_turns` is
not safe merely because `conversations` is. A turn carries its own `user_id`
policy **and** must prove the conversation and content it points at belong to
the same caller — otherwise a foreign key becomes an ownership bypass.

### Fail-closed default

An unauthenticated connection resolves `current_user_id()` to `NULL`, and
`user_id = NULL` is never true. Zero rows, on every table, by construction.

### Why a Pulse-owned identity function

`pulse_auth.current_user_id()` has the same semantics as Supabase's
`auth.uid()`, but keeps migrations runnable on plain PostgreSQL (local tests and
CI), accepts both claim shapes Supabase has used, and gives one place to change
if the claim source moves.

---

## 7. Connection and session safety

The backend connects as its own database user, then **per transaction** assumes
the `authenticated` role and publishes the identity claim:

```sql
select set_config('request.jwt.claims', '{"sub":"<uuid>", ...}', true);
set local role authenticated;
```

Both use `SET LOCAL`, so both are discarded at commit. That is what makes this
safe under **transaction-mode pooling** (Supavisor, PgBouncer): no session state
survives to the next pooled client.

### The guard

`SET LOCAL` being transaction-scoped is also the hazard — a query issued outside
that transaction carries no claim and no role. Rather than rely on remembering,
the raw connection is never handed out:

```python
async with database.authenticated_session(user_id) as session:
    rows = await session.fetch("select ... from conversations")
```

- `Database` has no public `pool` attribute and uses `__slots__`, so one cannot
  be added later by accident.
- `authenticated_session(None)` raises `UnauthenticatedQueryError` rather than
  returning an empty result — a missing identity fails loudly instead of looking
  like "this user has no data".
- `AuthenticatedSession` cannot be constructed without a `user_id`.
- Repositories take an `AuthenticatedSession`, never a connection or a pool.

`test_database_session.py` asserts each of these, including the exact public
surface of `Database`.

### Privileged access

`privileged_session(reason=...)` is the only escape hatch, reserved for
migrations, scheduled maintenance and cross-user administrative work. `reason`
is required and unused on purpose: it forces each call site to justify itself in
code and makes the whole set greppable during security review. **Never from a
request path.**

Normal user operations require no service-role credential at any point.

### How identity arrives

TASK 04 implements `get_current_user_id` in `app/api/dependencies.py`
(Supabase JWT verification via JWKS). Until then it raises, so a route wired up
early fails visibly rather than querying anonymously.

```
request → get_current_user_id (TASK 04)
        → get_database
        → get_authenticated_session  → transaction + claim + role → RLS
```

---

## 8. Indexes

`user_id` on every user-owned table: RLS adds a `user_id` predicate to every
query, making it the single most important access path in the schema.

| Index | Access pattern |
|---|---|
| `devices (user_id)` | Device list |
| `permissions (user_id, capability)` | Permission lookup |
| `conversations (user_id, last_activity_at desc)` | Recent conversations |
| `conversation_contents (user_id, created_at desc)` | Content by recency |
| `conversation_turns (user_id)` | Ownership filtering |
| `conversation_turns (conversation_id, created_at)` | Turns in order |

**No vector indexes.** pgvector and HNSW belong to TASK 11.

---

## 9. Running the tests

The 13-test matrix from the task specification, plus supporting guarantees,
lives in `tests/test_rls_policies.py`. It needs a live PostgreSQL instance and
skips entirely without one.

```bash
createdb pulse_test
cd services/pulse_api
TEST_DATABASE_URL=postgresql://postgres@localhost:5432/pulse_test pytest tests/test_rls_policies.py -v
```

The suite applies every migration to a clean schema before running, so a rerun
always starts from the same state.

**The harness drops the `public` schema.** `TEST_DATABASE_URL` is therefore
checked before anything runs, not merely documented: a Supabase host is refused
outright, and any non-local host is refused unless the database name contains
`test`. A warning in a docstring is not a control.

CI runs this against `postgres:16` on every pull request, so the matrix is
verified even when no local database is available.

Boundary tests that need no database:

```bash
pytest tests/test_database_session.py
```

### Resetting a development database

```bash
supabase db reset        # Supabase project
dropdb pulse_test && createdb pulse_test    # local test database
```

---

## 10. What this task does not do

Authentication (TASK 04) · Permission Center logic (TASK 05) · repositories and
domain queries · memory tables, pgvector, embeddings and HNSW (TASK 11) ·
`memory_revisions`, tombstones and sync (TASK 26) · `permission_events` and
`last_used_at` (TASK 05/22) · the `languages` registry.

> **Note on the languages registry:** the Final Canonicalization Report placed
> it in TASK 03-A, but the TASK 03 specification does not list it among the core
> tables and asks for seed data only where genuinely necessary. It has been left
> out. It must land before TASK 17 (Multilingual Foundation), and TASK 10 reads
> it to decide whether TTS is available for a detected language.
