# Pulse Client — Orb and Core Conversation UI

TASK 20: Orb states, conversation screen, loading/error states and the
accessibility foundation.

---

## 1. The Orb

Six states, from UX Bible v0.4 §17 and Design System v0.1 §3:

| State | Motion | Meaning |
|---|---|---|
| `idle` | breathing | present, doing nothing |
| `listening` | pulse | microphone open |
| `thinking` | rotating light | producing a response |
| `speaking` | wave | talking |
| `permission` | **still**, warm highlight | needs permission |
| `error` | **still**, muted | something failed |

`permission` and `error` deliberately do **not** animate. Motion reads as
"working", which is the opposite of "waiting for you". And `error` is its own
state rather than a variant of idle — an error that looks like calm is an error
the user never learns about. Its colour is muted per §17: minimal indication
without alarming colours.

Only `thinking` draws something that travels, because it is the only state where
the user is waiting on work.

---

## 2. Orb state is derived, never assigned

`ConversationState.orbState` is a **getter** computed from the phase. Two fields
that must agree eventually disagree, and the one the user sees is the Orb — so
it is computed from the single source of truth.

| Phase | Orb |
|---|---|
| `ready` | idle |
| `sending` | thinking |
| `streaming` | speaking |
| `awaitingPermission` | **permission** |
| `failed` | **error** |

A permission request is not a failure, and the two surfaces differ: a warm
banner that asks, versus a dismissible one that reports.

---

## 3. There is no second path around the Tool Gateway

The client reaches the server through `PulseApiClient` and nothing else.
Verified by executing structural checks: `package:http` appears in no other
file, all three `Uri.parse` calls live in that one client, there is no
client-side tool registry or executor, and nothing calls `/v1/tools`.

A UI action becomes an HTTP request. The registry, validation, permission and
confirmation gates cannot be routed around from the client because there is no
second path to route around them *to*.

**No credentials.** Executed checks for `api_key`, `apiKey`, `anthropic`,
`elevenlabs`, `openai`, `tavily`, `service_role`, `xi-api-key` and `Bearer ` —
all absent from `lib/`.

---

## 4. Partial replies are never shown as finished

A stream that ends without `response_completed` produces an error, and the
in-flight reply is discarded rather than left on screen looking whole. This is
the same rule the server applies when it refuses to persist a partial turn — a
client that kept it would tell the untruth the server declined to.

While arriving, a reply renders in italic so a half-finished answer is visibly
unfinished.

Raw exceptions never reach the user: they can carry a URL, a header or an
internal path, none of which help the person reading them.

---

## 5. Accessibility foundation

UX Bible v0.2 §10: voice, text and touch should give an equivalent experience.
The Orb communicates entirely through animation, so without this a screen-reader
user would have no idea what Pulse is doing.

- Every state has a **distinct** screen-reader label — two states sharing one
  are two states a user cannot tell apart.
- The Orb is a `liveRegion`, so state changes are announced.
- **Reduced motion** is read from `MediaQuery.disableAnimations`, so a user who
  has already told their OS they get motion sick does not have to tell Pulse
  separately. With motion off, state still reads through colour, the label and
  the caption beneath the Orb.
- The state is drawn as text as well as animation.
- Turns are labelled "You said" / "Pulse said".
- Banners are live regions.
- Minimum 48dp tap target on the Orb.

---

## 6. Usable without technical controls

The acceptance criterion. The screen has an Orb, the conversation, and one text
field. No model picker, no token counter, no retry toggle, no request id —
verified against the code (comments stripped).

---

## 7. Tests

`test/orb_state_test.dart` — state completeness, distinct labels, non-animating
decision states, phase→Orb mapping, retry-after-failure.

`test/conversation_controller_test.dart` — complete stream, early stop, error
event, permission refusal, unknown event tolerance, transport failure not
leaking internals, empty message, error dismissal.

**Neither has been executed**: no Dart or Flutter toolchain exists in the build
environment used for this task.


---

## 8. Memory Center (TASK 21)

Full management of stored memories: list, search, edit, delete one, delete all,
and ask why each exists.

### Four ways to show zero rows

The distinction the screen is built around. All four produce an empty list and
mean entirely different things:

| Situation | What the user sees |
|---|---|
| Loading | Spinner, announced to screen readers |
| **Memory switched off** | "Long-term memory is switched off — anything saved earlier is still there" |
| Search with no matches | "No memories match that" |
| Genuinely nothing saved | "Pulse has not saved anything yet" |

The second is the one worth engineering for. A 403 from the server becomes a
distinct `PermissionRequiredException`, caught separately from every other
failure, producing a distinct `MemoryPhase.disabled`. Without that, someone who
switched memory off would be told they have no memories — a false statement
about their own data.

### Deletion is never optimistic

The list updates **after** the server confirms. Showing a memory as gone when it
may still be there is the one thing a delete screen must not do, and deletion is
exactly where a user needs to trust the screen.

Both destructive paths confirm first, and the copy names what is lost — deletion
purges the content and the revision history server-side, so "are you sure?"
would not be telling the user enough.

### Explainability

Smart Memory v0.3 §16. Each memory shows why Pulse holds it — the source
reason, whether the user confirmed it, how many versions exist — and the full
revision history. A failed explanation **says so** rather than rendering
nothing, because an empty section reads as "there is no reason", which is a
different and worse claim.

Editing invalidates both providers, so the explanation reflects the edit that
just happened rather than the state before it.

### `is_indexed` is worded honestly

The flag reports that an embedding exists — **not** that a search index is
available. The UI says "Searchable by meaning" / "Not yet searchable by
meaning", which is true of embedding presence; "indexed" would imply knowledge
about the index the client does not have.

### Search ranking belongs to the server

Results are rendered in the order received. Re-sorting on the client would
silently override TASK 13's relevance ranking.


---

## 9. Permission Center (TASK 22)

States, revoke, pause/resume and the explanation for every capability.

### The acceptance criterion is cross-feature

> *Revoking a permission immediately blocks the related capability.*

The server enforces this on every request, but a client holding stale screens
would still **look** as though the capability worked — which is
indistinguishable from the revocation not working. So a change to
`LONG_TERM_MEMORY` reloads the Memory Center, which then receives the server's
403 and shows itself as switched off. Pause and resume propagate the same way.

### Explanations come from the server

`purpose` is rendered as sent. Product Specification v0.1 §6 requires every
permission to explain itself, and one wording in one place is the only way that
stays true — copy written in the client would drift from what the backend
actually enforces.

### Unavailable capabilities are shown, flagged and not togglable

Vision appears with its toggle disabled and the label "Not available yet". A
settings screen that quietly omits things is less honest than one that says a
toggle does nothing yet.

The client mirrors the server's rule exactly: only `SESSION` and `ALWAYS` read
as active, and an unavailable capability never does **regardless of stored
state**.

A 409 from the server becomes a `CapabilityUnavailableException` and surfaces as
a **notice, not an error** — the user did nothing wrong, and "status 409" tells
them nothing.

### Pause and resume are honest

Pausing is confirmed first and the copy says nothing is deleted. Resuming
reports that permissions came back **for this session only**, because the server
does not record what they were before a pause — a user who set something to
"always" and finds it on "this session" deserves the reason rather than
suspecting a bug.

Both controls are hidden when they would do nothing: a control that does nothing
teaches people that controls do nothing.
