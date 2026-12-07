#!/bin/bash

# Both checks run to completion on failure, so one invocation reports all the
# work that needs doing; the script fails if either one did.
set -uo pipefail

status=0

if [[ "${1:-}" == "--fix" ]]; then
  uv run ruff format bucket/ tests/ || status=1
  uv run ruff check --fix bucket/ tests/ || status=1
else
  uv run ruff format --check bucket/ tests/ || status=1
  uv run ruff check bucket/ tests/ || status=1
fi

exit "${status}"
