# Pulse Permission Center

Pulse-level authorization: what it is, how it is decided, and why absence is a
denial.

> **An operating-system grant is never a Pulse grant.** The client asks the
> platform for microphone access; that is a separate question from whether the
> user has authorised *Pulse* to listen. The two are stored and enforced
> independently (Repository Blueprint §10), and this is the Pulse half.

---

## 1. The decision rule

One pure function, `evaluate(capability, state)`, decides everything. It is
synchronous and has no database, request or event loop, because the rule *is*
the security property and should be testable exhaustively — all 10 capabilities
× 5 states are enumerated in `test_permissions_rules.py`.

| Stored state | Result | Reason |
|---|---|---|
| *(no row)* | **denied** | `NOT_GRANTED` |
| `DENIED` | **denied** | `DENIED` |
| `PAUSED` | **denied** | `PAUSED` |
| `SESSION` | allowed | `GRANTED` |
| `ALWAYS` | allowed | `GRANTED` |
| *anything*, on an unavailable capability | **denied** | `NOT_AVAILABLE` |

### Fail-closed in three separate ways

Each covers a different mistake:

**No row means denied.** Absence is not a default grant. A capability added by
a future migration is refused until the user grants it, rather than being
silently open the moment the column exists.

**Paused means denied.** A pause is an active stop, not a soft preference.

**Unavailable means denied regardless of the row.** Even a stored `ALWAYS`
cannot activate Vision. A stray row, a bad migration or a direct database write
must not turn on a feature that has no implementation, and this is the
guarantee that it cannot.

`NOT_GRANTED` and `DENIED` both refuse, but stay distinguishable so a refusal
is diagnosable and the client can tell the user *which* permission to grant.

---

## 2. Capabilities

Ten, matching the `permissions_capability_valid` constraint exactly. A test
parses the migration and compares, so drift between the enum and the database
fails rather than lurking.

| Capability | Available in MVP |
|---|---|
| `MICROPHONE` | ✔ |
| `LONG_TERM_MEMORY` | ✔ |
| `FILES` | ✔ |
| `CALENDAR` | ✔ |
| `CONTACTS` | ✔ |
| `LOCATION` | ✔ |
| `NOTIFICATIONS` | ✔ |
| `CONNECTED_SERVICES` | ✔ |
| `CAMERA` | ✘ inert |
| `SCREEN_VISION` | ✘ inert |

States: `DENIED` · `SESSION` · `ALWAYS` · `PAUSED`
Scopes: `GLOBAL` · `FEATURE` · `APP` · `SESSION`

### Every capability explains itself

Product Specification v0.1 §6 requires each permission to say what information
is accessed and why, so every capability carries a purpose string returned by
`GET /v1/permissions`. A capability the product cannot explain is one it should
not be asking for.

The two inert ones say plainly: *"Not available in this version."* They are
shown rather than hidden, because a Permission Center that quietly omits things
is less honest than one that admits a toggle does nothing yet. Granting them
returns **409**.

---

## 3. Enforcing it in a route

```python
@router.post("/v1/voice/session")
async def open_voice_session(
    _: PermissionDecision = Depends(requires(Capability.MICROPHONE)),
) -> ...:
```

The dependency raises **403** before the route body runs, so a protected
capability fails closed even if the handler forgets to check — the handler never
executes. `test_guard_denies_when_permission_is_missing` asserts exactly that,
by proving the body was not reached.

The 403 body names the capability and the reason. That is not a leak: the caller
is authenticated and it is their own permission state, and they need to know
what to grant.

Every capability-using task from TASK 08 onward should use this rather than
inventing its own check.

---

## 4. Emergency controls

Product Specification v0.6 requires a single control that disables everything.
It has no other home in the task order, so it lives here.

| Endpoint | Effect |
|---|---|
| `POST /v1/permissions/pause` | Every `SESSION`/`ALWAYS` capability → `PAUSED` |
| `POST /v1/permissions/resume` | Every `PAUSED` capability → `SESSION` |

**Resume restores `SESSION`, not `ALWAYS`, and this is deliberate.** The schema
does not record what a permission held before it was paused, so a faithful
restore is impossible. Given that, under-granting is the only safe direction: an
`ALWAYS` permission comes back as `SESSION` and the user re-confirms it, whereas
the reverse would silently upgrade a one-session grant into a permanent one.

Pausing rather than denying keeps the fact that something *was* granted — the
difference between "stop now" and "forget that I ever agreed".

Restoring the prior state faithfully needs a column to remember it. Recorded as
a future requirement rather than worked around.

---

## 5. What `SESSION` actually means

A `SESSION` grant is dropped when the client next calls
`POST /v1/auth/session`. The schema has no column tying a grant to a particular
session, so session establishment is where the boundary is drawn.

**The limitation, stated plainly:** a grant persists until that call happens. A
client that never establishes a new session keeps the grant alive longer than
the name suggests. Binding a grant to a specific session identifier needs a
column; recorded as a future requirement.

---

## 6. Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/v1/permissions` | Every capability, its state and its purpose |
| `PATCH` | `/v1/permissions/{capability}` | Grant, deny, pause or resume one |
| `POST` | `/v1/permissions/pause` | Emergency stop |
| `POST` | `/v1/permissions/resume` | Lift a pause |

The first two follow Blueprint §18. All require authentication.

`GET` returns **all ten** capabilities, including those never touched — reported
as `DENIED` rather than omitted, so the Permission Center shows a complete
picture instead of an incomplete one.

`PermissionUpdateRequest` has no `user_id` and no `capability` field: ownership
comes from the verified token, and the capability is in the path so a body
cannot disagree with it. A structural test asserts it never gains one.

The client UI belongs to **TASK 22**.

---

## 7. Storage and isolation

Every read and write goes through `AuthenticatedSession`, so row level security
is the boundary here as everywhere else. **No service-role credential is used on
any path.** One user cannot read, grant or pause another's permissions even
holding the ids — covered in `test_permissions_db.py`.

The `permissions_granted_at_consistent` constraint means a granted permission
records *when* and a denied one does not pretend to; `set_state` sets
`granted_at` only for granting states.

---

## 8. Tests

| File | Needs a database | Covers |
|---|---|---|
| `test_permissions_rules.py` | No | The exhaustive 50-combination matrix, fail-closed cases, inert capabilities, enum/constraint agreement, purposes |
| `test_permissions_routes.py` | No | Listing, updates, 409 on unavailable, the guard allowing and denying, unauthenticated access |
| `test_permissions_db.py` | Yes | Persistence, uniqueness, `granted_at` consistency, pause/resume/expiry, cross-user isolation, a planted Vision grant still denied |

---

## 9. Known gaps

| Gap | Consequence |
|---|---|
| No `last_used_at` | Master §14 asks for last-use information. The column does not exist; needs a schema change. |
| No permission audit history | Permission Center Spec v0.1 §5 wants grant/use/requester history. Needs a `permission_events` table. |
| Resume cannot restore faithfully | Needs a column recording the pre-pause state. |
| `SESSION` is not bound to a session id | Needs a column; today the boundary is session establishment. |

All four are recorded in `docs/verification-debt.md` as future requirements, not
defects. None of them weakens the fail-closed guarantee.
