# Pulse Knowledge Adapter

Live information behind a source abstraction (Blueprint §16). Master §13: for
time-sensitive requests the model's static knowledge is **not sufficient by
itself**.

---

## 1. Failure is explicit, never silence

The acceptance criterion has two halves, and the second is the harder one.

An empty `KnowledgeResponse` means *"I searched and found nothing"* — a real
answer. A failed lookup means *"I never looked"*. If those collapse into the
same empty tuple, the Brain reads "nothing relevant exists" and answers from
training data — which is precisely what the Knowledge layer exists to prevent.
Answering "what's the score right now" from static knowledge is worse than
saying nothing: it is confidently stale.

So failures raise `KnowledgeUnavailableError` with a reason:

| Reason | Retryable |
|---|---|
| `NOT_CONFIGURED` | no |
| `NO_SOURCE_FOR_DOMAIN` | no |
| `STALE_RESULT` | yes |
| `PROVIDER_ERROR` · `TIMEOUT` · `RATE_LIMITED` · `INVALID_RESPONSE` | yes / yes / yes / yes |

`NullKnowledgeSource` raises on use. `BrainKnowledgePort` returns an explicit
`[live lookup unavailable: …]` note rather than an empty tuple, because the
Brain's port signature (`tuple[str, ...]`) would otherwise swallow the failure.

---

## 2. Freshness is enforced, not advisory

| Window | Provider window | Rejects |
|---|---|---|
| `LIVE` | 1 day, news topic | anything older |
| `RECENT` | 14 days | anything older |
| `ANY` | unbounded | nothing |

A `LIVE` request that retrieves only stale material raises `STALE_RESULT`
rather than returning a thin answer. "Here is something from last week" in reply
to "what is the score now" is a wrong answer delivered confidently.

**Publication date is used as the result's timestamp**, not fetch time. A page
published last year does not become current because it was fetched a second ago.

---

## 3. Domain routing refuses rather than approximates

Only `GENERAL_WEB` has a source. `SPORTS`, `WEATHER`, `SCHEDULES` and `PRICES`
route somewhere explicit and are refused with `NO_SOURCE_FOR_DOMAIN` — never
handed to a general web search wearing a live-sports-feed label. A
plausible-looking wrong answer is worse than an honest refusal.

`fetch()` is likewise reported unsupported rather than emulated with a search
for the URL, which would return something that is not the requested document.

---

## 4. Provenance (Blueprint §16.2)

Every result carries `source_id`, `retrieved_at`, `publisher`, `freshness`,
`confidence` and `canonical_url`. Without `retrieved_at` a caller cannot tell a
result from thirty seconds ago from one served out of a cache an hour later —
the exact distinction a freshness-sensitive request turns on.

---

## 5. Isolation

`sources/tavily.py` is the only module that knows the provider exists.
Executed checks: no provider name in code outside the adapter and factory, the
endpoint nowhere else, `httpx` nowhere else in the package, the Brain importing
no source, and no credential literal anywhere. The credential is never echoed in
an error — provider bodies can contain both the query and the key.

---

## 6. Configuration

| Variable | Default |
|---|---|
| `KNOWLEDGE_PROVIDER` | `tavily` |
| `KNOWLEDGE_API_KEY` | — (server-only, `SecretStr`) |
| `KNOWLEDGE_TIMEOUT_SECONDS` | 10 |

Unconfigured or unknown → null source, which raises on use.

---

## 7. Tests

`test_knowledge.py` — 26 tests: explicit failure for every reason, freshness
enforcement in both directions, publication-date handling, provenance, domain
refusal, credential non-disclosure, and the Brain port surfacing failure.
