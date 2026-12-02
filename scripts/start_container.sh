#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
DEMO_PYTHON="${DEMO_PYTHON:-$PROJECT_ROOT/.venv/bin/python}"
ROLE="${1:?Usage: bash scripts/start_container.sh student|solver CHALLENGE_ID}"
CHALLENGE_ID="${2:?Specify the challenge ID from python demo.py list}"
case "$ROLE" in
  student|solver) ;;
  *) echo "Role must be student or solver." >&2; exit 2 ;;
esac
cd "$PROJECT_ROOT"
docker image inspect hint-demo:local >/dev/null 2>&1 ||
  docker build -f docker/Dockerfile.demo -t hint-demo:local .

"$DEMO_PYTHON" -B - "$ROLE" "$CHALLENGE_ID" <<'PY'
import json
import sys
from src.demo.runtime import start

session = start(sys.argv[2], role=sys.argv[1])
print(json.dumps(session, indent=2))
print("Use --container or --solver-container with the printed container name.")
print("Stop with: python demo.py stop " + session["id"])
PY
