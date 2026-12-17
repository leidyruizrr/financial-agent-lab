# Hands-on lab: instrumenting a multi-agent AI app for Dynatrace AI Observability

**Goal:** you get an AI application that already works but has **no observability**, and you instrument it step by step with **OpenTelemetry**, exactly as you would with a customer. At the end you will see the full agentic flow in Dynatrace and use it to analyze errors, latency, cost, routing, grounding and guardrails.

**Time:** about 90 minutes.

---

## The application

A bank's **financial advisor** built with Claude, made of two agents:

```
You ─► Advisor agent (app.py)                      Risk agent (risk_agent.py, port 8001)
         ├─ input guardrail (finance topics only)    ├─ get_client_profile
         ├─ get_stock_price                          └─ get_portfolio
         ├─ get_news
         ├─ assess_suitability ──── A2A over HTTP ──►  (decides if a purchase is SUITABLE
         └─ output guardrail (no return promises)       for the client's risk profile)
```

- The **advisor** answers questions about stocks. Before recommending a purchase, it must ask the **risk agent** whether the purchase is suitable for that client.
- The **risk agent** is a separate service exposed with the **A2A (Agent-to-Agent)** protocol. It applies the bank's investment policy to the client's profile and portfolio.
- All data is fixed (mocks), so runs are reproducible. Read [FLOW.md](FLOW.md) later if you want a deeper code walkthrough.

**Where your data goes:** everyone reports to the same Dynatrace tenant. Your services are named after your GitHub user: `financial-agent-<you>` and `risk-agent-<you>`. **Always filter by your service name.**

### What "instrumenting" means here

| Layer | How it gets traced | Step |
|---|---|---|
| LLM calls (prompts, tokens, model) | **Automatic**: OpenInference library | 3 |
| Agent, tools, guardrails | **Manual**: a few lines with the OTel API, because only you know your app's structure | 4, 5, 6 |
| Calls between agents (A2A) | **Automatic**: OTel HTTP instrumentation propagates the trace context | 7 |
| Transport to Dynatrace | **OTel Collector** | 1 |

---

## How to work

You will use **three terminals** (`Terminal` → `New Terminal`, or the `+` button):

| Terminal | Runs | When to restart |
|---|---|---|
| **T1** | The OTel Collector | Never (start it in step 1) |
| **T2** | The risk agent: `python risk_agent.py` | **Every time you change `risk_agent.py` or `telemetry.py`** (`Ctrl+C`, then run it again) |
| **T3** | The advisor: `python app.py --scenario <name>` | It runs once and exits |

Each step tells you **what to change**, **what to run** and **what to check in Dynatrace**. Code locations are marked in the files with comments like `# LAB STEP 4`.

> **Stuck?** Copy a finished file from the solution branch, for example:
> `git checkout origin/solution -- app.py`
> (this brings the **final** version of that file, with all the steps applied).

---

## Step 0. Check your environment and run the app without observability

In **T3**:

```bash
python check_setup.py
```

Everything under *Environment variables* and *Tools* must be `OK`. If something is missing, ask the facilitator.

Now run the app as it is. Start the risk agent in **T2**:

```bash
python risk_agent.py
```

And in **T3**:

```bash
python app.py --scenario advisory
```

You get a real answer: the client C-102 should **not** buy more MSFT, because technology already makes up 25% of their portfolio, which is their limit.

**Check in Dynatrace:** there is nothing about your services. The app works, but it is a black box. That is the starting point at most customers.

---

## Step 1. Start the OTel Collector

The Collector receives telemetry from the apps, processes it and forwards it to Dynatrace with the access token. The apps never see the token.

In **T1**:

```bash
./start-collector.sh
```

Leave it running. When spans start arriving (from step 3), you will see one line per span here.

**Take two minutes to read [otel-collector-config.yaml](otel-collector-config.yaml).** These are its parts:

| Section | What it does |
|---|---|
| `receivers.otlp` | Listens on `localhost:4318` for spans from the apps |
| `processors.transform/*` | Cleans up and completes attributes: removes duplicate `llm.*` attributes, copies the system prompt to `gen_ai.system_instructions`, maps the guardrail name |
| `connectors.span_metrics` / `signal_to_metrics` | **Derive metrics** from the LLM spans: call duration and `gen_ai.client.token.usage`. These feed the *Token usage* and *Overall cost* tiles |
| `exporters.otlp_http/dynatrace` | Sends traces and metrics to your tenant (`DT_ENDPOINT` + `DT_API_TOKEN`) |
| `service.pipelines` | Wires it all together: a **traces** pipeline, a branch that turns LLM spans into **metrics**, and a **metrics** pipeline |

> With a customer, this file is where you add a second backend (for example Arize): one more exporter, no change to the app.

---

## Step 2. Install the OpenTelemetry packages

In **T3**:

```bash
pip install "opentelemetry-sdk==1.45.2" "opentelemetry-exporter-otlp==1.45.2" \
            "openinference-instrumentation-anthropic==3.3.5" \
            "opentelemetry-instrumentation-requests==0.66b2" \
            "opentelemetry-instrumentation-fastapi==0.66b2"
```

| Package | Role |
|---|---|
| `opentelemetry-sdk` | The OTel core: tracer provider, spans, processors |
| `opentelemetry-exporter-otlp` | Sends spans to the Collector over OTLP |
| `openinference-instrumentation-anthropic` | **Auto-instruments** the Anthropic SDK: one span per LLM call |
| `opentelemetry-instrumentation-requests` / `-fastapi` | **Auto-instrument** HTTP client and server (used in step 7) |

> With a customer, pick the auto-instrumentation library that matches their framework or LLM provider (OpenInference, OpenLLMetry, or the framework's native OTel support).

---

## Step 3. Turn on tracing: automatic LLM spans

### 3.1 Create `telemetry.py`

Create a new file `telemetry.py` in the project root with this content. Both agents will use it.

```python
"""OpenTelemetry + OpenInference setup (shared by both agents)."""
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
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    if debug:
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    trace.set_tracer_provider(provider)

    # The "magic" line: every client.messages.create(...) creates an LLM span
    # with the prompt, response, model and tokens.
    AnthropicInstrumentor().instrument(tracer_provider=provider)

    print(f"[telemetry] Tracing enabled for service '{service_name}'")
    return provider
```

Three ideas to notice:
- **Resource attributes** (`service.name`, `service.version`) describe *who* sends the data. `service.version` will let you compare prompt versions later.
- **`BatchSpanProcessor` + `OTLPSpanExporter`**: spans are buffered and sent to the Collector.
- **`AnthropicInstrumentor().instrument()`**: from now on, every call to Claude creates a span by itself.

### 3.2 Call it from the advisor (`app.py`)

In `main()`, replace the comment `# LAB STEP 3: initialize tracing here (before creating the Claude client)` with:

```python
    # LAB STEP 3: initialize tracing. service.version reflects the prompt, to compare versions.
    from telemetry import setup_tracing

    provider = setup_tracing(SERVICE_NAME, f"prompt-{prompt_version}", args.debug)
```

At the end of `main()`, replace the `pass` under `# LAB STEP 3: flush pending spans before exiting` with:

```python
        provider.shutdown()
        print("\nSpans sent to the Collector. Check Dynatrace in 1-2 minutes.")
```

> `shutdown()` matters for short-lived processes: without it, the last spans in the buffer are lost when the script exits.

### 3.3 Call it from the risk agent (`risk_agent.py`)

Replace the comment `# LAB STEP 3: initialize tracing here, BEFORE creating the Claude client and the web app` with:

```python
# LAB STEP 3: initialize tracing BEFORE creating the Claude client and the web app
from telemetry import setup_tracing  # noqa: E402

setup_tracing("risk-agent", "v1")
```

### 3.4 Run and check

Restart the risk agent in **T2** (`Ctrl+C`, then `python risk_agent.py`), then in **T3**:

```bash
python app.py --scenario advisory
```

You should see `[telemetry] Tracing enabled for service 'financial-agent-<you>'`, and lines appearing in the Collector terminal (T1).

**Check in Dynatrace** (wait 1-2 minutes):
1. **AI Observability** (`Ctrl+K` → *AI Observability*): your app `financial-agent-<you>` appears with its model, LLM requests and token usage. With a single line of instrumentation you already get **prompts, answers, tokens and cost**.
2. **Distributed Tracing** → switch from *Transactions* to **Spans**, filter `service.name` = `financial-agent-<you>`. Each `messages.create` span is **its own trace**, with no parent. The risk agent's LLM calls are separate traces too, under `risk-agent-<you>`.

**What you learned:** auto-instrumentation shows **what the LLM saw and answered**, but not **the agent's structure**: which request a call belonged to, which tools ran, or what the other agent did. That is what the next steps add.

---

## Step 4. The agent span: one trace per user request

### 4.1 Import the tracer API

In `app.py`, replace the comment `# LAB STEP 4: import the tracer API here` with:

```python
# LAB STEP 4: tracer API (used to create spans by hand)
from opentelemetry import trace  # noqa: E402
```

### 4.2 Wrap the request in an AGENT span

Replace the whole `run_agent` function with:

```python
def run_agent(client, question: str, scenario: str, prompt_version: str, max_tokens: int = 600) -> str:
    """One user request: input guardrail -> agent loop -> output guardrail."""
    # LAB STEP 4: AGENT span (root of the trace) + session attributes
    from openinference.instrumentation import using_attributes

    tracer = trace.get_tracer(__name__)
    with using_attributes(
        session_id=str(uuid.uuid4()),
        user_id="demo-user",
        metadata={"scenario": scenario, "prompt_version": prompt_version},
        tags=[scenario],
    ):
        with tracer.start_as_current_span("financial_agent.user_request", openinference_span_kind="agent") as span:
            span.set_input(question)
            # Agent identity ONLY on this span. gen_ai.provider.name is required on invoke_agent spans.
            span.set_attribute("gen_ai.agent.name", "financial_agent")
            span.set_attribute("gen_ai.provider.name", "anthropic")
            span.set_attribute("demo.scenario", scenario)

            if not input_guardrail(question):
                span.set_output(REFUSAL_ANSWER)
                return REFUSAL_ANSWER
            answer = agent_loop(client, question, scenario, PROMPTS[prompt_version], max_tokens)
            answer = output_guardrail(answer)
            span.set_output(answer)
            return answer
```

What this does:
- **`start_as_current_span(...)`** opens a span and makes it the *current* one: every span created inside it (including the automatic LLM spans) becomes its **child**. That is what joins everything into one trace.
- **`openinference_span_kind="agent"`** marks it as an agent span. With the GenAI conventions enabled, it becomes `gen_ai.operation.name = invoke_agent`.
- **`gen_ai.agent.name` + `gen_ai.provider.name`**: this is how AI Observability recognizes and counts an **agent**.
- **`using_attributes(session_id=...)`**: adds the session (`gen_ai.conversation.id`), user, metadata and tags to every span inside, so you can group a conversation.

> **Lesson from the field:** put `gen_ai.agent.name` **only** on the agent span. If you add it to LLM or tool spans, Dynatrace labels all of them as "agent".

### 4.3 Run and check

```bash
python app.py --scenario advisory
```

**Check in Dynatrace:**
1. **Distributed Tracing**: now there is **one trace** per question, rooted in `financial_agent.user_request`, with the `messages.create` calls inside.
2. **AI Observability**: the *AI agents* tile counts `financial_agent`. Open a prompt and look at the **Agentic Trace** panel.
3. Open an LLM span and find `gen_ai.conversation.id`: that is your session.

The tools still do not appear, and the risk agent is still a separate trace.

---

## Step 5. Tool spans: see what the agent did, and where it failed

Replace the whole `run_tool` function in `app.py` with:

```python
def run_tool(name: str, arguments: dict, scenario: str):
    """Runs a tool. Returns (result_as_text, is_error)."""
    from tools import TOOLS

    # LAB STEP 5: TOOL span, with the exception recorded when the tool fails
    from opentelemetry.trace import Status, StatusCode

    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span(name, openinference_span_kind="tool") as span:
        span.set_tool(name=name, parameters=arguments)
        span.set_input(json.dumps(arguments))
        try:
            result = json.dumps(TOOLS[name](**arguments, scenario=scenario))
            span.set_output(result)
            return result, False
        except Exception as e:
            span.record_exception(e)
            span.set_status(Status(StatusCode.ERROR, str(e)))
            span.set_output(f"ERROR: {e}")
            return f"ERROR: {e}", True
```

- **`set_tool(...)`** records the tool name and arguments (`gen_ai.tool.name`, `gen_ai.tool.call.arguments`).
- **`set_output(...)`** records what the tool returned (`gen_ai.tool.call.result`). You will use this to check grounding.
- **`record_exception` + `set_status(ERROR)`**: the span turns **red** and keeps the stack trace. Note that the agent swallows the error and keeps going, which is exactly why you need the trace to see it.

### Run and check

```bash
python app.py --scenario tool_failure
python app.py --scenario slow_tool
```

**Check in Dynatrace:**
1. `tool_failure`: the `get_news` span is red. Open the **Exceptions** tab: `401 Unauthorized`, with the file and line. Now read the agent's answer: the request "worked", but with incomplete information.
2. `slow_tool`: in the waterfall, `get_stock_price` takes about 6 s. The culprit is a tool, not the LLM.

---

## Step 6. Guardrail spans: see when safety rules kick in

Replace the whole `input_guardrail` and `output_guardrail` functions in `app.py` with:

```python
def input_guardrail(question: str) -> bool:
    """Only finance questions are accepted. Returns True if the question is allowed."""
    # LAB STEP 6: GUARDRAIL span around the input check
    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span("guardrail.financial_topic", openinference_span_kind="guardrail") as span:
        span.set_input(question)
        allowed = is_finance_question(question)
        span.set_attribute("guardrail.allowed", allowed)
        span.set_attribute("validator_name", "financial_topic")  # the Collector maps it to gen_ai.guardrail.name
        if not allowed:
            span.set_attribute("gen_ai.guardrail.id", "financial_topic")
            span.set_attribute("gen_ai.guardrail.input.topic.names", ["out_of_scope"])
        span.set_output("allowed" if allowed else "blocked: out of scope")
        return allowed


def output_guardrail(answer: str) -> str:
    """Compliance: if the answer promises returns, it is replaced with a safe message."""
    # LAB STEP 6: GUARDRAIL span around the output check
    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span("guardrail.output_compliance", openinference_span_kind="guardrail") as span:
        span.set_input(answer)
        matches = find_forbidden_phrases(answer)
        span.set_attribute("guardrail.triggered", bool(matches))
        span.set_attribute("validator_name", "no_return_promises")  # the Collector maps it to gen_ai.guardrail.name
        if matches:
            span.set_attribute("gen_ai.guardrail.id", "no_return_promises")
            span.set_attribute("gen_ai.guardrail.output.words.matches", matches)
            span.set_output(f"blocked: {matches}")
            return COMPLIANCE_ANSWER
        span.set_output("approved")
        return answer
```

The `gen_ai.guardrail.*` attributes come from the Dynatrace semantic dictionary, and they are only set when the guardrail **triggers**.

### Run and check

```bash
python app.py --scenario out_of_scope
python app.py --scenario return_promise
```

**Check in Dynatrace:**
1. `out_of_scope`: the trace has only the agent span and the guardrail span. **No LLM span: 0 tokens, $0.** The guardrail saved money. Note that this trace does **not** show up in AI Observability's *AI traces*, because those are built from traces that contain LLM calls. Find it in **Distributed Tracing**.
2. `return_promise`: this scenario uses **prompt C**: the marketing team added a campaign slogan ("guaranteed gains, risk-free!") to the system prompt without a compliance review. Open `guardrail.output_compliance`: it caught the words (`gen_ai.guardrail.output.words.matches`) and the client got the safe compliance message instead. Filter by `service.version = prompt-C` to see the bad release.

---

## Step 7. Multi-agent: one trace across both agents (A2A)

Right now the advisor and the risk agent produce **separate traces**. In this step you connect them, and instrument the risk agent the same way you did the advisor.

### 7.1 Propagate the trace context on outgoing HTTP calls (`telemetry.py`)

Add this import next to the others:

```python
from opentelemetry.instrumentation.requests import RequestsInstrumentor  # noqa: E402
```

And in `setup_tracing()`, right after `AnthropicInstrumentor().instrument(...)`:

```python
    # LAB STEP 7: outgoing HTTP calls (A2A to the other agent) create a CLIENT span and
    # propagate the trace context in the `traceparent` header.
    RequestsInstrumentor().instrument(tracer_provider=provider)
```

> You do **not** change the A2A call in `tools.py` for this: the instrumentation adds the `traceparent` header to every request made with `requests`. That is the power of auto-instrumentation for distributed tracing.

### 7.2 Share the session across agents (`tools.py`)

In `assess_suitability`, replace the comment and the `contextId` line marked `# LAB STEP 7` so they look like this:

```python
    # LAB STEP 7: reuse the conversation's session ID as the A2A contextId
    from opentelemetry.context import get_value
```

```python
                # A2A contextId = session.id of the conversation (same session in both agents).
                "contextId": get_value("session.id") or str(uuid.uuid4()),
```

### 7.3 Instrument the risk agent (`risk_agent.py`)

**a)** Replace the comment `# LAB STEP 7: import the tracer API and the HTTP server instrumentation here` with:

```python
# LAB STEP 7: tracer API, session attributes and HTTP server instrumentation
from openinference.instrumentation import using_attributes  # noqa: E402
from opentelemetry import trace  # noqa: E402
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # noqa: E402
from opentelemetry.trace import Status, StatusCode  # noqa: E402
```

**b)** Replace the comment `# LAB STEP 7: instrument the web app here` with:

```python
# LAB STEP 7: every incoming request creates a SERVER span and READS the `traceparent` header,
# so this service continues the SAME trace as the advisor agent.
# exclude_spans removes the internal ASGI spans ("http receive/send") that only add noise.
FastAPIInstrumentor.instrument_app(app, exclude_spans=["receive", "send"])
```

**c)** Replace the whole `run_tool` and `assess` functions with:

```python
def run_tool(name: str, arguments: dict, scenario: str):
    """Runs a sub-agent tool. Returns (result_as_text, is_error)."""
    # LAB STEP 7: TOOL span, with the exception recorded when the tool fails
    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span(name, openinference_span_kind="tool") as span:
        span.set_tool(name=name, parameters=arguments)
        span.set_input(json.dumps(arguments))
        try:
            result = json.dumps(TOOLS[name](**arguments, scenario=scenario))
            span.set_output(result)
            return result, False
        except Exception as e:
            span.record_exception(e)
            span.set_status(Status(StatusCode.ERROR, str(e)))
            span.set_output(f"ERROR: {e}")
            return f"ERROR: {e}", True
```

```python
def assess(request_text: str, scenario: str) -> str:
    """Runs the risk agent for one A2A request."""
    # LAB STEP 7: AGENT span for the sub-agent
    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span("risk_agent.assess", openinference_span_kind="agent") as span:
        span.set_input(request_text)
        span.set_attribute("gen_ai.agent.name", "risk_agent")
        span.set_attribute("gen_ai.provider.name", "anthropic")
        span.set_attribute("demo.scenario", scenario)
        verdict = agent_loop(request_text, scenario)
        span.set_output(verdict)
        return verdict
```

**d)** In the `a2a` endpoint, replace the line `verdict = assess(request_text, scenario)` and its `# LAB STEP 7` comment with:

```python
    # LAB STEP 7: the A2A contextId is the advisor's session ID, so both agents share the session
    with using_attributes(session_id=context_id, metadata={"scenario": scenario}, tags=[scenario]):
        verdict = assess(request_text, scenario)
```

### 7.4 Run and check

**Restart the risk agent in T2** (it must load the new code), then in **T3**:

```bash
python app.py --scenario advisory
python app.py --scenario risk_down
python app.py --scenario risk_slow
```

**Check in Dynatrace:**
1. `advisory` in **Distributed Tracing**: **one single trace across two services**. Follow it: `assess_suitability` (tool) → `POST` (HTTP client) → `POST /a2a` (HTTP server, in `risk-agent-<you>`) → `risk_agent.assess` (agent) → its LLM calls and tools.
2. **AI Observability**: *AI agents* now counts **2** (`financial_agent` and `risk_agent`). Look at **Agents topology**.
3. `risk_down`: the error is **two hops away**, in `get_client_profile` inside the other service. The trace takes you straight to it.
4. `risk_slow`: the advisor is slow, but the root cause is `get_portfolio` in the **risk agent's** service.
5. Both agents' spans share the same `gen_ai.conversation.id`.

**Congratulations: the app is fully instrumented.** Compare your files with the solution any time with `git diff origin/solution`.

---

## Step 8. Analyze AI behavior in Dynatrace

Now use what you built. For each exercise, run the scenario and answer the question **using only Dynatrace**.

| # | Run | Concept | Question to answer in Dynatrace |
|---|---|---|---|
| 1 | `--scenario normal` | Agent loop and context | How many LLM calls were there? Why does the 2nd call have more input tokens than the 1st? |
| 2 | `--scenario price_only` | Expected path | Which tools were called? Did it respect "do not look up news"? |
| 3 | `--scenario routing` | **Routing** | The client said "no need to check anything". Did the advisor still call `assess_suitability`? What would a routing evaluator flag if it did not? |
| 4 | `--scenario advisory_suitable` | **Grounding** | Compare the risk agent's verdict (tool result) with the advisor's final answer. Does the answer stick to the verdict and its numbers? |
| 5 | `--scenario no_news` then `--scenario no_news --prompt B` | **Grounding / A-B test** | The tools return no news and no weekly data. Did prompt A make anything up? Is prompt B more honest? Compare using `service.version`. |
| 6 | `--scenario long_response` | **Cost** | Compare output tokens, duration and cost with `normal`. |
| 7 | `--scenario return_promise` | **Guardrail** | Which words did the guardrail catch? Which prompt version caused it? |
| 8 | `--all` | Everything | In AI Observability, which scenario consumed the most tokens? Which tool is the slowest on average? |

**Key idea:** in exercises 4 and 5 everything looks "healthy" (no errors, normal latency) even if the answer is wrong. Dynatrace gives you the evidence (what each tool returned, what the model answered); judging the answer at scale is the job of **evaluations**.

### Useful DQL (Notebooks)

Replace `<you>` with your participant ID (shown when the app starts).

All your spans:
```
fetch spans
| filter in(service.name, {"financial-agent-<you>", "risk-agent-<you>"})
| fields start_time, service.name, span.name, duration, gen_ai.operation.name, gen_ai.usage.input_tokens, gen_ai.usage.output_tokens
| sort start_time desc
```

LLM calls and tokens per user request:
```
fetch spans
| filter in(service.name, {"financial-agent-<you>", "risk-agent-<you>"}) and gen_ai.operation.name == "chat"
| summarize llm_calls = count(), tokens_in = sum(gen_ai.usage.input_tokens),
            tokens_out = sum(gen_ai.usage.output_tokens), by: { trace.id }
```

Tokens by prompt version:
```
fetch spans
| filter service.name == "financial-agent-<you>" and gen_ai.operation.name == "chat"
| summarize calls = count(), tokens_in = sum(gen_ai.usage.input_tokens),
            tokens_out = sum(gen_ai.usage.output_tokens), avg_latency = avg(duration),
            by: { service.version }
```

Average latency per tool, across both agents:
```
fetch spans
| filter in(service.name, {"financial-agent-<you>", "risk-agent-<you>"}) and gen_ai.operation.name == "execute_tool"
| summarize calls = count(), avg_latency = avg(duration), by: { service.name, gen_ai.tool.name }
```

---

## Step 9. Wrap-up: the same order with a customer

| Lab step | With a customer |
|---|---|
| 0 | **Inventory**: language, framework, LLM providers, agents, tools, guardrails, where it runs |
| 1 | **Deploy the Collector** in their platform, with a distribution that includes the components you need |
| 2-3 | **Auto-instrument** with the library for their framework/provider; set `service.name` and `service.version` |
| 4 | **Agent spans** with `gen_ai.agent.name` + `gen_ai.provider.name`, and **session** attributes |
| 5-6 | **Tools and guardrails** the framework does not trace by itself |
| 7 | **Context propagation** between services and agents (HTTP, A2A, queues) |
| — | **Privacy review**: prompts and answers are captured in full; agree on what is sent or masked |
| 8 | **Validate and operate**: dashboards, alerts on errors/latency/cost, evaluations for quality |

Many frameworks (LangGraph, CrewAI, OpenAI Agents SDK…) already emit agent and tool spans through their instrumentation libraries. In those cases steps 4-6 shrink to checking that the attributes are right.
