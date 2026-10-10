"""Chunking (M14.0): nothing lost, nothing too long."""

from __future__ import annotations

from app.documents import CHUNK_CHARS, chunk_text


def words(text: str) -> list[str]:
    return text.split()


def test_short_text_is_one_chunk() -> None:
    assert chunk_text("A short note.") == ["A short note."]


def test_nothing_makes_no_chunks() -> None:
    assert chunk_text("") == []
    assert chunk_text(" \n\n  ") == []


def test_paragraphs_are_packed_up_to_the_bound() -> None:
    paragraphs = [f"paragraph {n} " + "word " * 40 for n in range(10)]

    chunks = chunk_text("\n\n".join(paragraphs), max_chars=500)

    assert all(len(chunk) <= 500 for chunk in chunks)
    assert len(chunks) > 1
    assert words("\n\n".join(chunks)) == words("\n\n".join(paragraphs))


def test_a_paragraph_is_never_split_when_it_fits() -> None:
    paragraphs = ["alpha " * 20, "beta " * 20, "gamma " * 20]

    chunks = chunk_text("\n\n".join(p.strip() for p in paragraphs), max_chars=130)

    assert all(len(chunk) <= 130 for chunk in chunks)
    for paragraph in paragraphs:
        assert any(paragraph.strip() in chunk for chunk in chunks)


def test_a_long_paragraph_is_split_at_sentences() -> None:
    sentences = [f"Sentence number {n} says something useful." for n in range(60)]
    text = " ".join(sentences)

    chunks = chunk_text(text, max_chars=300)

    assert all(len(chunk) <= 300 for chunk in chunks)
    assert words(" ".join(chunks)) == words(text)
    assert all(chunk.rstrip().endswith(".") for chunk in chunks)


def test_a_sentence_longer_than_a_chunk_is_split_at_words() -> None:
    text = " ".join(f"w{n}" for n in range(500))

    chunks = chunk_text(text, max_chars=100)

    assert all(len(chunk) <= 100 for chunk in chunks)
    assert words(" ".join(chunks)) == words(text)


def test_a_word_longer_than_a_chunk_is_cut() -> None:
    text = "x" * 250

    chunks = chunk_text(text, max_chars=100)

    assert all(len(chunk) <= 100 for chunk in chunks)
    assert "".join(chunks) == text


def test_the_default_bound_fits_a_memory_summary() -> None:
    text = "\n\n".join(f"Paragraph {n}. " + "lorem ipsum " * 80 for n in range(40))

    chunks = chunk_text(text)

    assert CHUNK_CHARS < 4000
    assert all(len(chunk) <= CHUNK_CHARS for chunk in chunks)
    assert words(" ".join(chunks)) == words(text)


def test_a_bound_below_one_is_a_programming_error() -> None:
    try:
        chunk_text("text", max_chars=0)
    except ValueError:
        return
    raise AssertionError("a zero bound was accepted")
