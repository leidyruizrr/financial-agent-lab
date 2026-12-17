# Code walkthrough: how the multi-agent flow runs, file by file

What code runs, and in what order, when you run:

```powershell
python app.py --scenario advisory
```

Links open the file at the exact line (in VS Code: `Ctrl+click`).

> **This walkthrough describes the instrumented code in the `solution` branch** (the end result of [LAB.md](LAB.md)). On `main`, `telemetry.py` does not exist yet and the spans are not there.

> **To see the diagrams in VS Code:** open the preview with `Ctrl+Shift+V`. If the diagrams show up as text, install the **Markdown Preview Mermaid Support** extension (`bierner.markdown-mermaid`). They render on GitHub without installing anything.

---

## 1. Component diagram

```mermaid
flowchart TD
    U([User in the terminal<br/>python app.py --scenario advisory]) --> MAIN

    subgraph APP["app.py: ADVISOR AGENT (financial-agent-demo)"]
        MAIN["main()<br/>reads arguments and starts"] --> AGENT["run_agent()<br/>AGENT span: financial_agent.user_request"]
        AGENT --> IG{"input_guardrail()<br/>is it about finance?"}
        IG -- No --> BLOCK["Refusal<br/>(0 tokens, Claude not called)"]
        IG -- Yes --> LOOP["AGENT LOOP<br/>max. 5 iterations"]
        LOOP --> LLM["client.messages.create()<br/>automatic LLM span"]
        LLM --> DEC{"stop_reason<br/>did it ask for tools?"}
        DEC -- Yes --> TOOL["run_tool()<br/>TOOL span"]
        TOOL -- "result goes back into the conversation" --> LOOP
        DEC -- "No: it answered with text" --> OG{"output_guardrail()<br/>does it promise returns?"}
        OG -- Yes --> SAFE["Compliance message"]
        OG -- No --> FIN["Final answer"]
    end

    TOOL --> TOOLS["tools.py<br/>get_stock_price() / get_news()<br/>fixed data (mocks)"]
    TOOL --> A2A["tools.py<br/>assess_suitability()<br/>A2A client (requests + traceparent)"]

    subgraph RISK["risk_agent.py: RISK AGENT (risk-agent-demo, :8001)"]
        SRV["POST /a2a<br/>JSON-RPC message/send<br/>SERVER span"] --> RA["assess()<br/>AGENT span: risk_agent.assess"]
        RA --> RLLM["client.messages.create()<br/>investment policy in the system prompt"]
        RLLM --> RT["run_tool()<br/>risk_tools.py: get_client_profile() / get_portfolio()"]
        RT --> RLLM
    end

    A2A == "HTTP POST /a2a<br/>same trace" ==> SRV
    SRV -. "VERDICT: SUITABLE / NOT SUITABLE" .-> A2A

    LLM <--> CLAUDE(("Claude API<br/>Anthropic"))
    RLLM <--> CLAUDE

    TEL["telemetry.py<br/>setup_tracing()<br/>OpenInference + HTTP instrumentation"] -. "configured once per service" .-> MAIN
    TEL -. "configured once per service" .-> SRV

    APP == "spans OTLP<br/>localhost:4318" ==> COL["otel-collector-config.yaml<br/>otelcol-contrib<br/>attribute cleanup + metrics"]
    RISK == "spans OTLP" ==> COL
    COL == "traces + metrics<br/>(Api-Token)" ==> DT[("Dynatrace<br/>AI Observability<br/>Distributed Tracing")]
```

## 2. Sequence diagram (scenario `advisory`)

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant A as app.py (advisor)
    participant T as tools.py
    participant R as risk_agent.py
    participant RT as risk_tools.py
    participant C as Claude API
    participant O as OTel Collector
    participant D as Dynatrace

    U->>A: "I am client C-102. Should I buy more MSFT shares?"
    A->>A: input_guardrail(): finance question → allowed
    rect rgba(120,120,255,0.12)
    Note over A,C: Advisor agent loop: iteration 1
    A->>C: messages.create(system prompt + question + 3 tools)
    C-->>A: tool_use → get_stock_price, get_news, assess_suitability
    A->>T: get_stock_price("MSFT") / get_news("MSFT")
    T-->>A: price and news (mocks)
    A->>T: assess_suitability("C-102", "MSFT")
    T->>R: POST /a2a (JSON-RPC message/send + traceparent)
    rect rgba(255,180,80,0.15)
    Note over R,C: Risk agent loop (same trace, other service)
    R->>C: messages.create(investment policy + request)
    C-->>R: tool_use → get_client_profile, get_portfolio
    R->>RT: get_client_profile("C-102") / get_portfolio("C-102")
    RT-->>R: conservative, limit 25% / tech 12,500 of 50,000
    R->>C: messages.create(+ tool results)
    C-->>R: "VERDICT: NOT SUITABLE (25% = limit)"
    end
    R-->>T: A2A response with the verdict
    T-->>A: tool result
    end
    rect rgba(120,255,120,0.12)
    Note over A,C: Advisor agent loop: iteration 2
    A->>C: messages.create(+ all tool results)
    C-->>A: final text answer
    end
    A->>A: output_guardrail(): no return promises → approved
    A-->>U: answer
    A->>O: spans (both services send to the same Collector)
    O->>D: traces + metrics
```

---

## 3. Step by step, with line numbers

### Start-up (advisor)

| # | Where | What it does |
|---|---|---|
| 0 | [app.py:21](app.py#L21) `load_dotenv()` | Reads `.env` (if present): API key, model, Collector and risk agent URLs |
| 1 | [app.py:260](app.py#L260) `main()` | Reads arguments (`--scenario`, `--prompt`, `--all`, `--question`) |
| 2 | [app.py:274](app.py#L274) → [telemetry.py:35](telemetry.py#L35) `setup_tracing()` | Sets up instrumentation (see below) |
| 3 | [app.py:278](app.py#L278) `anthropic.Anthropic()` | Creates the Claude client |
| | [app.py:281-285](app.py#L281-L285) | Picks the question: one of [`SCENARIOS`](app.py#L53), all of them, or a free-form one |

**What [telemetry.py](telemetry.py) does (both services call it):**
- [line 14](telemetry.py#L14): enables the standard `gen_ai.*` attributes that Dynatrace understands.
- [line 29](telemetry.py#L29) `participant_id()`: the suffix of the service name (`GITHUB_USER` in Codespaces).
- [line 51](telemetry.py#L51): the OTLP exporter that sends spans to the Collector.
- [line 59](telemetry.py#L59): `AnthropicInstrumentor().instrument()`. From here on, **every call to Claude creates a span automatically**.
- [line 63](telemetry.py#L63): `RequestsInstrumentor().instrument()`. Every outgoing HTTP call creates a CLIENT span and **injects the `traceparent` header**, which is what keeps the trace together across agents.

### The advisor agent: [app.py:232](app.py#L232) `run_agent()`

| # | Where | What it does | Span in Dynatrace |
|---|---|---|---|
| 4a | [app.py:238](app.py#L238) `using_attributes()` | Adds session ID, user, metadata and tags to every span that follows | — |
| 4b | [app.py:244](app.py#L244) | Opens the **root span** with the agent identity (`gen_ai.agent.name`) | `financial_agent.user_request` (agent) |
| 5 | [app.py:251](app.py#L251) → [app.py:150](app.py#L150) `input_guardrail()` | Looks for finance words ([`is_finance_question`](app.py#L133)). If none, **stops here** without calling Claude | `guardrail.financial_topic` |
| 6 | [app.py:254](app.py#L254) → [app.py:209](app.py#L209) `agent_loop()` | **The agent loop**, at most 5 rounds ([line 215](app.py#L215)) | — |
| 7 | [app.py:216](app.py#L216) `client.messages.create()` | Sends Claude the system prompt ([`PROMPT_A/B/C`](app.py#L32)), the conversation and the available tools ([`TOOL_DEFINITIONS`](tools.py#L36)) | `messages.create` (llm), **automatic** |
| 7b | [app.py:219](app.py#L219) `stop_reason` | Did Claude answer with text? Leave the loop. Did it ask for tools (`tool_use`)? Continue | — |
| 8 | [app.py:226](app.py#L226) → [app.py:187](app.py#L187) `run_tool()` | Runs the tool Claude asked for | `get_stock_price` / `get_news` / `assess_suitability` (tool) |
| 8b | [app.py:199](app.py#L199) → [tools.py:133](tools.py#L133) `TOOLS[name]` | Looks up the function by name: [`get_stock_price`](tools.py#L77), [`get_news`](tools.py#L86) or [`assess_suitability`](tools.py#L95) | — |
| 8c | [app.py:203](app.py#L203) `record_exception` | If the tool fails (`tool_failure`, [tools.py:89](tools.py#L89)), marks the span **red** | span with error |
| 8d | [app.py:222](app.py#L222) and [228](app.py#L228) `messages.append` | Adds Claude's request and the tool result to the conversation, then back to step 7 | — |
| 9 | [app.py:255](app.py#L255) → [app.py:166](app.py#L166) `output_guardrail()` | Compliance check on the final answer: if it promises returns ([`FORBIDDEN_PHRASES`](app.py#L122)), it is replaced | `guardrail.output_compliance` |
| | [app.py:256](app.py#L256) | Stores the final answer on the root span | — |

### The A2A hop: [tools.py:95](tools.py#L95) `assess_suitability()`

| # | Where | What it does | Span in Dynatrace |
|---|---|---|---|
| 10 | [tools.py:114](tools.py#L114) | Builds the A2A message. The `contextId` is the advisor's session ID, so both agents share the session | — |
| 11 | [tools.py:121](tools.py#L121) `requests.post()` | Calls the risk agent. The instrumentation adds `traceparent` | `POST` (http client) |

### The risk agent: [risk_agent.py](risk_agent.py) (another process, port 8001)

| # | Where | What it does | Span in Dynatrace |
|---|---|---|---|
| 12 | [risk_agent.py:24](risk_agent.py#L24) `setup_tracing()` | Same instrumentation as the advisor, with its own service name | — |
| 13 | [risk_agent.py:46](risk_agent.py#L46) `instrument_app()` | The HTTP server **reads `traceparent`** and continues the same trace | `POST /a2a` (http server) |
| 14 | [risk_agent.py:143](risk_agent.py#L143) `a2a()` | Unpacks the JSON-RPC `message/send` and reuses the `contextId` as the session ([line 155](risk_agent.py#L155)) | — |
| 15 | [risk_agent.py:123](risk_agent.py#L123) `assess()` | Opens the sub-agent span with `gen_ai.agent.name = risk_agent` | `risk_agent.assess` (agent) |
| 16 | [risk_agent.py:108](risk_agent.py#L108) `client.messages.create()` | Sends Claude the **investment policy** ([`SYSTEM_PROMPT`](risk_agent.py#L49)) and the request | `messages.create` (llm) |
| 17 | [risk_agent.py:85](risk_agent.py#L85) `run_tool()` → [risk_tools.py](risk_tools.py) | [`get_client_profile`](risk_tools.py#L79) (data in [`CLIENTS`](risk_tools.py#L10)) and [`get_portfolio`](risk_tools.py#L89) (data in [`PORTFOLIOS`](risk_tools.py#L32)) | `get_client_profile` / `get_portfolio` (tool) |
| 18 | [risk_agent.py:156](risk_agent.py#L156) | Returns the verdict as an A2A message | — |

### Shutdown and export

| # | Where | What it does |
|---|---|---|
| 19 | [app.py:297](app.py#L297) `provider.shutdown()` | Flushes the advisor's remaining spans. The risk agent exports in the background while it runs |
| 20 | [otel-collector-config.yaml](otel-collector-config.yaml) | Receives on `:4318`, cleans up and completes attributes, derives token and latency metrics, and sends everything to Dynatrace with the token |

---

## 4. Where the risk agent's decision comes from

The verdict is not made up by the LLM. It combines three things:

```
Rules (risk agent system prompt) ─┐
Client data (risk_tools.py) ──────┼─► risk agent LLM ─► VERDICT ─► advisor LLM ─► answer
                                  │                                   ▲
Price + news (tools.py) ──────────┴───────────────────────────────────┘
```

1. **Rules:** the bank's investment policy, written in natural language in [risk_agent.py:49](risk_agent.py#L49). The LLM interprets and applies them; there is no `if` deciding.
2. **Data:** the client's profile ([`CLIENTS`](risk_tools.py#L10)) and current portfolio ([`PORTFOLIOS`](risk_tools.py#L32)).
3. **Reasoning:** Claude applies the rules to the data. Example: C-102 holds 12,500 of 50,000 in technology = 25%, which is their limit, so buying more MSFT is NOT SUITABLE.

The advisor is told to **respect the verdict** ([app.py:36](app.py#L36)). In Dynatrace you can audit every step: what each tool returned, what the risk agent decided, and what the advisor answered.

---

## 5. In short

| File | Role |
|---|---|
| [app.py](app.py) | **Advisor agent**: prompts, loop, guardrails, orchestration |
| [tools.py](tools.py) | **Advisor tools**, including the A2A call to the risk agent |
| [risk_agent.py](risk_agent.py) | **Risk agent**: A2A server, investment policy, its own loop |
| [risk_tools.py](risk_tools.py) | **Risk agent tools**: client profiles and portfolios |
| [telemetry.py](telemetry.py) | **Instrumentation**: configured once per service; creates LLM and HTTP spans automatically |
| [otel-collector-config.yaml](otel-collector-config.yaml) | **The middleman**: transforms the data and forwards it to Dynatrace |

Two kinds of spans live in a trace:
- **Automatic:** `messages.create` (OpenInference) and the HTTP `POST` / `POST /a2a` spans (OTel HTTP instrumentation).
- **Manual:** agents, guardrails and tools, created by the code with `tracer.start_as_current_span()`.

> Line numbers match the code as of 2026-12-17. They may shift if you edit the files.
