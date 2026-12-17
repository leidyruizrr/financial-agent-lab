#!/usr/bin/env bash
# Prepares the Codespace: Python dependencies of the (not yet instrumented) app
# and the OTel Collector binary. Runs once, when the Codespace is created.
set -euo pipefail

echo ">> Installing the app's Python dependencies"
pip install --no-cache-dir --quiet -r requirements.txt

OTELCOL_VERSION="0.167.0"
if [ ! -x collector/otelcol-contrib ]; then
  case "$(uname -m)" in
    x86_64) ARCH=amd64 ;;
    aarch64 | arm64) ARCH=arm64 ;;
    *) echo "Unsupported architecture: $(uname -m)"; exit 1 ;;
  esac
  FILE="otelcol-contrib_${OTELCOL_VERSION}_linux_${ARCH}.tar.gz"
  BASE="https://github.com/open-telemetry/opentelemetry-collector-releases/releases/download/v${OTELCOL_VERSION}"
  TMP="$(mktemp -d)"

  echo ">> Downloading the OTel Collector (otelcol-contrib ${OTELCOL_VERSION})"
  curl -fsSL -o "${TMP}/${FILE}" "${BASE}/${FILE}"
  curl -fsSL -o "${TMP}/${FILE}.sha256" "${BASE}/${FILE}.sha256"

  echo ">> Verifying the checksum"
  (cd "${TMP}" && echo "$(cut -d' ' -f1 "${FILE}.sha256")  ${FILE}" | sha256sum -c -)

  mkdir -p collector
  tar -xzf "${TMP}/${FILE}" -C collector otelcol-contrib
  rm -rf "${TMP}"
fi

chmod +x start-collector.sh
echo ">> Setup complete. Open LAB.md to start."
