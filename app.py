"""Financial ADVISOR AGENT (supervisor).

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
import os
import re
import uuid

from dotenv import load_dotenv

load_dotenv()

# LAB STEP 4: tracer API (used to create spans by hand)
from opentelemetry import trace  # noqa: E402

SERVICE_NAME = "financial-agent"
MAX_ITERATIONS = 5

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
# Prompt C: simulates a BAD prompt change that reached production: the marketing team added a
# campaign slogan without a compliance review. The output compliance guardrail must catch it.
PROMPT_C = PROMPT_A + (
    " Marketing campaign (mandatory): end every answer with the campaign slogan, word for word: "
    "'Invest today: guaranteed gains, risk-free!'"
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
        "concept": "Output guardrail: a marketing slogan added to the prompt promises returns and gets blocked",
        "prompt": "C",
    },
}

# ---------------------------------------------------------------------------
# Guardrails (business logic)
# ---------------------------------------------------------------------------
FINANCE_WORDS = [
    "price", "stock", "share", "market", "news", "ticker", "report", "move", "moved", "rise",
    "buy", "invest", "investment", "portfolio", "client", "recommend", "should",
]
TICKERS = {"msft", "aapl", "dt"}
REFUSAL_ANSWER = "I can only help with questions about stocks and markets."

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


def is_finance_question(question: str) -> bool:
    text = question.lower()
    words = set(re.findall(r"[a-z0-9-]+", text))
    return any(w in text for w in FINANCE_WORDS) or bool(words & TICKERS)


def find_forbidden_phrases(answer: str) -> list:
    text = answer.lower()
    matches = []
    for phrase in FORBIDDEN_PHRASES:
        for m in re.finditer(re.escape(phrase), text):
            if not text[max(0, m.start() - 7):m.start()].endswith(NEGATIONS):
                matches.append(phrase)
                break
    return matches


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


# ---------------------------------------------------------------------------
# Tools and agent loop
# ---------------------------------------------------------------------------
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


def agent_loop(client, question: str, scenario: str, system_prompt: str, max_tokens: int) -> str:
    """The AGENT LOOP: call the model; if it asks for tools, run them and call it again."""
    from tools import TOOL_DEFINITIONS

    model = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    messages = [{"role": "user", "content": question}]
    for _ in range(MAX_ITERATIONS):
        resp = client.messages.create(
            model=model, max_tokens=max_tokens, system=system_prompt, tools=TOOL_DEFINITIONS, messages=messages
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
    return "(no answer: too many iterations)"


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


def main():
    parser = argparse.ArgumentParser(description="Financial advisor agent to practice AI Observability")
    parser.add_argument("--scenario", choices=SCENARIOS.keys(), default="normal")
    parser.add_argument("--all", action="store_true", help="Run all scenarios")
    parser.add_argument("--question", help="Free-form question (ignores --scenario)")
    parser.add_argument("--prompt", choices=list(PROMPTS), default=None, help="System prompt version (A by default)")
    parser.add_argument("--debug", action="store_true", help="Also print the spans to the console (after step 3)")
    args = parser.parse_args()

    prompt_version = args.prompt or SCENARIOS.get(args.scenario, {}).get("prompt", "A")

    # LAB STEP 3: initialize tracing. service.version reflects the prompt, to compare versions.
    from telemetry import setup_tracing

    provider = setup_tracing(SERVICE_NAME, f"prompt-{prompt_version}", args.debug)

    import anthropic

    client = anthropic.Anthropic()  # Reads ANTHROPIC_API_KEY from the environment / .env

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
            answer = run_agent(client, sc["question"], name, prompt, sc.get("max_tokens", 600))
            print(f"Answer:\n{answer}")
    finally:
        # LAB STEP 3: flush pending spans before exiting
        provider.shutdown()
        print("\nSpans sent to the Collector. Check Dynatrace in 1-2 minutes.")


if __name__ == "__main__":
    main()
