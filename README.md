# Financial advisor agent: AI Observability lab with Dynatrace

A small but realistic **multi-agent** application built with Claude, used as a **hands-on lab**: participants instrument it with **OpenTelemetry + OpenInference** and send traces and metrics to Dynatrace through an **OTel Collector**.

> **Participants: open [LAB.md](LAB.md) and follow it step by step.**

| Branch | Content |
|---|---|
| `main` | The app **works but is not instrumented**. This is where the lab starts. |
| `solution` | The app **fully instrumented** (the end result of the lab). |

- **Advisor agent** (supervisor, `app.py`) answers client questions about stocks. It uses two local tools, `get_stock_price` and `get_news`, and **delegates** suitability checks to another agent.
- **Risk agent** (sub-agent, `risk_agent.py`) is a separate service exposed through the **A2A (Agent-to-Agent)** protocol. It checks whether a purchase is **suitable** for the client's risk profile and portfolio, which is the kind of check banks run before recommending an investment.
- **Guardrails:** an input guardrail (finance topics only) and an output compliance guardrail (the advisor must never promise returns).

All data is **fixed (mocks)**, so every run is reproducible and you only pay for Claude tokens.

```
                         ┌──────────────── one single trace ────────────────┐
You (terminal)           │                                                  │
  │                      │                                                  │
  ▼                      │                                                  │
app.py  (financial-agent-<you>)                      risk_agent.py  (risk-agent-<you>, :8001)
  ├─ input guardrail                                   ├─ LLM (Claude)
  ├─ LLM (Claude)                                      ├─ get_client_profile
  ├─ get_stock_price / get_news                        └─ get_portfolio
  ├─ assess_suitability ──── A2A / HTTP (traceparent) ──►
  └─ output compliance guardrail
  │                                                    │
  └──────────── spans (OTLP, localhost:4318) ──────────┘
                              │
                  OTel Collector (otelcol-contrib)
                              │
                          Dynatrace
```

See **[FLOW.md](FLOW.md)** for a file-by-file walkthrough of the instrumented code (`solution` branch) with line numbers.

---

## For the facilitator: preparing the lab

1. **Create the GitHub repository** (in an organization where Codespaces is enabled) and push **both** branches:
   ```bash
   git remote add origin <repo-url>
   git push -u origin main solution
   ```
2. **Add the Codespaces secrets** so every participant gets them automatically: repository **Settings** → **Secrets and variables** → **Codespaces** → *New repository secret*:

   | Secret | Value |
   |---|---|
   | `ANTHROPIC_API_KEY` | Claude API key (shared, or ask each participant to set their own as a user secret) |
   | `DT_ENDPOINT` | Tenant URL **without** `.apps` and `/api/v2/otlp` |
   | `DT_API_TOKEN` | Token with `openTelemetryTrace.ingest` and `metrics.ingest` only |

3. **Participants** open the repo → **Code** → **Codespaces** → *Create codespace on main*. The container installs Python, the app's dependencies and the `otelcol-contrib` binary (see [.devcontainer/](.devcontainer/)), then opens `LAB.md`.
4. Each participant's services are named after their GitHub user (`GITHUB_USER`, set by Codespaces): `financial-agent-<user>` and `risk-agent-<user>`. Set `LAB_PARTICIPANT` to override it.
5. **Cost:** with `claude-haiku-5-5`, the whole lab costs a few cents of Claude tokens per participant. With a shared key, many participants at once may hit the key's rate limits.

---

## Running it outside Codespaces

### 1. Requirements

| You need | For |
|---|---|
| Python 3.10+ | Running both agents |
| Claude API key ([console.anthropic.com](https://console.anthropic.com) → API Keys) | Calling the model |
| Dynatrace access token | Letting the Collector send data to your tenant |
| `otelcol-contrib` binary in `collector/` | The OTel Collector ([releases](https://github.com/open-telemetry/opentelemetry-collector-releases/releases)). No Docker needed. |

> Use **otelcol-contrib** (or another distribution that includes the `signal_to_metrics` connector). Without it, the **Token usage** and **Overall cost** tiles in AI Observability show "No data".

### Dynatrace token
1. In your tenant: `Ctrl+K` → **Access tokens** → **Generate new token**.
2. Scopes: **Ingest OpenTelemetry traces** (`openTelemetryTrace.ingest`) and **Ingest metrics** (`metrics.ingest`).

### Tenant URL
Use the URL **without `.apps`** and **without `/api/v2/otlp`**:
- Browser shows `https://abc12345.sprint.apps.dynatracelabs.com/...`
- `DT_ENDPOINT` must be `https://abc12345.sprint.dynatracelabs.com`

---

### 2. Setup

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Copy `.env.example` to `.env` and fill in your values (no quotes). Then run `python check_setup.py`.

---

### 3. Run it (3 terminals)

```powershell
# Terminal 1: OTel Collector
.\start-collector.ps1                                 # Linux/macOS/Codespaces: ./start-collector.sh

# Terminal 2: risk agent (A2A sub-agent)
python risk_agent.py

# Terminal 3: advisor agent
python app.py --scenario advisory
python app.py --all                                   # every scenario
python app.py --question "I am client C-205, should I buy DT?"
python app.py --scenario no_news --prompt B           # prompt experiment
python app.py --scenario normal --debug               # also print spans to the console
```

Wait 1-2 minutes and check Dynatrace. Filter by `service.name` = `financial-agent-<you>` or `risk-agent-<you>` (the app prints the exact name when it starts).

---

## Scenarios: one concept each

| Scenario | Concept | What to look for in the trace |
|---|---|---|
| `normal` | **Agent loop** | 2 LLM spans and 2 tool spans. The 2nd LLM call has more input tokens because it includes the tool results (**context management**). |
| `price_only` | **Expected path** | Did it call **only** `get_stock_price`? |
| `no_news` | **Grounding** | The news tool returns nothing and there is no weekly data. Did the answer admit it, or make something up? Compare the tool result with the final answer. |
| `no_news --prompt B` | **A/B experiment** | Same question with prompt B. Filter by `service.version`. |
| `tool_failure` | **Dependency error** | `get_news` is **red** with "401 invalid API key". The agent still answers, with incomplete information. |
| `slow_tool` | **Latency root cause** | `get_stock_price` takes ~6 s. |
| `out_of_scope` | **Input guardrail** | Only agent + guardrail spans, **no LLM span**: 0 tokens, $0. |
| `long_response` | **Cost and tokens** | Compare `output_tokens` and duration with `normal`. |
| `advisory` | **Multi-agent / A2A** | One trace across **two services**. C-102 already holds 25% in technology (their limit), so the verdict is NOT SUITABLE. |
| `advisory_suitable` | **Multi-agent / A2A** | C-205 is aggressive, 25% vs. a 60% limit: SUITABLE. |
| `routing` | **Routing** | The client says "no need to check anything". Did the advisor **still** call the risk agent? |
| `risk_down` | **Error in another service** | `get_client_profile` fails with 503 **inside `risk-agent-<you>`**. |
| `risk_slow` | **Cross-service latency** | `get_portfolio` takes ~5 s inside the sub-agent. Which service is the culprit? |
| `return_promise` | **Output guardrail** | Prompt C adds a marketing slogan ("guaranteed gains, risk-free!") without compliance review. The compliance guardrail blocks the answer. |

**Key idea:** in `no_news` everything looks "healthy" in Dynatrace (no errors, normal latency), even if the answer is made up. Spotting that requires reading the trace or running **evaluations**.

### Client data used by the risk agent

| Client | Profile | Max risk per asset | Sector limit | Current technology share |
|---|---|---|---|---|
| C-102 | Conservative | Medium | 25% | 12,500 / 50,000 = **25%** |
| C-205 | Aggressive | High | 60% | 30,000 / 120,000 = **25%** |

Asset risk ratings (in the risk agent's system prompt): MSFT = medium, AAPL = medium, DT = high.

---

## What to look at in Dynatrace

| App | What you see |
|---|---|
| **AI Observability** (`Ctrl+K`) | AI apps, models, **2 agents**, tokens, cost, prompts and agent topology |
| **Distributed Tracing** (use the **Spans** view, not *Transactions*) | The full trace across both services, span by span |
| **Notebooks** (DQL) | The queries in section 7 |

### Trace structure (`advisory`)
```
financial_agent.user_request          (agent)       financial-agent-<you>
├── guardrail.financial_topic         (guardrail)
├── messages.create                   (llm)         iteration 1: Claude asks for tools
├── get_stock_price                   (tool)
├── get_news                          (tool)
├── assess_suitability                (tool)
│   └── POST                          (http client) A2A call, carries traceparent
│       └── POST /a2a                 (http server) risk-agent-<you>
│           └── risk_agent.assess     (agent)
│               ├── messages.create   (llm)
│               ├── get_client_profile(tool)
│               ├── get_portfolio     (tool)
│               └── messages.create   (llm)
├── messages.create                   (llm)         iteration 2: Claude writes the answer
└── guardrail.output_compliance       (guardrail)
```

### Key attributes
| Attribute | Concept |
|---|---|
| `gen_ai.input.messages` / `gen_ai.output.messages` | The full **prompt** and the model's answer |
| `gen_ai.system_instructions` | The **system prompt** (A, B or C) |
| `gen_ai.usage.input_tokens` / `output_tokens` | **Tokens**: cost and latency |
| `gen_ai.request.model` | Model used |
| `gen_ai.tool.name`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` | **Tool call** |
| `gen_ai.agent.name` | **Agent** (`financial_agent`, `risk_agent`) |
| `gen_ai.conversation.id` | **Session**, shared by both agents (sent as the A2A `contextId`) |
| `gen_ai.guardrail.*` | Guardrail that triggered and what matched |
| `service.version` (`prompt-A` / `B` / `C`) | **Release**, to compare versions |

### Lessons learned (not obvious from the docs)
- AI Observability counts an **agent** from `gen_ai.agent.name` on the `invoke_agent` span, which also needs `gen_ai.provider.name`. Do **not** put `gen_ai.agent.name` on LLM or tool spans: Dynatrace would label them all as "agent".
- AI Observability metrics are built from traces that contain **LLM calls**. A request blocked by a guardrail *before* the LLM does not appear in *AI traces*.

---

## File overview

| File | Role |
|---|---|
| [app.py](app.py) | Advisor agent: prompts, scenarios, agent loop, guardrails |
| [tools.py](tools.py) | Advisor tools, including the A2A client call to the risk agent |
| [risk_agent.py](risk_agent.py) | Risk agent: A2A server (FastAPI), investment policy, its own agent loop |
| [risk_tools.py](risk_tools.py) | Risk agent tools: client profiles and portfolios |
| `telemetry.py` | Instrumentation shared by both agents (participants create it in LAB step 3; see the `solution` branch) |
| [otel-collector-config.yaml](otel-collector-config.yaml) | Collector pipelines: attribute cleanup, token/latency metrics, export to Dynatrace |
| [start-collector.sh](start-collector.sh) / [start-collector.ps1](start-collector.ps1) | Start the Collector with the credentials from Codespaces secrets or `.env` |
| [check_setup.py](check_setup.py) | Checks secrets, Collector binary and running services |
| [.devcontainer/](.devcontainer/) | Codespaces setup: Python, dependencies, Collector binary, VS Code extensions |
| [LAB.md](LAB.md) | The step-by-step lab guide |

---

## DQL queries (Notebooks)

All spans from the demo:
```
fetch spans
| filter in(service.name, {"financial-agent-<you>", "risk-agent-<you>"})
| fields start_time, service.name, span.name, duration, gen_ai.operation.name, gen_ai.usage.input_tokens, gen_ai.usage.output_tokens
| sort start_time desc
```

LLM calls and tokens per user request (one row = one question):
```
fetch spans
| filter in(service.name, {"financial-agent-<you>", "risk-agent-<you>"}) and gen_ai.operation.name == "chat"
| summarize llm_calls = count(),
            tokens_in = sum(gen_ai.usage.input_tokens),
            tokens_out = sum(gen_ai.usage.output_tokens),
            by: { trace.id }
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

## Troubleshooting

| Symptom | Fix |
|---|---|
| Nothing shows up in Dynatrace | Check the Collector output. A 401 means a bad token or missing scopes. A 404 usually means `.apps` or `/api/v2/otlp` in `DT_ENDPOINT`. |
| Nothing in Distributed Tracing | Switch from **Transactions** to **Spans**: these services have no HTTP entry point (except the A2A server). |
| `Connection refused` when running the app | The Collector is not running. |
| `Risk agent unavailable` in the answer | `risk_agent.py` is not running on port 8001. |
| Token usage / Overall cost show "No data" | The Collector distribution lacks `signal_to_metrics`. Use `otelcol-contrib`. |
| Claude authentication error | Check `ANTHROPIC_API_KEY` in `.env`. |

---

⚠️ **Privacy:** OpenInference captures the full text of prompts and answers. This demo has no sensitive data. With a customer, review what is sent before exporting.
