"""Tools of the ADVISOR AGENT, with FIXED data (mocks).

With fixed data every run is the same, so if something goes wrong it is the
agent's fault, not the API's. Some tools fail or slow down on purpose,
depending on the scenario.

The assess_suitability tool is NOT a local function: it delegates to ANOTHER
agent (risk_agent.py) using the A2A protocol over HTTP.
"""
import os
import time
import uuid

import requests

RISK_AGENT_URL = os.getenv("RISK_AGENT_URL", "http://localhost:8001/a2a")

PRICES = {
    "MSFT": {"price_usd": 410.25, "change_today_pct": -1.8},
    "AAPL": {"price_usd": 232.10, "change_today_pct": 0.6},
    "DT": {"price_usd": 54.80, "change_today_pct": 3.2},
}

NEWS = {
    "MSFT": [
        {"date": "2026-12-15", "source": "Reuters", "headline": "Microsoft announces new Azure regions in Europe"},
        {"date": "2026-12-14", "source": "The Verge", "headline": "Copilot adds agent features for enterprises"},
    ],
    "DT": [
        {"date": "2026-12-15", "source": "Bloomberg", "headline": "Dynatrace beats quarterly revenue expectations"},
    ],
    "AAPL": [],
}

# Definitions sent to Claude: this is how it knows which tools exist and how to call them.
TOOL_DEFINITIONS = [
    {
        "name": "get_stock_price",
        "description": "Returns the current price and today's percentage change of a stock.",
        "input_schema": {
            "type": "object",
            "properties": {"symbol": {"type": "string", "description": "Ticker, for example MSFT"}},
            "required": ["symbol"],
        },
    },
    {
        "name": "get_news",
        "description": "Returns recent news about a company by its ticker.",
        "input_schema": {
            "type": "object",
            "properties": {"symbol": {"type": "string", "description": "Ticker, for example MSFT"}},
            "required": ["symbol"],
        },
    },
    {
        "name": "assess_suitability",
        "description": (
            "Asks the risk agent whether buying an asset is SUITABLE for a client's risk profile "
            "and portfolio. Mandatory before recommending a purchase to a client."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "client_id": {"type": "string", "description": "Client ID, for example C-102"},
                "symbol": {"type": "string", "description": "Ticker the client wants to buy, for example MSFT"},
            },
            "required": ["client_id", "symbol"],
        },
    },
]


class ToolError(Exception):
    pass


def get_stock_price(symbol: str, scenario: str) -> dict:
    if scenario == "slow_tool":
        time.sleep(6)  # Simulates a slow external API.
    symbol = symbol.upper()
    if symbol not in PRICES:
        raise ToolError(f"Unknown ticker: {symbol}")
    return {"symbol": symbol, **PRICES[symbol]}


def get_news(symbol: str, scenario: str) -> dict:
    if scenario == "tool_failure":
        # Simulates an invalid API key for the external news provider.
        raise ToolError("401 Unauthorized: invalid API key for the news provider")
    symbol = symbol.upper()
    news = [] if scenario == "no_news" else NEWS.get(symbol, [])
    return {"symbol": symbol, "news": news}


def assess_suitability(client_id: str, symbol: str, scenario: str) -> dict:
    """Delegates to the risk agent via A2A (JSON-RPC 'message/send' over HTTP).

    Once `requests` is instrumented (telemetry.py, LAB STEP 7), it creates a CLIENT span and adds
    the `traceparent` header, which is why the trace continues inside the other service.
    No change is needed here for that.
    """
    # LAB STEP 7: reuse the conversation's session ID as the A2A contextId
    from opentelemetry.context import get_value

    rpc_request = {
        "jsonrpc": "2.0",
        "id": str(uuid.uuid4()),
        "method": "message/send",
        "params": {
            "message": {
                "role": "user",
                "messageId": str(uuid.uuid4()),
                # A2A contextId = session.id of the conversation (same session in both agents).
                "contextId": get_value("session.id") or str(uuid.uuid4()),
                "parts": [{"kind": "text", "text": f"Assess whether it is suitable for client {client_id} to buy {symbol}."}],
                "metadata": {"scenario": scenario},
            }
        },
    }
    try:
        resp = requests.post(RISK_AGENT_URL, json=rpc_request, timeout=60)
        resp.raise_for_status()
    except requests.RequestException as e:
        raise ToolError(f"Risk agent unavailable: {e}") from e

    body = resp.json()
    if "error" in body:
        raise ToolError(f"Risk agent returned an error: {body['error']}")
    text = " ".join(p.get("text", "") for p in body["result"]["parts"] if p.get("kind") == "text")
    return {"client_id": client_id, "symbol": symbol.upper(), "risk_agent_assessment": text}


TOOLS = {"get_stock_price": get_stock_price, "get_news": get_news, "assess_suitability": assess_suitability}
