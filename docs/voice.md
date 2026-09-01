# Pulse Voice Foundation

Realtime speech recognition, session lifecycle and language handling.

> **TASK 09 is the abstraction.** The interfaces, the lifecycle and a scriptable
> mock. No provider credential is used and no ElevenLabs adapter exists —
> that is TASK 10. Live provider behaviour is **PENDING VERIFICATION**
> throughout.

---

## 1. The server/client boundary

```
device microphone
    │  binary frames over WebSocket
    ▼
Pulse API              ← holds the provider connection
    │
    ▼
STTProvider → (TASK 10) ElevenLabs Scribe v2 Realtime
```

**No provider credential ever reaches the client.** That is the entire reason
audio takes this detour rather than going straight from the device to a
transcriber. A test asserts the voice route's source contains no credential
token.

Blueprint §18 names `POST /v1/voice/session`. REST cannot carry duplex audio, so
the canonical transport decision applies — SSE for text, WebSocket for voice —
and the path is kept.

### Wire protocol

| Direction | Frame | Meaning |
|---|---|---|
| client → server | binary | audio |
| client → server | text | `{"type": "interrupt" \| "close"}` |
| server → client | text | voice events, JSON |

Control messages share the socket so **an interrupt cannot queue behind
buffered audio** — the one message that must arrive immediately.

### Authentication happens before acceptance

Identity, then permission, then `accept()`. An accepted socket is one the user
reasonably believes is listening, so refusing after the upgrade would mean
showing a listening indicator for a microphone Pulse may not use.

The token may arrive in the `Authorization` header (preferred) or an
`access_token` query parameter, because browsers cannot set headers on a
WebSocket handshake. The query form is a real exposure — query strings reach
access logs — and is documented as such rather than treated as equivalent.

---

## 2. Session lifecycle

Blueprint §13.2 states the states; this module makes them enforceable.

```
IDLE ──▶ LISTENING ──▶ PROCESSING ──▶ SPEAKING ──▶ INTERRUPTED
  ▲          │              │            │              │
  └──────────┴──────────────┴────────────┴──────────────┘
                     ERROR ──▶ IDLE
```

16 legal transitions out of 36 pairs. Invalid ones raise.

**The state machine is not bookkeeping.** Blueprint §13.3 requires the client to
surface microphone state clearly, and it can only do that if the server's notion
of the state is honest. A session that is not `LISTENING` **refuses** audio
rather than quietly accepting it — an indicator reading "not listening" while
frames are being transcribed would be the worst possible bug in this module.

**`INTERRUPTED` is not an error.** Voice Spec §3 and Brain v0.6 §54: if the user
speaks while Pulse is speaking, Pulse stops. It is a legitimate ending, so it
carries no error and returns cleanly to `LISTENING`.

`interrupt()` is **never refused**, from any state. Refusing an interrupt
because of the current state is the one refusal a user cannot forgive.

---

## 3. Partial versus final transcripts

The distinction is load-bearing:

| | Shown to the user | Sent to the Brain |
|---|---|---|
| `PARTIAL` | yes, as live feedback | **never** |
| `FINAL` | yes | yes, if non-blank |

Acting on a guess that is about to be revised is how an assistant answers the
wrong question. `Transcript.is_actionable` encodes it, and every transcript
event carries an explicit `is_final` field rather than relying on the event name
— so a client switching on one field cannot act on a revisable guess.

---

## 4. Language

The registry holds the canonical fifteen with **per-capability flags**, not a
flat list:

`en · hu · de · fr · es · it · pt · nl · pl · cs · sk · ro · uk · tr · ru`

Speech recognition and synthesis cover different sets, so a language can be
transcribable without being speakable. A flat list would let Pulse transcribe a
language it cannot answer in, and the failure would surface as silence at the
end of an otherwise working turn.

**Hungarian is why this is concrete.** Multilingual v2 covers 29 languages and
does not include Hungarian; Flash v2.5 covers 32 and does. The canonical TTS
choice is `eleven_flash_v2_5` precisely so every language here is speakable, and
this registry is where that is checked rather than assumed.

### Switching languages preserves context

Voice Spec §5. A detected language change updates what Pulse answers in; it
never resets the session or the conversation id.

`resolve_output_language(detected, preferred)` returns `(code, substituted)`:

| Detected | Locked | Answer | Disclosed |
|---|---|---|---|
| `hu` | — | `hu` | no |
| `en` | `hu` | `hu` | **yes** |
| `hu` | `hu` | `hu` | no |
| `ja` | — | `en` | **yes** |
| `ja` | `hu` | `hu` | **yes** |

A **lock governs output while detection keeps running**, so a Hungarian-locked
user can be transcribed speaking English and still be answered in Hungarian.
Whenever the answer is not in the language the user spoke, `substituted` is true
so the caller can say so — Constitution R4 applies to language as much as to
facts.

### Relationship to the database

The canonicalization report placed a `languages` table in TASK 03; the TASK 03
specification did not include it, so it does not exist. `app/voice/languages.py`
is the code-level source of truth meanwhile and the **seed source** for that
table when it lands (before TASK 17) — `seed_rows()` exists so the migration
cannot restate the list and drift from it.

---

## 5. Reconnect and failure

A retryable failure reconnects, passing the last **final** transcript as
`prior_text` so a resumed session continues rather than restarting
mid-sentence. The canonical provider documents this as text conditioning.

Only retryable failures are retried. Retrying an unconfigured provider would
burn budget and delay the honest answer, so `NOT_CONFIGURED` goes straight to
`ERROR`. Attempts are bounded (default 2).

**The unavailability rule, inherited from TASK 07:** an unreachable transcriber
is never representable as an empty transcript. Silence is a real observation —
the user said nothing. An outage means we do not know what they said. Answering
the first as if it were the second is how an assistant responds to a question it
never heard. `NullSTTProvider` therefore **raises** and never yields.

---

## 6. Audio is never persisted

Frames are forwarded to the transcriber and dropped. Nothing in `app/voice/`
opens a file, writes bytes, or executes an insert — asserted by a test that
scans the package for persistence primitives.

`AudioChunk.__repr__` renders `bytes=400`, never the bytes themselves: a repr
ends up in logs and tracebacks, and this is the user's voice.

Blueprint §13.3 permits continuous capture only under a documented mode the user
explicitly enables. **No such mode exists**, and a session receiving no audio is
closed on an idle timeout rather than held open — a silent session is not a
listening one.

Two further guards: mono only (accepting stereo would mean silently discarding a
channel) and a 64 KB frame ceiling (an oversized frame is a misconfigured or
hostile client, so the session refuses rather than buffers).

---

## 7. Permission gating

`MICROPHONE` is checked through the TASK 05 Permission Center before the socket
is accepted. Absent, denied and paused all refuse — the fail-closed rule holds
here as everywhere.

---

## 8. What TASK 09 does not do

No ElevenLabs adapter, no TTS synthesis, no client audio capture, no Orb, no
memory, knowledge, tools or sync.

`TTSProvider` is declared so the abstraction is complete and testable;
`NullTTSProvider` raises rather than yielding empty audio, since empty audio
would render as a completed, wordless reply.

**Client-side interruption handling is not implemented.** TASK 09's acceptance
mentions it, but no Flutter audio capture exists — that belongs with the client
shell (TASK 20-A). The server contract is ready for it: interrupt is a control
frame, and the session honours it from any state.

---

## 9. Tests

| File | Covers |
|---|---|
| `test_voice_session.py` | 27 tests: state machine, interruption from every state, partial/final ordering, language detection and switching, reconnect with prior text, bounded retries, audio validation, repr safety |
| `test_voice_languages.py` | 17 tests: the canonical fifteen, per-capability flags, tag normalisation, the full output-resolution matrix, seed-row consistency |
| `test_voice_route.py` | 11 tests: pre-acceptance auth and permission refusal, streaming, interrupt control frame, no credentials in source, no audio persistence |

None need a provider credential or a network.


---

## 11. Provider adapters (TASK 10)

Two modules know a speech provider exists: `providers/elevenlabs_stt.py` and
`providers/elevenlabs_tts.py`. Everything above speaks `app.voice.contracts`.

Implemented against the **official documented protocols**, verified from the API
reference before writing. **Live compatibility is unverified** — no credential
has been used and no socket has been opened.

### Speech recognition — Scribe v2 Realtime

Endpoint `wss://api.elevenlabs.io/v1/speech-to-text/realtime`, credential in the
`xi-api-key` header.

| Direction | Message |
|---|---|
| ↑ | `{"message_type":"input_audio_chunk","audio_base_64":"…"}` |
| ↑ | same with `"commit": true` to close a segment |
| ↓ | `session_started` · `partial_transcript` · `final_transcript` · `committed_transcript` · `rate_limited` |

Two protocol details shape the code:

**`previous_text` is first-frame only.** The SDK documentation is explicit that
sending it on a later chunk is an error. Reconnect context therefore rides on
the first frame and never again.

**Language is a hint, not a setting.** `language_code` is omitted entirely by
default so the model detects, and follows a switch mid-conversation. That is
what makes a Hungarian speaker quoting an English phrase work.

Audio is pumped by a background task so reading transcripts never blocks on the
microphone. Without that split a silent speaker stalls transcript delivery and a
talkative one stalls the reader — either way the latency budget is gone.

A single-use `token` query parameter also exists for browsers talking to
ElevenLabs directly. Pulse deliberately does not use it: that path puts a
provider credential on the client.

### Speech synthesis — Flash v2.5

Endpoint `wss://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream-input`.

Sequence: a keep-alive space carrying `voice_settings`, then the text, then an
**empty** string to flush and close. A lone space keeps the socket alive; an
empty string closes it — an asymmetry easy to trip over, so both are named
constants.

**Interruption** (Voice Spec §3): `synthesize` is a plain async generator, so
the caller closing it cancels mid-stream and the socket is torn down in
`finally`. Nothing drains first — audio already sent is audio already played,
and the point of an interruption is that the rest never arrives.

**Language gating happens before a socket opens.** A language the registry says
cannot be spoken raises `LANGUAGE_UNSUPPORTED`, which the caller turns into a
text reply — never silence at the end of a working turn.

### Configuration

| Variable | Notes |
|---|---|
| `VOICE_STT_API_KEY` / `VOICE_TTS_API_KEY` | Server-only, `SecretStr`, header only |
| `VOICE_STT_MODEL` | `scribe_v2_realtime` |
| `VOICE_TTS_MODEL` | `eleven_flash_v2_5` |
| `VOICE_TTS_VOICE_ID` | **No default** — an invented id fails confusingly at the provider |
| `VOICE_CONNECT_TIMEOUT_SECONDS` / `VOICE_IDLE_TIMEOUT_SECONDS` | |

An unconfigured provider yields the null implementation, which **raises**. It
never returns an empty transcript or empty audio.

### Isolation, enforced by tests

`test_voice_isolation.py` scans source: no provider name in code outside the two
adapters and the factory, no endpoint, no `websockets` import, no adapter import
in the session layer, nothing about the provider in the Brain, no
credential-shaped literal, and no audio persistence anywhere.

The scan strips docstrings and comments — prose explaining *why* Flash v2.5 was
chosen is not a dependency on it, while an import or a type reference is.
