# Starts the OTel Collector (otelcol-contrib Windows binary, no Docker needed).
# Loads DT_ENDPOINT and DT_API_TOKEN from .env and listens on http://localhost:4318.
# Usage:  .\start-collector.ps1      (Ctrl+C to stop it)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Get-Content .env | Where-Object { $_ -match '^\s*[A-Z_]+\s*=' } | ForEach-Object {
    $k, $v = $_ -split '=', 2
    [Environment]::SetEnvironmentVariable($k.Trim(), $v.Trim(), "Process")
}

if (-not $env:DT_ENDPOINT -or -not $env:DT_API_TOKEN) { throw "DT_ENDPOINT or DT_API_TOKEN missing in .env" }
if ($env:DT_ENDPOINT -match '\.apps\.|/api/v2/otlp') { throw "DT_ENDPOINT must not contain '.apps' or '/api/v2/otlp'" }

# The Collector writes its logs to stderr; in PowerShell 5.1 "Stop" would abort the script.
$ErrorActionPreference = "Continue"
# otelcol-contrib (official OpenTelemetry distribution): includes signal_to_metrics, which creates
# the gen_ai.client.token.usage metric (Token usage and Overall cost tiles in AI Observability).
& .\collector\otelcol-contrib.exe --config otel-collector-config.yaml
