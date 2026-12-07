"""env/pick_ollama_models.py - use the Ollama models that are actually installed.

Purpose
    .env names a chat model (LLM_MODEL, e.g. qwen3:8b), optionally a small model for routing and graph extraction
    (LLM_MODEL_SMALL, e.g. qwen3:4b) and an embedding model (EMBEDDING_MODEL, e.g. nomic-embed-text). If one of
    them is not pulled on this machine, start-all.sh / start-all.ps1 should not
    stop: they ask this script, which looks at what Ollama has and picks the best installed replacement:

      chat model       configured one if installed; else the first installed match from PREFERRED_CHAT
                       (qwen3, qwen2.5, llama3.1, ...), general-purpose models before specialists (coder, math,
                       vision); else any installed chat model; else the built-in offline model (LLM_PROVIDER=fake)
      small model      configured one if installed; else the chat model chosen above (it does those calls too).
                       Never printed empty: on Windows an empty environment variable is deleted, and .env's
                       value (the missing model) would come back.
      embedding model  configured one if installed; else the first installed match from PREFERRED_EMBED
                       (nomic-embed-text, mxbai-embed-large, ...); else any installed embedding model; else the
                       offline hash embeddings (EMBEDDING_PROVIDER=hash, 384 dimensions)
                       A different embedding model has a different vector size, so the size is measured with
                       one /api/embed call and returned as EMBEDDING_DIM.

    The choice applies to this run only (start-all exports the values; .env is not changed). Once you pull the
    model named in .env, the next start uses it automatically. A new embedding model means the index is
    rebuilt once (start-all runs ingest_knowledge --if-needed right after this).
    Standard library only.

Outcome
    Prints lines for the start scripts to read:
        LLM_PROVIDER=... / LLM_MODEL=... / LLM_MODEL_SMALL=... / EMBEDDING_PROVIDER=... / EMBEDDING_MODEL=...
        EMBEDDING_DIM=...
        NOTE=<one line for the person running the script>      (zero or more)
        ERROR=unreachable                                       (Ollama is not answering)
    Exit code 0 in every case (the start script decides what to do).

Usage
    python env/pick_ollama_models.py <ollama url> <llm provider> <llm model> <embedding provider> <embedding model>
                                     <embedding dim> [<small llm model>]

Used by
    start-all.sh, start-all.ps1 (Ollama check, before the agent service starts).
"""
from __future__ import annotations  # postponed annotations

import json  # Ollama API bodies
import re  # embedding-model name patterns
import sys  # arguments
import urllib.request  # HTTP client

# used here by main
PREFERRED_CHAT = ["qwen3", "qwen2.5", "llama3.1", "llama3.2", "llama3", "mistral-nemo", "mistral", "gemma3", "gemma2",
                  "phi4", "phi3", "granite3", "deepseek-r1"]  # good instruction followers first (prefix match)
# used here by main
PREFERRED_EMBED = ["nomic-embed-text", "mxbai-embed-large", "snowflake-arctic-embed", "bge-m3", "all-minilm"]  # best first
# used here by is_embedding
EMBED_NAME = re.compile(r"embed|bge|minilm|e5-|gte-|arctic|paraphrase", re.I)  # names of embedding-only models
# used here by pick
SPECIALIST = re.compile(r"coder|code|math|vision|llava|guard|sql", re.I)  # tuned for other jobs: last resort for answers


def call(url: str, path: str, body: dict | None = None, timeout: float = 10) -> dict:  # used here by is_embedding, main
    """GET (no body) or POST JSON to the Ollama API; returns the parsed JSON."""
    data = json.dumps(body).encode() if body is not None else None  # POST body
    req = urllib.request.Request(url + path, data=data, headers={"Content-Type": "application/json"})  # request
    with urllib.request.urlopen(req, timeout=timeout) as r:  # raises on HTTP / network errors
        return json.loads(r.read() or b"{}")  # parsed body


def base(name: str) -> str:  # used here by installed, main, pick
    """'nomic-embed-text:latest' -> 'nomic-embed-text' (Ollama adds :latest when no tag is given)."""
    return name[:-7] if name.endswith(":latest") else name  # strip the default tag


def installed(name: str, names: list[str]) -> str | None:  # used here by main
    """The installed name matching a configured name (with or without ':latest'), or None."""
    for n in names:  # installed models
        if n == name or base(n) == base(name):  # same model
            return n  # as Ollama knows it
    return None  # not installed


def is_embedding(url: str, name: str) -> bool:  # used here by main
    """True for embedding-only models: Ollama's /api/show capabilities when available, else the name."""
    try:  # older Ollama may not have /api/show
        caps = call(url, "/api/show", {"model": name}).get("capabilities")  # e.g. ["completion", "tools"] or ["embedding"]
    except Exception:  # older Ollama without /api/show capabilities, or a broken model
        caps = None  # fall back to the name
    if caps:  # Ollama 0.6+ reports capabilities
        return "embedding" in caps and "completion" not in caps  # embedding-only
    return bool(EMBED_NAME.search(name))  # name heuristics


def pick(candidates: list[str], preferred: list[str]) -> str | None:  # used here by main
    """Best installed model: general-purpose ones first (preference list, then any), specialists (coder...) last."""
    general = [c for c in candidates if not SPECIALIST.search(c)]  # instruction-following models
    for group in (general, candidates):  # general models first; a coder model only if nothing else is installed
        for p in preferred:  # in order of preference
            for c in group:  # installed models of the right kind
                if base(c) == p or base(c).startswith(p + ":") or c.startswith(p):  # e.g. qwen3:4b matches "qwen3"
                    return c  # best match
        if group:  # nothing on the list, but something usable
            return group[0]  # first one
    return None  # nothing installed


# used here by  and at module level
def main(argv: list[str]) -> int:  # entry point; always exit code 0
    url, llm_provider, llm_model, emb_provider, emb_model, emb_dim = argv[:6]  # from .env (via the start script)
    small = argv[6] if len(argv) > 6 else ""  # LLM_MODEL_SMALL (optional)
    url = url.rstrip("/")  # no trailing slash
    out: list[str] = []  # lines to print
    try:  # list installed models
        names = [m["name"] for m in call(url, "/api/tags", timeout=5).get("models", [])]  # installed models
    except Exception:  # not running, wrong URL, firewall
        print("ERROR=unreachable")  # the start script explains how to start Ollama
        return 0  # the start script decides
    embed_models = [n for n in names if is_embedding(url, n)]  # embedding-only models
    chat_models = [n for n in names if n not in embed_models]  # everything else can chat

    if llm_provider == "ollama":  # only when .env asks for an Ollama chat model
        have = installed(llm_model, chat_models)  # configured model installed?
        chosen = have  # the chat model this run uses (None = offline model)
        if have:  # configured model installed
            out.append(f"LLM_MODEL={have}")  # keep it
        else:  # the configured chat model is not installed
            alt = pick(chat_models, PREFERRED_CHAT)  # best installed replacement
            chosen = alt  # may be None
            if alt:  # a replacement exists
                out += [f"LLM_MODEL={alt}", f"NOTE={llm_model} is not installed - using {alt} for this run "  # use it, and say so
                                            f"(ollama pull {llm_model} to use the configured model)"]  # the note start-all prints
            else:  # no installed chat model at all
                # keep the stack running offline
                out += ["LLM_PROVIDER=fake", f"NOTE=no Ollama chat model installed - using the built-in offline model "
                                             # the note start-all prints
                                             f"for this run (ollama pull {llm_model} for real answers)"]
        if small and chosen:  # a separate small model is configured (and Ollama serves the chat model)
            have_small = installed(small, chat_models)  # pulled?
            if have_small:  # yes
                out.append(f"LLM_MODEL_SMALL={have_small}")  # keep it
            else:  # the chat model does routing / extraction too
                # the small model is missing: the chat model routes too ...
                out += [f"LLM_MODEL_SMALL={chosen}", f"NOTE={small} is not installed - {chosen} also does routing and "
                                                     # ... the note start-all prints
                                                     f"graph extraction for this run (ollama pull {small} for faster routing)"]

    if emb_provider == "ollama":  # only when .env asks for Ollama embeddings
        have = installed(emb_model, embed_models) or installed(emb_model, names)  # configured model installed?
        if have:  # configured model installed
            out.append(f"EMBEDDING_MODEL={base(have)}")  # keep it (dimension as in .env)
        else:  # the configured embedding model is installed
            alt = pick(embed_models, PREFERRED_EMBED)  # best installed replacement
            dim = None  # vector size of the replacement
            if alt:  # a replacement exists
                try:  # the model may fail to load
                    # measure its vector size
                    dim = len(call(url, "/api/embed", {"model": alt, "input": "dimension probe"}, timeout=120)["embeddings"][0])
                except Exception:  # model fails to load
                    alt = None  # treat as not usable
            if alt and dim:  # usable replacement
                out += [f"EMBEDDING_MODEL={base(alt)}", f"EMBEDDING_DIM={dim}",  # use it, with its size
                        # the note start-all prints ...
                        f"NOTE={emb_model} is not installed - using {base(alt)} ({dim} dimensions) for this run; "
                        f"the index is rebuilt for it"]  # ... vectors of another model mean a new index
            else:  # no Ollama embedding model installed
                out += ["EMBEDDING_PROVIDER=hash", "EMBEDDING_DIM=384",  # offline embeddings
                        # the note start-all prints ...
                        f"NOTE=no Ollama embedding model installed - using the offline hash embeddings for this run "
                        f"(ollama pull {emb_model} for semantic search)"]  # ... how to get semantic search back
    print("\n".join(out))  # one assignment or note per line
    return 0  # success


if __name__ == "__main__":  # python env/pick_ollama_models.py ...
    sys.exit(main(sys.argv[1:]))  # run
