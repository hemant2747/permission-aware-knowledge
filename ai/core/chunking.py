"""core/chunking.py - chunking strategies; CHUNK_STRATEGY in .env picks the default.

Purpose
    Chunking is the most under-rated knob in RAG: the retriever can only return what the chunker produced,
    and a fact split across two chunks is a fact the model never sees together. Strategies, cheapest first:

        fixed            N words with overlap. Baseline; ignores structure.
        recursive        split on paragraph > line > sentence > word until each piece fits.
        markdown         (default) split on headings, keep the heading path ("Parental Leave Policy > Primary
                         caregiver") and prepend it to the chunk text - cheap "contextual retrieval": the
                         question "how long is parental leave?" finds a section whose body never says "parental".
        sentence_window  index single sentences (precise matching) and keep +-2 sentences as "window" metadata.
        semantic         embed sentences; cut where neighbouring sentences stop being similar (topic shift).
        parent_child     retrieve small child chunks, keep their larger parent as "parent_text" metadata.

    Every chunk inherits the document's metadata - tenant, allowed_groups, sensitivity, doc_id - so a chunk can
    never be more visible than the document it came from. That inheritance is done in ONE place
    (chunk_document), so no strategy can forget the ACL fields.

Outcome
    chunk_document(text, meta, strategy="markdown") -> [Chunk(text="[Title > Section]\\n...", metadata={...,
        "chunk_index": 0, "chunk_strategy": "markdown", "heading_path": ["Section"]}), ...]

Used by
    core/ingest.py (ingest), scripts/chunking_experiment.py (compares strategies), tests/test_platform.py.

Uses
    core/text.py (sentences), numpy (semantic strategy).
"""
from __future__ import annotations  # postponed annotations

import re  # heading detection
from dataclasses import dataclass, field  # the Chunk container
from typing import Any, Callable  # type hints

import numpy as np  # vector maths for the semantic strategy

from .text import sentences  # sentence splitter

# used here by markdown_sections
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.M)  # a markdown heading: 1-6 '#', a space, the title


# used here by chunk_document, markdown, parent_child, sentence_window
@dataclass
class Chunk:  # one piece of a document: its text + metadata (ACL fields are copied in by chunk_document)
    """One piece of a document, ready to embed."""

    text: str  # what is embedded and shown to the model (markdown chunks start with "[breadcrumb]\n")
    metadata: dict[str, Any] = field(default_factory=dict)  # inherited document metadata + chunk details


def _words(text: str) -> list[str]:  # used here by fixed, recursive
    """Whitespace word split (chunk sizes are measured in words)."""
    return text.split()  # simple and fast


# --------------------------------------------------------------------------- #
# Strategies                                                                    #
# --------------------------------------------------------------------------- #
def fixed(text: str, size: int = 180, overlap: int = 30) -> list[str]:  # used here by chunk_document
    """Windows of `size` words that overlap by `overlap` words."""
    w = _words(text)  # all words
    if not w:  # empty document
        return []  # no chunks
    step = max(1, size - overlap)  # how far each window moves
    return [" ".join(w[i:i + size]) for i in range(0, max(1, len(w) - overlap), step)]  # the windows


def recursive(text: str, size: int = 180, overlap: int = 30,  # used here by chunk_document, markdown, parent_child
              # separators tried in order: paragraphs, lines, sentences, words
              seps: tuple[str, ...] = ("\n\n", "\n", ". ", " ")) -> list[str]:
    """Greedily pack the largest units that fit; go one separator level finer only for units that do not fit."""
    if len(_words(text)) <= size:  # the whole text fits
        return [text.strip()] if text.strip() else []  # one chunk (or none for blank text)
    sep = next((s for s in seps if s in text), " ")  # coarsest separator present in the text
    parts = [p for p in text.split(sep) if p.strip()]  # units at this level
    chunks: list[str] = []  # finished chunks
    buf: list[str] = []  # units collected for the current chunk
    for part in parts:  # each unit
        if len(_words(part)) > size:  # a single unit too big -> split it one level finer
            if buf:  # flush what we have
                chunks.append(sep.join(buf).strip())  # finished chunk
                buf = []  # start over
            chunks.extend(recursive(part, size, overlap, seps[seps.index(sep) + 1:] or (" ",)))  # finer split
            continue  # next unit
        if len(_words(sep.join(buf + [part]))) > size and buf:  # adding this unit would overflow
            chunks.append(sep.join(buf).strip())  # close the current chunk
            tail = _words(sep.join(buf))[-overlap:] if overlap else []  # carry an overlap tail forward
            buf = [" ".join(tail)] if tail else []  # the next chunk starts with the tail
        buf.append(part)  # add the unit
    if buf:  # leftover
        chunks.append(sep.join(buf).strip())  # last chunk
    return [c for c in chunks if c]  # drop empties


def markdown_sections(text: str) -> list[tuple[list[str], str]]:  # used here by markdown
    """[(heading_path, section_body)] in document order; tracks levels so '###' under '#' nests correctly."""
    out: list[tuple[list[str], str]] = []  # result
    path: list[str] = []  # current heading path
    last_end, last_path = 0, []  # where the previous section body starts, and its path
    for m in HEADING.finditer(text):  # each heading
        body = text[last_end:m.start()].strip()  # text between the previous heading and this one
        if body:  # non-empty section
            out.append((list(last_path), body))  # keep it with its path
        level, title = len(m.group(1)), m.group(2).strip()  # heading level (1-6) and title
        path = path[:level - 1] + [title]  # replace everything at this level and below
        last_end, last_path = m.end(), list(path)  # the next body starts after this heading
    tail = text[last_end:].strip()  # text after the last heading
    if tail:  # non-empty
        out.append((list(last_path), tail))  # keep it
    return out  # sections in order


def markdown(text: str, size: int = 180, overlap: int = 30, title: str = "") -> list[Chunk]:  # used here by chunk_document
    """Heading-aware chunks with a breadcrumb line: "[Annual Leave Policy > Carry over]\\nUp to 5 unused days ..." """
    chunks: list[Chunk] = []  # result
    for path, body in markdown_sections(text):  # each section
        parts = [p for p in [title, *path] if p]  # document title, then the heading path
        crumb = " > ".join(p for i, p in enumerate(parts) if i == 0 or p != parts[i - 1])  # no "X > X"
        for piece in recursive(body, size, overlap):  # long sections are split further
            # the breadcrumb makes "how many days?" findable inside a section titled "Parental leave"
            chunks.append(Chunk(f"[{crumb}]\n{piece}" if crumb else piece, {"heading_path": path}))
    return chunks  # in document order


def sentence_window(text: str, window: int = 2) -> list[Chunk]:  # used here by chunk_document
    """One chunk per sentence; the surrounding +-window sentences are kept in metadata["window"]."""
    sents = sentences(text)  # all sentences
    # one chunk per sentence; its neighbours are kept as "window" for the LLM to read
    return [Chunk(s, {"window": " ".join(sents[max(0, i - window):i + window + 1]), "sentence_index": i})
            for i, s in enumerate(sents)]  # precise matching, enough context to answer


def semantic(text: str, embed_fn: Callable[[list[str]], list[list[float]]], percentile: float = 85,  # used here by chunk_document
             # min/max words per chunk: a topic shift ends a chunk only between these sizes
             min_words: int = 40, max_words: int = 260) -> list[str]:
    """Cut at topic shifts: where the distance between neighbouring sentences is in the top (100-percentile)%."""
    sents = sentences(text)  # all sentences
    if len(sents) < 3:  # too short to have a topic shift
        return [" ".join(sents)] if sents else []  # one chunk (or none)
    v = np.asarray(embed_fn(sents), dtype=np.float32)  # one vector per sentence
    v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9  # normalise
    dist = 1 - np.sum(v[:-1] * v[1:], axis=1)  # cosine distance between neighbours
    threshold = np.percentile(dist, percentile)  # what counts as a big jump for THIS document
    chunks, buf = [], [sents[0]]  # result, current chunk
    for i, d in enumerate(dist, start=1):  # sentence i follows sentence i-1 at distance d
        n = len(" ".join(buf).split())  # words in the current chunk
        if (d >= threshold and n >= min_words) or n >= max_words:  # topic shift (with a minimum size) or too long
            chunks.append(" ".join(buf))  # close the chunk
            buf = []  # start a new one
        buf.append(sents[i])  # add the sentence
    if buf:  # leftover
        chunks.append(" ".join(buf))  # last chunk
    return chunks  # min/max sizes keep choppy text from producing one-sentence chunks


def parent_child(text: str, parent_size: int = 400, child_size: int = 100) -> list[Chunk]:  # used here by chunk_document
    """Small children for matching; each child carries its larger parent for the model."""
    out = []  # result
    for p_i, parent in enumerate(recursive(text, parent_size, 0)):  # big pieces
        for c in recursive(parent, child_size, 15):  # small pieces inside each big piece
            out.append(Chunk(c, {"parent_index": p_i, "parent_text": parent}))  # child + parent
    return out  # children in order


# --------------------------------------------------------------------------- #
# Entry point                                                                   #
# --------------------------------------------------------------------------- #
# used by core/ingest.py (ingest); tested in test_platform.py
def chunk_document(text: str, meta: dict[str, Any], strategy: str = "markdown", size: int = 180,
                   # -> chunks of one document; every chunk inherits the document's metadata (tenant, groups, sensitivity ...)
                   overlap: int = 30, embed_fn: Callable | None = None) -> list[Chunk]:
    """Dispatch on the strategy and attach the document's metadata (ACL fields included) to every chunk."""
    title = meta.get("title", "")  # used in markdown breadcrumbs
    if strategy == "fixed":  # word windows
        # fixed: windows of `size` words, `overlap` words shared with the next
        chunks = [Chunk(c) for c in fixed(text, size, overlap)]
    elif strategy == "recursive":  # structure-aware packing
        # recursive: split at the biggest separator that keeps chunks under `size`
        chunks = [Chunk(c) for c in recursive(text, size, overlap)]
    elif strategy == "markdown":  # headings + breadcrumbs (default)
        # markdown (the default): per heading section, the heading path kept in each chunk
        chunks = markdown(text, size, overlap, title)
    elif strategy == "sentence_window":  # one sentence per chunk
        chunks = sentence_window(text)  # sentence_window: one sentence per chunk
    elif strategy == "semantic":  # topic shifts
        if embed_fn is None:  # needs embeddings
            raise ValueError("semantic chunking needs embed_fn")  # programming error
        # semantic: split where the embedding of consecutive sentences changes topic (needs embed_fn)
        chunks = [Chunk(c) for c in semantic(text, embed_fn)]
    elif strategy == "parent_child":  # small children, big parents
        # parent_child: small chunks to search, the larger parent returned to the LLM
        chunks = parent_child(text, size * 2, max(40, size // 2))
    else:  # pragma: no cover - CHUNK_STRATEGY is validated by config.py
        # CHUNK_STRATEGY is validated in config.py, so this only happens when called directly
        raise ValueError(f"unknown chunk strategy {strategy}")
    for i, c in enumerate(chunks):  # every chunk
        # ACLs, tenant and doc identity are INHERITED: a chunk must never be more visible than its document
        c.metadata = {**meta, **c.metadata, "chunk_index": i, "chunk_strategy": strategy}
    return chunks  # ready to embed
