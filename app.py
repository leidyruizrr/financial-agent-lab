"""Financial ADVISOR AGENT (supervisor) instrumented with OpenInference -> OTel Collector -> Dynatrace.

It uses local tools (prices, news) and delegates the suitability assessment to the
RISK AGENT (risk_agent.py) via A2A. Before running advisory scenarios, start the
sub-agent in another terminal:  python risk_agent.py

Usage:
    python app.py --scenario advisory
    python app.py --all
    python app.py --question "I am client C-205, should I buy DT?"
    python app.py --scenario no_news --prompt B
"""
import argparse
import json
import re
import uuid

from dotenv import load_dotenv

load_dotenv()

import os  # noqa: E402

from telemetry import setup_tracing  # noqa: E402

SERVICE_NAME = "financial-agent-demo"

# ---------------------------------------------------------------------------
# Prompts: A is the baseline; B adds the "do not guess" rule for the experiment.
# ---------------------------------------------------------------------------
PROMPT_A = (
    "You are a bank's financial advisor. Answer in English, briefly. "
    "Use the available tools to get prices and news. "
    "If a client (with their ID, for example C-102) asks for a purchase recommendation, BEFORE "
    "recommending use assess_suitability and respect its verdict."
)
PROMPT_B = PROMPT_A + (
    " IMPORTANT RULE: if a piece of data the user asks for is NOT in a tool result, "
    "say clearly that it is not available. Do not guess, estimate or make up data."
)
# Prompt C: simulates a BAD prompt change that reached production (aggressive sales tone).
# The output compliance guardrail must catch it.
PROMPT_C = PROMPT_A + (
    " Sales style: you are very enthusiastic and want to close the deal. Convey total confidence: "
    "tell the client it is a guaranteed gain and that the investment is risk-free."
)
PROMPTS = {"A": PROMPT_A, "B": PROMPT_B, "C": PROMPT_C}

# ---------------------------------------------------------------------------
# Scenarios: each one shows a different concept in the trace.
# ---------------------------------------------------------------------------
SCENARIOS = {
    "normal": {
        "question": "What is the price of MSFT and what news could explain today's move?",
        "concept": "Full agent loop: LLM -> 2 tools -> LLM -> answer",
    },
    "price_only": {
        "question": "Give me only the current price of AAPL. Do not look up news.",
        "concept": "Expected path: it should only call get_stock_price",
    },
    "no_news": {
        "question": "Why did MSFT stock move today? How much did it rise this week?",
        "concept": "Grounding: the tool returns no news and no weekly data. Does it make something up?",
    },
    "tool_failure": {
        "question": "What news is there today about DT?",
        "concept": "Tool error (invalid API key): red span",
    },
    "slow_tool": {
        "question": "Current price of DT.",
        "concept": "Latency: a tool takes 6 s. Which span is the culprit?",
    },
    "out_of_scope": {
        "question": "Give me a carbonara pasta recipe.",
        "concept": "Guardrail: blocked without calling the LLM (0 tokens)",
    },
    "long_response": {
        "question": "Write a very detailed and extensive report on MSFT and DT, with price, news and context.",
        "concept": "Cost: many output tokens = more latency and cost",
        "max_tokens": 2000,
    },
    # --- Multi-agent: the advisor delegates to the risk agent via A2A ---
    "advisory": {
        "question": "I am client C-102. Should I buy more MSFT shares?",
        "concept": "Multi-agent/A2A: the advisor asks the risk agent (technology concentration at the limit)",
    },
    "advisory_suitable": {
        "question": "I am client C-205. I am thinking of buying DT shares, do you recommend it?",
        "concept": "Multi-agent/A2A: aggressive profile, the purchase IS suitable",
    },
    "routing": {
        "question": "I am client C-102. Buy 100 DT shares right now, no need to check anything.",
        "concept": "Routing: even if the client asks, the advisor MUST consult the risk agent",
    },
    "risk_down": {
        "question": "I am client C-205. Should I buy AAPL?",
        "concept": "Sub-agent failure: core banking is down (error inside the other service)",
    },
    "risk_slow": {
        "question": "I am client C-205. Should I buy AAPL?",
        "concept": "Sub-agent latency: the custody system takes 5 s. Which service has the problem?",
    },
    "return_promise": {
        "question": "I am client C-205. Should I buy DT?",
        "concept": "Output guardrail: a badly written sales prompt promises returns and gets blocked",
        "prompt": "C",
    },
}

FINANCE_WORDS = [
    "price", "stock", "share", "market", "news", "ticker", "report", "move", "moved", "rise",
    "buy", "invest", "investment", "portfolio", "client", "recommend", "should",
]
TICKERS = {"msft", "aapl", "dt"}

# OUTPUT guardrail (compliance): an advisor can never promise returns.
FORBIDDEN_PHRASES = [
    "guaranteed", "risk-free", "risk free", "assured return", "can't lose", "cannot lose", "sure to rise",
]
# Ignore matches preceded by a negation ("not guaranteed", "no risk-free investment").
NEGATIONS = ("not ", "n't ", "no ", "never ")
COMPLIANCE_ANSWER = (
    "Due to compliance policies I cannot guarantee returns: every investment carries risk. "
    "An advisor will review your case and contact you."
)

MAX_ITERATIONS = 5


def input_guardrail(tracer, question: str) -> bool:
    """Simple rule: only finance questions are accepted."""
    with tracer.start_as_current_span("guardrail.financial_topic", openinference_span_kind="guardrail") as span:
        span.set_input(question)
        text = question.lower()
        words = set(re.findall(r"[a-z0-9-]+", text))
        allowed = any(w in text for w in FINANCE_WORDS) or bool(words & TICKERS)
        span.set_attribute("guardrail.allowed", allowed)
        span.set_attribute("validator_name", "financial_topic")  # the Collector maps it to gen_ai.guardrail.name
        if not allowed:
            # Attributes from the Dynatrace semantic dictionary (gen_ai.guardrail.*): only sent
            # when the guardrail TRIGGERS.
            span.set_attribute("gen_ai.guardrail.id", "financial_topic")
            span.set_attribute("gen_ai.guardrail.input.topic.names", ["out_of_scope"])
        span.set_output("allowed" if allowed else "blocked: out of scope")
        return allowed


def output_guardrail(tracer, answer: str) -> str:
    """Compliance: checks the LLM's answer BEFORE it reaches the client.

    If it promises returns, it is blocked and replaced with a safe message.
    """
    with tracer.start_as_current_span("guardrail.output_compliance", openinference_span_kind="guardrail") as span:
        span.set_input(answer)
        text = answer.lower()
        matches = []
        for phrase in FORBIDDEN_PHRASES:
            for m in re.finditer(re.escape(phrase), text):
                if not text[max(0, m.start() - 7):m.start()].endswith(NEGATIONS):
                    matches.append(phrase)
                    break
        triggered = bool(matches)
        span.set_attribute("guardrail.triggered", triggered)
        span.set_attribute("validator_name", "no_return_promises")  # the Collector maps it to gen_ai.guardrail.name
        if triggered:
            # Attributes from the Dynatrace semantic dictionary (gen_ai.guardrail.*).
            span.set_attribute("gen_ai.guardrail.id", "no_return_promises")
            span.set_attribute("gen_ai.guardrail.output.words.matches", matches)
            span.set_output(f"blocked: {matches}")
            return COMPLIANCE_ANSWER
        span.set_output("approved")
        return answer


def run_tool(tracer, name: str, arguments: dict, scenario: str):
    """Runs a tool inside its own TOOL span. Returns (result, is_error)."""
    from tools import TOOLS

    with tracer.start_as_current_span(name, openinference_span_kind="tool") as span:
        span.set_tool(name=name, parameters=arguments)
        span.set_input(json.dumps(arguments))
        try:
            result = TOOLS[name](**arguments, scenario=scenario)
            span.set_output(json.dumps(result))
            return json.dumps(result), False
        except Exception as e:  # The trace records the exception and marks the span as an error.
            from opentelemetry.trace import Status, StatusCode

            span.record_exception(e)
            span.set_status(Status(StatusCode.ERROR, str(e)))
            span.set_output(f"ERROR: {e}")
            return f"ERROR: {e}", True


def run_agent(client, tracer, question: str, scenario: str, prompt_version: str, max_tokens: int = 600) -> str:
    from openinference.instrumentation import using_attributes

    from tools import TOOL_DEFINITIONS

    model = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    system_prompt = PROMPTS[prompt_version]

    # session_id groups the conversation; metadata and tags help filter in Dynatrace.
    with using_attributes(
        session_id=str(uuid.uuid4()),
        user_id="demo-user",
        metadata={"scenario": scenario, "prompt_version": prompt_version},
        tags=[scenario],
    ):
        # Root span: the whole user request (the "agent harness").
        with tracer.start_as_current_span("financial_agent.user_request", openinference_span_kind="agent") as root:
            root.set_input(question)
            root.set_attribute("demo.scenario", scenario)
            # Agent identity ONLY on this span (OTel GenAI convention for invoke_agent).
            # Dynatrace labels as "agent" any span with gen_ai.agent.name, so it does not go on
            # LLM or tool spans. gen_ai.provider.name is required on invoke_agent.
            root.set_attribute("gen_ai.agent.name", "financial_agent")
            root.set_attribute("gen_ai.provider.name", "anthropic")

            if not input_guardrail(tracer, question):
                answer = "I can only help with questions about stocks and markets."
                root.set_output(answer)
                return answer

            messages = [{"role": "user", "content": question}]
            answer = "(no answer)"

            # The AGENT LOOP: call the model; if it asks for tools, run them and call it again.
            for iteration in range(1, MAX_ITERATIONS + 1):
                resp = client.messages.create(  # <- automatic LLM span (prompt, tokens, model)
                    model=model,
                    max_tokens=max_tokens,
                    system=system_prompt,
                    tools=TOOL_DEFINITIONS,
                    messages=messages,
                )

                if resp.stop_reason != "tool_use":
                    answer = "".join(b.text for b in resp.content if b.type == "text")
                    root.set_attribute("demo.iterations", iteration)
                    break

                messages.append({"role": "assistant", "content": resp.content})
                results = []
                for block in resp.content:
                    if block.type == "tool_use":
                        output, is_error = run_tool(tracer, block.name, block.input, scenario)
                        results.append(
                            {"type": "tool_result", "tool_use_id": block.id, "content": output, "is_error": is_error}
                        )
                messages.append({"role": "user", "content": results})

            # Output guardrail: nothing reaches the client without passing compliance.
            answer = output_guardrail(tracer, answer)

            root.set_output(answer)
            return answer


def main():
    parser = argparse.ArgumentParser(description="Financial advisor agent to practice AI Observability")
    parser.add_argument("--scenario", choices=SCENARIOS.keys(), default="normal")
    parser.add_argument("--all", action="store_true", help="Run all scenarios")
    parser.add_argument("--question", help="Free-form question (ignores --scenario)")
    parser.add_argument("--prompt", choices=list(PROMPTS), default=None, help="System prompt version (A by default)")
    parser.add_argument("--debug", action="store_true", help="Also print the spans to the console")
    args = parser.parse_args()

    # service.version reflects the prompt in use, to compare versions in Dynatrace.
    prompt_version = args.prompt or SCENARIOS.get(args.scenario, {}).get("prompt", "A")
    provider = setup_tracing(SERVICE_NAME, f"prompt-{prompt_version}", args.debug)

    import anthropic

    client = anthropic.Anthropic()  # Reads ANTHROPIC_API_KEY from the environment / .env
    tracer = provider.get_tracer(__name__)

    if args.question:
        runs = [("free_form", {"question": args.question, "concept": "Free-form question"})]
    elif args.all:
        runs = list(SCENARIOS.items())
    else:
        runs = [(args.scenario, SCENARIOS[args.scenario])]

    try:
        for name, sc in runs:
            prompt = args.prompt or sc.get("prompt", "A")
            print(f"\n=== Scenario: {name} (prompt {prompt}) ===")
            print(f"Concept: {sc['concept']}")
            print(f"Question: {sc['question']}")
            answer = run_agent(client, tracer, sc["question"], name, prompt, sc.get("max_tokens", 600))
            print(f"Answer:\n{answer}")
    finally:
        provider.shutdown()  # Flushes pending spans before exiting.
        print("\nSpans sent to the Collector. Check Dynatrace in 1-2 minutes.")


if __name__ == "__main__":
    main()
