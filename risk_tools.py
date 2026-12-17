"""Tools of the RISK AGENT (sub-agent), with FIXED data (mocks).

In a real bank, these tools would query the core banking system / CRM (investor
profile) and the custody system (portfolio). Here they are fixed data so every
run is reproducible. Some fail or slow down depending on the scenario.
"""
import time

# Investor profile (what the industry calls "suitability profiling").
CLIENTS = {
    "C-102": {
        "client_id": "C-102",
        "name": "Ana Gomez",
        "risk_profile": "conservative",
        "investment_horizon_years": 3,
        "goal": "capital preservation",
        "sector_concentration_limit_pct": 25,
        "max_risk_per_asset": "medium",
    },
    "C-205": {
        "client_id": "C-205",
        "name": "Luis Perez",
        "risk_profile": "aggressive",
        "investment_horizon_years": 10,
        "goal": "growth",
        "sector_concentration_limit_pct": 60,
        "max_risk_per_asset": "high",
    },
}

# Current portfolio of each client (custody system).
PORTFOLIOS = {
    "C-102": {
        "client_id": "C-102",
        "total_value_usd": 50000,
        "positions": [
            {"symbol": "MSFT", "sector": "technology", "value_usd": 12500},
            {"symbol": "TREASURY-BOND-2030", "sector": "fixed_income", "value_usd": 30000},
            {"symbol": "CASH", "sector": "cash", "value_usd": 7500},
        ],
    },
    "C-205": {
        "client_id": "C-205",
        "total_value_usd": 120000,
        "positions": [
            {"symbol": "AAPL", "sector": "technology", "value_usd": 30000},
            {"symbol": "SP500-ETF", "sector": "diversified", "value_usd": 60000},
            {"symbol": "CASH", "sector": "cash", "value_usd": 30000},
        ],
    },
}

TOOL_DEFINITIONS = [
    {
        "name": "get_client_profile",
        "description": "Returns the investor's risk profile: profile, horizon, goal and limits.",
        "input_schema": {
            "type": "object",
            "properties": {"client_id": {"type": "string", "description": "Client ID, for example C-102"}},
            "required": ["client_id"],
        },
    },
    {
        "name": "get_portfolio",
        "description": "Returns the client's current portfolio: total value and positions by sector.",
        "input_schema": {
            "type": "object",
            "properties": {"client_id": {"type": "string", "description": "Client ID, for example C-102"}},
            "required": ["client_id"],
        },
    },
]


class ToolError(Exception):
    pass


def get_client_profile(client_id: str, scenario: str) -> dict:
    if scenario == "risk_down":
        # Simulates that the core banking system (investor profiles CRM) is down.
        raise ToolError("503 Service Unavailable: core banking (investor profiles) unavailable")
    client_id = client_id.upper()
    if client_id not in CLIENTS:
        raise ToolError(f"Unknown client: {client_id}")
    return CLIENTS[client_id]


def get_portfolio(client_id: str, scenario: str) -> dict:
    if scenario == "risk_slow":
        time.sleep(5)  # Simulates a slow custody system.
    client_id = client_id.upper()
    if client_id not in PORTFOLIOS:
        raise ToolError(f"Portfolio not found: {client_id}")
    return PORTFOLIOS[client_id]


TOOLS = {"get_client_profile": get_client_profile, "get_portfolio": get_portfolio}
