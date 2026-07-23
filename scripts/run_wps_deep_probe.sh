#!/usr/bin/env bash
# Run WPS deep UIA probe with the manual-agent conda env (for Claude Bash allowlist).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if [ -f "$(conda info --base 2>/dev/null)/etc/profile.d/conda.sh" ]; then
  # shellcheck source=/dev/null
  source "$(conda info --base)/etc/profile.d/conda.sh"
  conda activate manual-agent
fi
export PYTHONPATH=src
exec python experiments/wps_deep_probe.py "$@"