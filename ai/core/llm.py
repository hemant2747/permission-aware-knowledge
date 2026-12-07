"""core/llm.py - chat-model factory: switch the LLM with LLM_PROVIDER / LLM_MODEL / LLM_API_KEY in .env.

Purpose
    Give every caller a LangChain BaseChatModel, whichever provider is configured:

        fake               deterministic offline model (no download, no key) - used by tests and CI
        ollama             local model through Ollama (OLLAMA_BASE_URL, LLM_MODEL=qwen3:8b, llama3.1:8b, ...)
        openai             OpenAI API (LLM_API_KEY, LLM_MODEL=gpt-4.1-mini, ...)
        azure_openai       Azure OpenAI (AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_DEPLOYMENT, key or Entra ID)
        anthropic          Anthropic API (LLM_API_KEY, LLM_MODEL=claude-...)
        openai_compatible  any OpenAI-style server: vLLM, LM Studio, llama.cpp server (LLM_BASE_URL)

    Because every provider returns the same LangChain interface, prompts, LCEL chains
    (prompt | model | parser) and .invoke() work unchanged for all of them.

    Three ROLES may map to different models (model routing):
        small    routing, query rewriting, graph extraction   LLM_MODEL_SMALL (empty = LLM_MODEL)
        default  answer synthesis                             LLM_MODEL
        judge    "does this evidence support this claim?"     LLM_MODEL_JUDGE (empty = LLM_MODEL)

Outcome
    get_chat_model(role) -> a ready chat model (cached per configuration and role)
    ask(task, system, user, role=...) -> the model's text answer, with <think> blocks removed
    ask_json(task, system, user, Schema, role=...) -> a validated pydantic object (native structured output,
        then "JSON in plain text" with one repair round - small local models need the fallback)
    @heuristic("task") registers the offline behaviour for one prompt

How the offline model works
    Every prompt starts with a header line "## task: <name>". Real models read it as harmless context;
    HeuristicChatModel looks up the function registered for <name> and returns its output. That is what
    lets the whole system - graphs, approvals, audit, retrieval - run and be tested with no model at all.

Used by
    k1/agents.py (router, synthesizer, judge + their heuristics), core/retrieval.py (multi-query, HyDE),
    core/graphrag.py (entity extraction), scripts/doctor.py, core/__init__.py (reset_models),
    tests/test_platform.py (factory tests).

Uses
    core/config.py; langchain-core; optional provider packages: langchain-ollama, langchain-openai,
    langchain-anthropic, azure-identity (installed with pip install -e ".[all]").
"""
from __future__ import annotations  # postponed annotations

import json  # serialise non-string heuristic outputs (dicts) into the model's text answer
import logging  # module logger
import re  # regexes for the task header and <think> blocks
from typing import Any, Callable, Iterable, Type, TypeVar  # type hints

from langchain_core.language_models.chat_models import BaseChatModel  # the common interface of all chat models
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage  # chat message types
from langchain_core.outputs import ChatGeneration, ChatResult  # what a custom chat model must return
from langchain_core.runnables import RunnableLambda  # wraps a plain function as a LangChain runnable
from pydantic import BaseModel, ValidationError  # schemas for structured answers

from .config import get_settings  # provider, model, keys, URLs

# used here by ask_json
log = logging.getLogger(__name__)  # logger named "core.llm"
# used here by ask_json
T = TypeVar("T", bound=BaseModel)  # "the pydantic class passed to ask_json"
# used here by task_of
TASK_RE = re.compile(r"^##\s*task:\s*([\w\-\.]+)", re.M)  # finds "## task: k1_route" at the start of a line

# --------------------------------------------------------------------------- #
# Offline model                                                                #
# --------------------------------------------------------------------------- #
# used here by deco, heuristic and at module level
Heuristic = Callable[[list[BaseMessage]], Any]  # an offline behaviour: messages in, text (or dict) out
# used here by HeuristicChatModel._generate, HeuristicChatModel.run, deco
HEURISTICS: dict[str, Heuristic] = {}  # registry: task name -> offline behaviour


# used by core/graphrag.py (_extract_offline, _extraction_key, _map_offline); core/retrieval.py (_hyde_offline, _mq_offline);
#   k1/agents.py (_entail_offline, _route_offline, _synth_offline)
def heuristic(task: str) -> Callable[[Heuristic], Heuristic]:
    """Decorator: register the offline behaviour for a prompt task, next to the prompt it imitates.

    Example (k1/agents.py):  @heuristic("k1_route")  def _route_offline(messages): ...
    """

    def deco(fn: Heuristic) -> Heuristic:  # the actual decorator receives the function
        HEURISTICS[task] = fn  # store it under the task name
        return fn  # return the function unchanged so it can still be called directly

    return deco  # hand the decorator back to the "@heuristic(...)" syntax


def task_of(messages: Iterable[BaseMessage]) -> str:  # used here by HeuristicChatModel._generate, HeuristicChatModel.run
    """Return the task name from the first message containing a '## task:' header, or 'default'."""
    for m in messages:  # system message usually comes first
        found = TASK_RE.search(str(m.content))  # look for the header anywhere in the message
        if found:  # header found
            return found.group(1)  # the captured task name
    return "default"  # no header: unknown task


class HeuristicChatModel(BaseChatModel):  # used here by get_chat_model
    """Deterministic stand-in for an LLM: not smart, predictable.

    It lets you test orchestration (graphs, gates, audit, retrieval) separately from model quality,
    in CI and on a plane. Model quality is measured with a real model (LLM_PROVIDER=ollama/openai/...).
    """

    @property  # LangChain reads it like an attribute
    def _llm_type(self) -> str:  # required by LangChain: a name for logging and tracing
        return "heuristic-offline"  # shown in traces

    # called by LangChain for invoke(): -> the heuristic's answer as one AI message
    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        """LangChain calls this for .invoke(); we dispatch on the task header."""
        fn = HEURISTICS.get(task_of(messages))  # find the registered offline behaviour
        if fn is None:  # nothing registered for this task
            last = str(messages[-1].content) if messages else ""  # echo part of the last message
            out: Any = f"[offline model] {last[:200]}"  # echo part of the input
        else:  # no heuristic registered for this task: an empty JSON object (callers treat it as "no answer")
            out = fn(messages)  # run the offline behaviour
        text = out if isinstance(out, str) else json.dumps(out)  # chat models answer with text
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])  # LangChain's result shape

    # used here by ask_json
    def with_structured_output(self, schema, **kwargs):  # type: ignore[override]
        """ask_json step 1 offline: run the heuristic on the original messages and validate its dict."""

        def run(inp: Any) -> Any:  # inp: the message list passed to .invoke()
            msgs = inp if isinstance(inp, list) else [HumanMessage(str(inp))]  # normalise
            fn = HEURISTICS.get(task_of(msgs))  # registered behaviour
            if fn is None:  # nothing registered: behave like a model that cannot do structured output
                raise ValueError(f"no offline heuristic for task {task_of(msgs)!r}")  # ask_json falls back / raises
            out = fn(msgs)  # dict (or JSON text)
            out = json.loads(out) if isinstance(out, str) else out  # parse text answers
            return schema.model_validate(out) if isinstance(schema, type) else out  # typed object

        return RunnableLambda(run)  # behaves like the LangChain structured-output runnable


# --------------------------------------------------------------------------- #
# Factory                                                                      #
# --------------------------------------------------------------------------- #
# used here by get_chat_model, reset_models
_MODELS: dict[tuple, BaseChatModel] = {}  # cache: one model object per configuration


# forget cached chat models (provider or model may have changed); called by core/__init__.py reset_all()
def reset_models() -> None:
    """Forget cached models (called by core.reset_all() after settings change)."""
    _MODELS.clear()  # empty the cache


def model_for(role: str = "default") -> str:  # used by core/graphrag.py (_extraction_key); used here by get_chat_model
    """Model name for a role: 'small' | 'default' | 'judge' (empty role models fall back to LLM_MODEL)."""
    s = get_settings()  # current configuration
    return {"small": s.llm_model_small, "judge": s.llm_model_judge}.get(role) or s.llm_model  # routed model


# used here by ask, ask_json; tested in test_platform.py
def get_chat_model(role: str = "default", **overrides: Any) -> BaseChatModel:
    """Build (or reuse) the chat model selected by LLM_PROVIDER for a role. Extra keyword args go to the provider."""
    s = get_settings()  # current configuration
    model = model_for(role)  # e.g. a small model for routing
    # cache key: everything that changes which model object we would build
    key = (s.llm_provider, model, s.llm_base_url, s.ollama_base_url, tuple(sorted(overrides.items())))
    if key in _MODELS:  # already built: reuse (keeps HTTP connection pools warm)
        return _MODELS[key]  # cached model
    temperature = overrides.pop("temperature", s.llm_temperature)  # allow a per-call temperature override
    p = s.llm_provider  # short alias

    if p == "fake":  # offline
        llm: BaseChatModel = HeuristicChatModel()  # offline deterministic model
    elif p == "ollama":  # local Ollama
        from langchain_ollama import ChatOllama  # imported lazily: only needed for this provider ([ollama] extra)

        # Ollama on this machine (OLLAMA_BASE_URL); temperature 0 = repeatable answers
        llm = ChatOllama(model=model, base_url=s.ollama_base_url, temperature=temperature,
                         num_predict=s.llm_max_tokens,  # max tokens to generate
                         num_ctx=overrides.pop("num_ctx", 8192),  # context window; Ollama's default is small
                         keep_alive="30m",  # keep the model loaded in memory between calls
                         **overrides)  # per-role overrides (e.g. JSON mode for the router)
    elif p in ("openai", "openai_compatible"):  # OpenAI or an OpenAI-style server
        from langchain_openai import ChatOpenAI  # [openai] extra

        llm = ChatOpenAI(model=model,  # OpenAI or any OpenAI-compatible server (LM Studio, vLLM ...)
                         api_key=s.llm_api_key or "not-needed",  # local servers accept any key
                         base_url=s.llm_base_url or None,  # None = api.openai.com; a URL = local server
                         # same limits for every provider
                         temperature=temperature, max_tokens=s.llm_max_tokens, timeout=s.llm_timeout_s,
                         max_retries=2,  # retry transient errors (429, 5xx) twice
                         **overrides)  # per-role overrides
    elif p == "azure_openai":  # Azure OpenAI
        from langchain_openai import AzureChatOpenAI  # [openai] extra

        kwargs: dict[str, Any] = dict(azure_endpoint=s.azure_openai_endpoint,  # Azure OpenAI: endpoint and deployment ...
                                      # the "small" role may use its own deployment
                                      azure_deployment=(s.azure_openai_deployment if role == "default" else "")
                                      or model,  # deployment name (role models are deployments too)
                                      # API version and the shared limits
                                      api_version=s.azure_openai_api_version, temperature=temperature,
                                      # two retries on rate limits
                                      max_tokens=s.llm_max_tokens, timeout=s.llm_timeout_s, max_retries=2)
        if s.azure_use_entra_auth:  # managed identity / az login: no key anywhere
            from azure.identity import DefaultAzureCredential, get_bearer_token_provider  # [openai] extra includes azure-identity

            # the token provider fetches and refreshes Entra ID tokens for Azure OpenAI automatically
            kwargs["azure_ad_token_provider"] = get_bearer_token_provider(
                # Entra ID token instead of an API key (az login / managed identity)
                DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default")
        else:  # an API key is set
            kwargs["api_key"] = s.llm_api_key  # classic API key
        llm = AzureChatOpenAI(**kwargs, **overrides)  # the Azure chat model
    elif p == "anthropic":  # Anthropic
        from langchain_anthropic import ChatAnthropic  # [anthropic] extra

        llm = ChatAnthropic(model=model, api_key=s.llm_api_key, temperature=temperature,  # the Anthropic chat model
                            # Anthropic: same limits, two retries
                            max_tokens=s.llm_max_tokens, timeout=s.llm_timeout_s, max_retries=2, **overrides)
    else:  # pragma: no cover - the Literal type in config.py already rejects unknown values
        raise ValueError(f"unknown LLM_PROVIDER={p}")  # unreachable
    _MODELS[key] = llm  # remember for next time
    return llm  # the configured chat model


def task_system(task: str, system: str) -> SystemMessage:  # used here by ask, ask_json
    """Build a system message that starts with the '## task: <name>' header the offline model dispatches on."""
    # the "## task:" line lets the offline model pick the right heuristic; real models just read the prompt
    return SystemMessage(f"## task: {task}\n{system.strip()}")


# used by core/graphrag.py (KnowledgeGraph.global_search); core/retrieval.py (hyde); k1/agents.py (_support, synthesize);
#   scripts/doctor.py (main)
def ask(task: str, system: str, user: str, *, role: str = "default") -> str:
    """Single-shot completion returning text (synthesis, HyDE, the LLM judge, scripts/doctor.py)."""
    msg = get_chat_model(role).invoke([task_system(task, system), HumanMessage(user)])  # one round trip
    return strip_thinking(str(msg.content))  # plain text without reasoning blocks


# used here by ask_json
_JSON_BLOCK = re.compile(r"\{.*\}", re.S)  # the outermost {...} in a free-text answer


# used by core/graphrag.py (KnowledgeGraph.global_search, extract); core/retrieval.py (multi_query); k1/agents.py (router)
def ask_json(task: str, system: str, user: str, schema: Type[T], *, role: str = "default") -> T:
    """Structured answer validated against `schema`.

    1. native structured output (tool calling / JSON-schema mode) when the provider supports it;
    2. otherwise ask for JSON in plain text, take the first {...} block and validate it;
    3. one repair round that shows the model its own validation error.
    Raises ValueError when no valid object came back (callers decide the fallback, e.g. the router searches all).
    """
    llm = get_chat_model(role)  # model for this role
    messages: list[BaseMessage] = [task_system(task, system), HumanMessage(user)]  # the conversation
    try:  # step 1
        return llm.with_structured_output(schema).invoke(messages)  # type: ignore[return-value]
    except Exception as exc:  # provider without tool calling, malformed JSON, ...
        log.debug("structured output failed for %s (%s); falling back to JSON text", task, exc)  # visible at DEBUG
    hint = json.dumps(schema.model_json_schema())[:3000]  # the schema, shortened for small context windows
    messages.append(HumanMessage(f"Respond ONLY with JSON matching this schema:\n{hint}"))  # step 2 prompt
    last_err = ""  # last validation error, for the final message
    for _ in range(2):  # step 2, then one repair (step 3)
        raw = strip_thinking(str(llm.invoke(messages).content))  # free-text answer
        m = _JSON_BLOCK.search(raw)  # first {...}
        try:  # validate
            return schema.model_validate_json(m.group(0) if m else raw)  # a typed object
        except (ValidationError, ValueError) as err:  # not valid JSON for this schema
            last_err = str(err)[:500]  # keep it short
            messages.append(AIMessage(raw))  # show the model what it said ...
            messages.append(HumanMessage(f"That JSON was invalid: {last_err}. Fix it."))  # ... and why it failed
    raise ValueError(f"model did not return valid {schema.__name__}: {last_err}")  # caller falls back


# used here by strip_thinking
_THINK = re.compile(r"<think>.*?</think>", re.S)  # a reasoning block, possibly spanning lines


def strip_thinking(text: str) -> str:  # used here by ask, ask_json
    """Reasoning models served locally (qwen3, deepseek-r1) may emit <think> blocks; drop them."""
    return _THINK.sub("", text).strip()  # remove every block and surrounding whitespace


# used by core/graphrag.py (_extract_offline, _map_offline, _reduce_offline); core/retrieval.py (_hyde_offline, _mq_offline);
#   k1/agents.py (_entail_offline, _route_offline, _synth_offline)
def last_user_text(messages: list[BaseMessage]) -> str:
    """Text of the last human message (offline heuristics read their input from it)."""
    for m in reversed(messages):  # search from the end
        if isinstance(m, HumanMessage):  # a user message
            return str(m.content)  # its text
    return ""  # no human message present
