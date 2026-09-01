# Pulse Multilingual Foundation

TASK 17: text language detection, a per-user preference, and cross-language
routing. **The canonical registry stays in `app/voice/languages.py`** — reused,
never duplicated.

---

## 1. The acceptance criterion

> *Language switching does not reset context.*

This holds because of what TASK 17 deliberately does **not** touch. Language is
recorded per turn, in `conversation_turns.language`. It is not part of
conversation identity, so switching mid-conversation changes one column on one
row — history, memory and the conversation itself are untouched.

A test walks a Hungarian exchange, switches to English, and asserts the same
conversation still holds all three turns with languages `("hu", "hu", "en")`.

---

## 2. Detection

Deterministic and rule-based, on two signal families:

**Diacritics** are the strongest evidence. `ő`/`ű` appear in essentially no
language but Hungarian; `ľ`/`ŕ` mark Slovak, `ř`/`ě` Czech, `і`/`ї` Ukrainian
against Russian's `э`/`ы`. One such character settles a question that word
frequency would take a paragraph to answer.

**Function words** — the closed class every sentence uses, short and far more
stable than content vocabulary.

Measured: **15/15 canonical languages identified**, including the pairs that
share most function words (cs/sk, uk/ru).

### Refusing to guess

`detect()` returns `None` when the score is under 0.25 or the margin under 0.15.
**A wrong detection is worse than none**: none falls back to the user's stated
preference, while a wrong one overrides it and answers a Hungarian speaker in
Slovak. Ambiguous Latin text, very short strings without a marker, and languages
outside the fifteen all return `None`.

---

## 3. Routing

Reuses `resolve_output_language`, which already owns the precedence rule:

1. a locked preference, if speakable;
2. the detected language, if speakable;
3. the fallback, disclosed.

**A locked preference governs output while detection keeps running**, so a
Hungarian-locked user quoting an English phrase is still answered in Hungarian —
and `substituted` is set so Pulse can say it switched rather than doing so
silently.

A transcriber-supplied language beats text detection: the transcriber heard the
audio, and a transcript may already have lost the evidence.

---

## 4. Preference

Stored in `profiles.locale` (existing column — no schema change). Setting an
unsupported language is **refused**, not stored: a preference Pulse cannot
honour would be a setting that silently does nothing. Clearing returns the user
to per-turn detection.

| Method | Path |
|---|---|
| `GET` | `/v1/language` |
| `PUT` | `/v1/language` |
| `POST` | `/v1/language/detect` |

---

## 5. Tests

| File | Needs a database | Covers |
|---|---|---|
| `test_language_detection.py` | No | 12 tests / 30 assertions executed: all fifteen languages, cs↔sk, uk↔ru, refusal cases, determinism |
| `test_language_service_db.py` | Yes | 17 tests: preference round-trip, cross-user isolation, routing precedence, and the acceptance criterion |
