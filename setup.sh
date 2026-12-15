#!/usr/bin/env bash
# Canonical Flowsint deploy entrypoint.  Thin wrapper over
# scripts/deploy_overlay.sh -- see docs/overlay.md for the
# canonical-source rules and why docker/patches/ is deprecated.
#
#   ./setup.sh --dry-run            preview + counts (default)
#   ./setup.sh --target /path/to/checkout
#   ./setup.sh --check-drift
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ $# -eq 0 ]; then
  echo "no arguments: running a dry-run preview (nothing is written)"
  echo "deploy for real with: ./setup.sh --target /path/to/checkout"
  exec "$SCRIPT_DIR/scripts/deploy_overlay.sh" --dry-run
fi

exec "$SCRIPT_DIR/scripts/deploy_overlay.sh" "$@"
