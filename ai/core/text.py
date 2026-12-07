"""core/text.py - small, dependency-free text helpers.

Purpose
    Turn free text into normalised word tokens and sentences. These helpers are the
    vocabulary layer under the offline "hash" embeddings: two texts that share tokens
    produced here end up with similar vectors.

Outcome
    tokenize("Policies were submitted")  -> ["policy", "submitt"]   (lower-cased, stop-words dropped, crude stem)
    sentences(text)                      -> list of sentences, bullet lines kept separate
    approx_tokens(text)                  -> rough LLM token count (~1.3 per English word)
    overlap_score(claim, evidence)       -> share of the claim's content words found in the evidence (0..1)

Used by
    core/embeddings.py   HashEmbeddings builds its features from tokenize()
    core/retrieval.py    BM25 index terms, lexical reranker, multi-query offline rewrite
    core/chunking.py     sentence splitting (sentence_window, semantic strategies)
    k1/agents.py         sentence-level sanitisation, citation validation, the offline synthesizer
    core/graphrag.py     offline entity extraction and community ranking

Uses
    Python standard library only (re), so the offline mode installs in seconds.

Tested by
    Indirectly through every retrieval and validation test (tests/test_k1.py, tests/test_platform.py).
"""
from __future__ import annotations  # postpone annotation evaluation (lets us write list[str] on Python 3.10)

import re  # regular expressions for word and sentence splitting

# A "word": starts with a letter or digit, may continue with letters, digits, _ - . @
# (keeps tokens such as "user002@contoso.example", "T1550.004" and "185.220.101.47" whole)
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-\.@]*")  # used here by tokenize
# Sentence boundary: after . ! or ?, followed by whitespace and an upper-case letter, digit, quote or bracket
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")  # used here by sentences

# Words that carry no meaning for retrieval; dropped so they do not dominate the hash features
STOPWORDS = frozenset(  # used by core/retrieval.py (_mq_offline); used here by tokenize
    """a an and are as at be but by can could did do does for from had has have how
    i if in into is it its may me might my no not of on or our please should so
    such than that the their them then there these they this to us was we were
    what when where which who whom why will with would you your about tell give
    show list explain describe""".split()  # split the triple-quoted block into individual words
)


def stem(word: str) -> str:  # used here by tokenize
    """A tiny suffix stripper (not Porter): enough to make 'policies' match 'policy'.

    Outcome: the word with one common English suffix removed, or the word unchanged.
    """
    w = word  # work on a copy of the input word
    # (suffix, replacement) pairs, tried in this order; the first that fits wins
    for suf, rep in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ed", ""), ("ly", ""), ("es", ""), ("s", "")):
        if len(w) > len(suf) + 2 and w.endswith(suf):  # only strip when at least 3 characters remain
            return w[: -len(suf)] + rep  # drop the suffix and add the replacement
    return w  # no suffix matched: return the word as it was


# used by core/embeddings.py (HashEmbeddings._features); core/retrieval.py (BM25Index.__init__, BM25Index.search); used here by
#   overlap_score
def tokenize(text: str, *, drop_stopwords: bool = True) -> list[str]:
    """Lower-case, split into words, optionally drop stop-words, then stem each word."""
    toks = [t.lower().strip(".-") for t in _WORD.findall(text)]  # find words, lower-case, trim trailing dots/dashes
    toks = [t for t in toks if t]  # remove tokens that became empty after trimming
    if drop_stopwords:  # callers can keep stop-words if they need exact phrasing
        toks = [t for t in toks if t not in STOPWORDS]  # remove meaningless words
    return [stem(t) for t in toks]  # normalise word endings so variants match


# used by core/chunking.py (semantic, sentence_window); core/graphrag.py (_extract_offline); k1/agents.py (_synth_offline,
#   injection_scan, validate)
def sentences(text: str) -> list[str]:
    """Split prose into sentences; bullet and numbered lines become their own sentences."""
    out: list[str] = []  # collected sentences
    # first split into blocks: blank lines, or a newline that starts a bullet / numbered item
    for block in re.split(r"\n\s*\n|\n(?=\s*[-*\d]+[.)]?\s)", text):
        block = " ".join(block.split())  # collapse internal whitespace and newlines to single spaces
        if not block:  # skip empty blocks
            continue  # skip empty blocks
        out.extend(s.strip() for s in _SENT_SPLIT.split(block) if s.strip())  # split the block into sentences
    return out  # every non-empty sentence, in order


def approx_tokens(text: str) -> int:  # -> a rough token count (words x 1.3); a helper K1 does not call (kept for experiments)
    """~1.3 tokens per English word is a good planning number for BPE tokenizers (context budgeting)."""
    return int(len(text.split()) * 1.3) + 1  # +1 so an empty string still counts as one token


# used by core/graphrag.py (KnowledgeGraph.global_search, _map_offline); core/retrieval.py (lexical_rerank); k1/agents.py
#   (_entail_offline, _support, _synth_offline)
def overlap_score(claim: str, evidence: str) -> float:
    """Fraction of the claim's content words that also appear in the evidence (0.0 to 1.0).

    A cheap lexical support check: 1.0 means every content word of the claim is in the evidence.
    """
    c = set(tokenize(claim))  # unique content words of the claim
    if not c:  # a claim with no content words cannot be supported or contradicted
        return 0.0  # nothing to support
    e = set(tokenize(evidence))  # unique content words of the evidence
    return len(c & e) / len(c)  # shared words divided by claim words
