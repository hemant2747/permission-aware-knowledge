"""core/telemetry.py - tracing spans and lightweight in-process metrics.

Purpose
    Measure every agent node. If OTEL_ENDPOINT is set and the OpenTelemetry packages are installed,
    spans go to an OTLP collector (Jaeger, Grafana Tempo, Azure Monitor via the collector). Otherwise
    span() is a near-free no-op that still records durations, so /metrics and the evaluator can report
    latency percentiles.

Outcome
    @traced("k1.router")  -> wraps a function in a span named k1.router and records its duration
    incr("k1.post_filter_denials") -> increments a counter (this one should stay 0: alert if it moves)
    latency_summary()     -> {"k1.router": {"count", "p50_ms", "p95_ms", "max_ms"}, ...}
    COUNTERS              -> {"http.200": 12, "k1.cache_hits": 3, ...}

Used by
    k1/agents.py (@traced on every node, incr), agent_api/routes.py (cache counters),
    agent_api/main.py (setup_tracing, /metrics, per-status HTTP counters).

Uses
    core/config.py (OTEL_ENDPOINT, SERVICE_NAME), numpy; optional opentelemetry-sdk / exporter ([otel] extra).
"""
from __future__ import annotations  # postponed annotations

import functools  # wraps: keep the decorated function's name and docstring
import logging  # log when tracing is enabled or unavailable
import time  # perf_counter for durations
from collections import defaultdict  # dicts that create missing keys automatically
from contextlib import contextmanager  # build span() as a "with" block
from typing import Any, Callable  # type hints

import numpy as np  # percentiles

from .config import get_settings  # OTEL_ENDPOINT, SERVICE_NAME

# used here by setup_tracing
log = logging.getLogger("telemetry")  # logger "telemetry"
# used here by setup_tracing, span
_tracer = None  # OpenTelemetry tracer when enabled, else None
# used here by latency_summary, span
LATENCIES: dict[str, list[float]] = defaultdict(list)  # span name -> recent durations in ms
# used by agent_api/main.py (metrics); agent_api/routes.py (admin_stats); used here by incr; tested in test_k1.py
COUNTERS: dict[str, int] = defaultdict(int)  # counter name -> count


def setup_tracing() -> None:  # used by agent_api/main.py (create_app)
    """Enable OpenTelemetry export if OTEL_ENDPOINT is set (called once by agent_api/main.py)."""
    global _tracer  # we set the module-level tracer
    s = get_settings()  # current configuration
    if not s.otel_endpoint:  # tracing not configured: keep the no-op behaviour
        return  # nothing to do
    try:  # optional packages
        from opentelemetry import trace  # [otel] extra
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter  # OTLP exporter (gRPC)
        from opentelemetry.sdk.resources import Resource  # service metadata
        from opentelemetry.sdk.trace import TracerProvider  # span provider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor  # batches spans before export

        provider = TracerProvider(resource=Resource.create({"service.name": s.service_name}))  # names this service
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=s.otel_endpoint, insecure=True)))  # export
        trace.set_tracer_provider(provider)  # make it the global provider
        _tracer = trace.get_tracer(s.service_name)  # the tracer span() will use
        log.info("OpenTelemetry tracing -> %s", s.otel_endpoint)  # confirm in the logs
    except ImportError:  # packages missing: warn and continue without export
        log.warning("OTEL_ENDPOINT set but opentelemetry packages not installed")  # tracing stays off


# used here by wrapper
@contextmanager
def span(name: str, **attrs: Any):  # -> a context manager timing one step (an OpenTelemetry span when tracing is on)
    """with span("name", key=value): ...  -> one trace span (if enabled) plus a recorded duration."""
    t0 = time.perf_counter()  # start time
    if _tracer is not None:  # real tracing
        with _tracer.start_as_current_span(name) as sp:  # open a real span
            for k, v in attrs.items():  # attach attributes (only simple types are allowed by OTel)
                sp.set_attribute(k, v if isinstance(v, (str, int, float, bool)) else str(v))  # attributes on the span
            yield sp  # run the with-block inside the span
    else:  # tracing off: just measure the time
        yield None  # no tracing: just run the block
    LATENCIES[name].append((time.perf_counter() - t0) * 1000)  # record duration in milliseconds
    if len(LATENCIES[name]) > 5000:  # keep memory bounded: drop the oldest half
        del LATENCIES[name][:2500]  # drop the oldest half


def traced(name: str) -> Callable:  # used by k1/agents.py (acl_recheck, audit, deny_probe)
    """Decorator form of span(): @traced("k1.router")."""

    def deco(fn: Callable) -> Callable:  # receives the function
        @functools.wraps(fn)  # keep fn's name/docstring (LangGraph and debuggers show them)
        def wrapper(*a, **kw):  # -> the decorated function's result; its duration is recorded under the step's name
            with span(name):  # time the call
                return fn(*a, **kw)  # call the original function

        return wrapper  # the wrapped function

    return deco  # the decorator


# used by agent_api/main.py (request_context); agent_api/routes.py (_audit_cache_hit); k1/agents.py (acl_recheck)
def incr(name: str, n: int = 1) -> None:
    """Increase counter `name` by n."""
    COUNTERS[name] += n  # add n


def latency_summary() -> dict[str, dict[str, float]]:  # used by agent_api/main.py (metrics)
    """Percentiles per span name, for /metrics."""
    out = {}  # result
    for name, xs in LATENCIES.items():  # each span name
        if xs:  # skip names without measurements
            a = np.asarray(xs)  # durations as an array
            out[name] = {"count": len(xs), "p50_ms": float(np.percentile(a, 50)),  # count and percentiles
                         "p95_ms": float(np.percentile(a, 95)), "max_ms": float(a.max())}  # 95th percentile and slowest call
    return out  # summary per span name
