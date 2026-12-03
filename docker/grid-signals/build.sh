#!/usr/bin/env bash
# Build derhost-base:local (if missing) and the grid-signals
# image, stamping the agent checkout's revision into
# org.opencontainers.image.revision. Shared build logic lives in
# docker/lib/build-agent.sh; this file supplies only what differs per agent.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." >/dev/null 2>&1 && pwd)"
LIB_DIR="${REPO_ROOT}/docker/lib"

# shellcheck source=../lib/build-agent.sh
source "${LIB_DIR}/build-agent.sh"

main() {
  build_agent_image "grid-signals" grid_signals_agent price_signal co2_signal
}

main "$@"
