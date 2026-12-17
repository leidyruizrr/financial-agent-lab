"""Checks that the lab environment is ready. Usage:  python check_setup.py"""
import getpass
import os
import re
import shutil
import socket
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ok = True


def check(name: str, passed: bool, hint: str = "") -> None:
    global ok
    ok &= passed
    print(f"  [{'OK' if passed else 'MISSING'}] {name}" + ("" if passed else f"  ->  {hint}"))


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("localhost", port)) == 0


print("Environment variables")
check("ANTHROPIC_API_KEY", os.getenv("ANTHROPIC_API_KEY", "").startswith("sk-ant"), "set the Codespaces secret or .env")
endpoint = os.getenv("DT_ENDPOINT", "")
check("DT_ENDPOINT", endpoint.startswith("https://"), "set the Codespaces secret or .env")
check("DT_ENDPOINT without '.apps' or '/api/v2/otlp'", ".apps." not in endpoint and "/api/v2/otlp" not in endpoint,
      "use https://<tenant>.sprint.dynatracelabs.com")
check("DT_API_TOKEN", os.getenv("DT_API_TOKEN", "").startswith("dt0"), "set the Codespaces secret or .env")

print("Tools")
binary = Path("collector") / ("otelcol-contrib.exe" if os.name == "nt" else "otelcol-contrib")
check(f"Collector binary ({binary})", binary.exists() or shutil.which("otelcol-contrib") is not None,
      "run: bash .devcontainer/setup.sh")

print("Running services (optional at this point)")
print(f"  [{'UP' if port_open(4318) else 'down'}] OTel Collector on :4318")
print(f"  [{'UP' if port_open(8001) else 'down'}] Risk agent on :8001")

raw = os.getenv("LAB_PARTICIPANT") or os.getenv("GITHUB_USER") or getpass.getuser()
participant = re.sub(r"[^a-z0-9-]+", "-", raw.lower()).strip("-")
print(f"\nYour services in Dynatrace will be: financial-agent-{participant} and risk-agent-{participant}")
print("Ready to start!" if ok else "Fix the items marked MISSING before continuing.")
