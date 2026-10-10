"""Splitting extracted text into pieces a memory can hold.

A memory's summary is capped at 4000 characters, so a kept document becomes a
series of chunks well inside that. Splitting prefers the document's own
boundaries -- paragraphs, then sentences, then words -- and never loses text:
joined back, the chunks hold every word of the input.
"""

from __future__ import annotations

import re
from typing import Final

#: Comfortably under the 4000-character summary bound.
CHUNK_CHARS: Final = 3000

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def chunk_text(text: str, *, max_chars: int = CHUNK_CHARS) -> list[str]:
    """Split ``text`` into chunks of at most ``max_chars`` characters."""
    if max_chars < 1:
        raise ValueError("max_chars must be positive.")

    chunks: list[str] = []
    current = ""
    for piece in _pieces(text, max_chars):
        joined = f"{current}\n\n{piece}" if current else piece
        if len(joined) <= max_chars:
            current = joined
            continue
        if current:
            chunks.append(current)
        current = piece
    if current:
        chunks.append(current)
    return chunks


def _pieces(text: str, max_chars: int) -> list[str]:
    """Paragraphs, with any too long for one chunk split further."""
    pieces: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= max_chars:
            pieces.append(paragraph)
        else:
            pieces.extend(_split_long(paragraph, max_chars))
    return pieces


def _split_long(paragraph: str, max_chars: int) -> list[str]:
    """Sentences packed together; a sentence too long is cut at words."""
    pieces: list[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(paragraph):
        for part in _cut(sentence, max_chars):
            joined = f"{current} {part}" if current else part
            if len(joined) <= max_chars:
                current = joined
                continue
            pieces.append(current)
            current = part
    if current:
        pieces.append(current)
    return pieces


def _cut(sentence: str, max_chars: int) -> list[str]:
    """Words packed up to the bound; a single word longer than it is cut."""
    if len(sentence) <= max_chars:
        return [sentence]
    parts: list[str] = []
    current = ""
    for word in sentence.split():
        while len(word) > max_chars:
            if current:
                parts.append(current)
                current = ""
            parts.append(word[:max_chars])
            word = word[max_chars:]
        joined = f"{current} {word}" if current else word
        if len(joined) <= max_chars:
            current = joined
        else:
            parts.append(current)
            current = word
    if current:
        parts.append(current)
    return parts


__all__ = ["CHUNK_CHARS", "chunk_text"]
