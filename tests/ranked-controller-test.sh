#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
python3 tests/ranked_controller_test.py

python3 scripts/generate-ranked-workflow.py --check
