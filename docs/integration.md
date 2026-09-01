# Pulse Integration Verification (TASK 27)

Turning task-level implementations into one coherent system. Integration
verification, not new features.

---

## 1. The defect this task existed to find

**The client never authenticated.** Every server route depends on
`get_authenticated_session`, which requires `Authorization: Bearer <token>`.
The Dart client sent only `content-type`.

Every authenticated call — conversations, memories, permissions, tools — would
have returned **401**. Each task was correct in isolation: TASK 04 built
verification, TASK 20–22 built the screens, and nobody owned the seam between
them. It is invisible in any single-module test and obvious the moment the two
sides are reconciled.

**Fixed minimally.** An `AuthTokenProvider` interface, supplied through
Riverpod, asked per request. Acquiring and refreshing tokens stays the Supabase
SDK's job (TASK 29) — a token store here would duplicate the SDK and create a
second place for a session to go stale. Headers are fetched per request rather
than cached, because a cached header keeps sending an expired token until the
app restarts.

---

## 2. Contract reconciliation

Two directions, both executed by parsing the real source:

**Server → client.** Every `json['key']` the Dart models read was checked
against the fields of all 33 server response models. **28 keys across 3 files,
zero mismatches.**

**Client → server.** Every URL the client builds was normalised and matched
against the 35 routes the server registers. **14 URLs, all resolve.**

---

## 3. Migrations

7 migrations, timestamps strictly increasing, every foreign key referencing a
table created earlier or in the same file. `auth.users` is Supabase-managed and
exists before ours run.

---

## 4. Configuration

All 41 `Settings` fields have registry entries. One genuine gap was found and
fixed: **`EMBEDDING_TIMEOUT_SECONDS`** existed in config and in the env
templates but not in the registry — the registry is the documented deployment
contract, so an unregistered variable is one operators have no reason to know is
tunable.

---

## 5. Boundaries re-verified after integration

- **Permission:** a denied capability never reaches the response generator.
- **Convergence:** provider failure and truncated streams never persist; the
  Brain and the turn tracker agree.
- **Tools:** unregistered refused; a denied capability means the executor never
  runs.
- **Observability:** user content never survives the integrated log path.
- **Provider isolation:** no vendor name outside its adapter; no provider name
  or credential anywhere in the client.

---

## 6. What could not be executed

No network and no packages in this environment. `pip install` fails with *"no
matching distribution"* even with `--break-system-packages`, so this is not a
PEP 668 restriction — the index is unreachable.

**pytest, ruff, mypy, Dart, Flutter and PostgreSQL are all absent and could not
be run.** Everything claimed as executed above was run with the standard
library alone.
