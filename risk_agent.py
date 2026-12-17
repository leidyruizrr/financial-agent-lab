"""RISK AGENT (sub-agent): decides whether an investment is SUITABLE for a client.

It is a separate service (another process, another port) that exposes the A2A
(Agent-to-Agent) protocol. The advisor agent (app.py) calls it as if it were a tool.

A2A endpoints (minimal implementation of the protocol):
    GET  /.well-known/agent-card.json   -> the agent's "card": who it is and what it can do
    POST /a2a                           -> JSON-RPC 2.0, method "message/send"

Usage:
    python risk_agent.py            (listens on http://localhost:8001)
"""
import json
import os
import uuid

from dotenv import load_dotenv

load_dotenv()

# LAB STEP 3: initialize tracing BEFORE creating the Claude client and the web app
from telemetry import setup_tracing  # noqa: E402

setup_tracing("risk-agent", "v1")

import anthropic  # noqa: E402
from fastapi import FastAPI  # noqa: E402

# LAB STEP 7: tracer API, session attributes and HTTP server instrumentation
from openinference.instrumentation import using_attributes  # noqa: E402
from opentelemetry import trace  # noqa: E402
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # noqa: E402
from opentelemetry.trace import Status, StatusCode  # noqa: E402

from risk_tools import TOOL_DEFINITIONS, TOOLS  # noqa: E402

PORT = int(os.getenv("RISK_AGENT_PORT", "8001"))
MAX_ITERATIONS = 5

client = anthropic.Anthropic()
app = FastAPI(title="Risk and suitability agent")

# LAB STEP 7: every incoming request creates a SERVER span and READS the `traceparent` header,
# so this service continues the SAME trace as the advisor agent.
# exclude_spans removes the internal ASGI spans ("http receive/send") that only add noise.
FastAPIInstrumentor.instrument_app(app, exclude_spans=["receive", "send"])

# The bank's investment policy: the agent's "knowledge" lives in its system prompt.
SYSTEM_PROMPT = """You are a bank's risk and suitability agent.
Your only task is to decide whether a transaction is SUITABLE for the client's profile.
ALWAYS use the get_client_profile and get_portfolio tools; do not assume data.

Investment policy:
- Risk rating per asset: MSFT = medium (technology), AAPL = medium (technology),
  DT = high (technology).
- An asset whose risk is higher than the client's "max_risk_per_asset" is NOT suitable.
- Compute the current sector concentration (sector value / total portfolio value).
  If it is already at or above the limit, buying more of that sector is NOT suitable.
- If you cannot get the client's data, answer that suitability CANNOT be assessed.

Answer in English, in at most 4 lines, with this format:
VERDICT: SUITABLE | NOT SUITABLE | NOT ASSESSABLE
REASON: <short explanation with the numbers used>"""

AGENT_CARD = {
    "name": "risk_agent",
    "description": "Assesses whether an investment is suitable for a client's risk profile and portfolio.",
    "url": f"http://localhost:{PORT}/a2a",
    "version": "1.0.0",
    "protocolVersion": "0.3.0",
    "capabilities": {"streaming": False},
    "defaultInputModes": ["text"],
    "defaultOutputModes": ["text"],
    "skills": [
        {
            "id": "assess_suitability",
            "name": "Assess suitability",
            "description": "Given a client and an asset, says whether buying it is suitable and why.",
            "examples": ["Assess whether it is suitable for client C-102 to buy MSFT."],
        }
    ],
}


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


def agent_loop(request_text: str, scenario: str) -> str:
    """The sub-agent's agent loop (same pattern as the advisor: LLM -> tools -> LLM)."""
    model = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    messages = [{"role": "user", "content": request_text}]
    for _ in range(MAX_ITERATIONS):
        resp = client.messages.create(
            model=model, max_tokens=400, system=SYSTEM_PROMPT, tools=TOOL_DEFINITIONS, messages=messages
        )
        if resp.stop_reason != "tool_use":
            return "".join(b.text for b in resp.content if b.type == "text")
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for block in resp.content:
            if block.type == "tool_use":
                output, is_error = run_tool(block.name, block.input, scenario)
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": output, "is_error": is_error})
        messages.append({"role": "user", "content": results})
    return "VERDICT: NOT ASSESSABLE\nREASON: the agent did not reach a conclusion."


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


@app.get("/.well-known/agent-card.json")
def agent_card():
    return AGENT_CARD


@app.post("/a2a")
def a2a(rpc_request: dict):
    """JSON-RPC 2.0 'message/send': receives a message from the advisor agent and returns the verdict."""
    rpc_id = rpc_request.get("id")
    if rpc_request.get("method") != "message/send":
        return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": "Method not supported"}}

    message = rpc_request["params"]["message"]
    request_text = " ".join(p.get("text", "") for p in message.get("parts", []) if p.get("kind") == "text")
    context_id = message.get("contextId") or str(uuid.uuid4())
    scenario = (message.get("metadata") or {}).get("scenario", "normal")

    # LAB STEP 7: the A2A contextId is the advisor's session ID, so both agents share the session
    with using_attributes(session_id=context_id, metadata={"scenario": scenario}, tags=[scenario]):
        verdict = assess(request_text, scenario)

    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "result": {
            "kind": "message",
            "role": "agent",
            "messageId": str(uuid.uuid4()),
            "contextId": context_id,
            "parts": [{"kind": "text", "text": verdict}],
        },
    }


if __name__ == "__main__":
    import uvicorn

    print(f"Risk agent listening on http://localhost:{PORT}  (agent card: /.well-known/agent-card.json)")
    uvicorn.run(app, host="0.0.0.0", port=PORT)
