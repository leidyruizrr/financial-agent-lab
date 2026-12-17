"""OpenTelemetry + OpenInference setup (shared by both agents).

This file is the "instrumentation": it runs ONCE when each service starts, and from then on:
  - every call to Claude creates an LLM span automatically (OpenInference), and
  - every outgoing HTTP call made with `requests` creates a CLIENT span and carries the
    trace context (`traceparent` header) to the other agent, so the trace is not broken.
"""
import getpass
import os
import re

# Ask OpenInference to also emit the standard gen_ai.* attributes
# understood by the Dynatrace AI Observability app.
os.environ.setdefault("OPENINFERENCE_ENABLE_GENAI_SEMCONV", "true")

from openinference.instrumentation import TracerProvider  # noqa: E402
from openinference.instrumentation.anthropic import AnthropicInstrumentor  # noqa: E402
from opentelemetry import trace  # noqa: E402
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # noqa: E402
from opentelemetry.instrumentation.requests import RequestsInstrumentor  # noqa: E402
from opentelemetry.sdk.resources import Resource  # noqa: E402
from opentelemetry.sdk.trace.export import (  # noqa: E402
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
)


def participant_id() -> str:
    """Who is running this lab. In GitHub Codespaces, GITHUB_USER is set automatically."""
    raw = os.getenv("LAB_PARTICIPANT") or os.getenv("GITHUB_USER") or getpass.getuser()
    return re.sub(r"[^a-z0-9-]+", "-", raw.lower()).strip("-") or "anonymous"


def setup_tracing(service_base_name: str, service_version: str, debug: bool = False) -> TracerProvider:
    # Every participant reports to the same tenant: the suffix makes each service easy to find.
    service_name = f"{service_base_name}-{participant_id()}"
    resource = Resource.create(
        {
            "service.name": service_name,
            # Lets you compare versions (for example prompt A vs. B) in Dynatrace.
            "service.version": service_version,
            "deployment.environment": "lab",
            "lab.participant": participant_id(),
        }
    )
    provider = TracerProvider(resource=resource)

    # Send spans to the local OTel Collector (http://localhost:4318 by default).
    # The Collector authenticates and forwards them to Dynatrace.
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    if debug:
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    trace.set_tracer_provider(provider)

    # The "magic" line: every client.messages.create(...) creates an LLM span
    # with the prompt, response, model and tokens.
    AnthropicInstrumentor().instrument(tracer_provider=provider)

    # LAB STEP 7: outgoing HTTP calls (A2A to the other agent) create a CLIENT span and
    # propagate the trace context in the `traceparent` header.
    RequestsInstrumentor().instrument(tracer_provider=provider)

    print(f"[telemetry] Tracing enabled for service '{service_name}'")
    return provider
