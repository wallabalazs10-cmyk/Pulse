"""Voice: realtime speech recognition, session lifecycle and language handling.

    contracts.py  provider-neutral types: audio, transcripts, states, events
    languages.py  the 15 canonical languages, with per-capability flags
    stt.py        the recognition interface, a scriptable mock, a null provider
    tts.py        the synthesis interface (no synthesiser until TASK 10)
    session.py    the lifecycle: states, interruption, reconnect, language
    errors.py     failures, each carrying a structured reason

**Nothing here persists audio.** Frames are forwarded to the transcriber and
dropped. Blueprint §13.3 permits continuous capture only under a documented
mode the user explicitly enables, and no such mode exists.

Owner: TASK 09. Provider integration is TASK 10.
"""
