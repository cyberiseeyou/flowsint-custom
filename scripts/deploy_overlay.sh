#!/usr/bin/env bash
# Deploy Flowsint from ONE canonical source tree (docs/overlay.md).
#
# Canonical sources copied, preserving layout:
#   flowsint-api/ flowsint-app/ flowsint-core/ flowsint-enrichers/
#   flowsint-types/ enrichers/ scrapers/
#
# docker/patches/ (including collections/) is a DEPRECATED mirror
# and is never deployed from.  enrichers/ and scrapers/ keep their
# own layout; they are never copied over the packages (the
# flowsint-enrichers package copy is canonical where both exist).
#
# After copying, paths listed in
# docker/patches/collections-deletions.txt are removed from the
# target so stale upstream modules do not reappear.
#
# Usage:
#   scripts/deploy_overlay.sh --dry-run [--target DIR]
#   scripts/deploy_overlay.sh --target DIR [--manifest FILE]
#   scripts/deploy_overlay.sh --check-drift
#
# Options:
#   --dry-run       print the plan and manifest; write nothing
#                   (except an explicitly requested --manifest)
#   --target DIR    checkout/directory to deploy into (required
#                   for a real deploy; must not be the source)
#   --source DIR    canonical source root (default: repo root)
#   --manifest FILE write "sha256  path" lines for every file
#                   that would be / was deployed ("-" = stdout)
#   --check-drift   run scripts/check_overlay_drift.py and exit
#   -h, --help      this help
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="$(cd "$SCRIPT_DIR/.." && pwd)"
TARGET=""
MANIFEST=""
DRY_RUN=0
CHECK_DRIFT=0

CANONICAL_DIRS=(
  flowsint-api
  flowsint-app
  flowsint-core
  flowsint-enrichers
  flowsint-types
  enrichers
  scrapers
)

usage() {
  sed -n '2,32p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --check-drift) CHECK_DRIFT=1; shift ;;
    --target) TARGET="${2:?--target needs a directory}"; shift 2 ;;
    --source) SOURCE="$(cd "${2:?--source needs a directory}" && pwd)"; shift 2 ;;
    --manifest) MANIFEST="${2:?--manifest needs a file}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ "$CHECK_DRIFT" -eq 1 ]; then
  exec python3 "$SOURCE/scripts/check_overlay_drift.py" --root "$SOURCE"
fi

for dir in "${CANONICAL_DIRS[@]}"; do
  if [ ! -d "$SOURCE/$dir" ]; then
    echo "canonical source missing: $SOURCE/$dir" >&2
    exit 1
  fi
done

# List deployable files: no caches, venvs, node_modules, env
# files, or editor/backup artefacts.
list_files() {
  local dir="$1"
  (cd "$SOURCE" && find "$dir" \
    \( -type d \( -name __pycache__ -o -name node_modules \
       -o -name .venv -o -name .git \) -prune \) \
    -o \( -type f \
       ! -name '.env' ! -name '.env.*' \
       ! -name '*.pyc' ! -name '*.pyo' \
       ! -name '*.bak' ! -name '*.bak-*' ! -name '*~' \
       -print \) | sort)
}

# Deletion list (repo-relative paths, comments/blank lines out).
# Refuse absolute or parent-traversing entries: this file must
# never be able to delete outside the target.
deletions() {
  local file="$SOURCE/docker/patches/collections-deletions.txt"
  [ -f "$file" ] || return 0
  grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' "$file" | while IFS= read -r path; do
    case "$path" in
      /*|*..*)
        echo "refusing unsafe deletion entry: $path" >&2
        exit 1
        ;;
      *) printf '%s\n' "$path" ;;
    esac
  done
}

TOTAL_FILES=0
TOTAL_BYTES=0
MANIFEST_TMP="$(mktemp)"
trap 'rm -f "$MANIFEST_TMP"' EXIT

for dir in "${CANONICAL_DIRS[@]}"; do
  count=0
  while IFS= read -r rel; do
    count=$((count + 1))
    size="$(stat -c %s "$SOURCE/$rel")"
    TOTAL_BYTES=$((TOTAL_BYTES + size))
    hash="$(sha256sum "$SOURCE/$rel" | cut -d' ' -f1)"
    printf '%s  %s\n' "$hash" "$rel" >> "$MANIFEST_TMP"
  done <<EOF
$(list_files "$dir")
EOF
  TOTAL_FILES=$((TOTAL_FILES + count))
  echo "$dir: $count files"
done
echo "total: $TOTAL_FILES files, $TOTAL_BYTES bytes"
echo "source: $SOURCE"

DELETION_LIST="$(deletions)"
DELETION_COUNT="$(printf '%s\n' "$DELETION_LIST" | grep -c . || true)"
echo "deletions (collections-deletions.txt): $DELETION_COUNT paths"

if [ -n "$MANIFEST" ]; then
  if [ "$MANIFEST" = "-" ]; then
    sort -k2 "$MANIFEST_TMP"
  else
    sort -k2 "$MANIFEST_TMP" > "$MANIFEST"
    echo "manifest: $MANIFEST ($(wc -l < "$MANIFEST") entries)"
  fi
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "dry-run: nothing copied, nothing deleted"
  if [ -n "$TARGET" ]; then
    echo "would deploy to: $TARGET"
    present=0
    while IFS= read -r path; do
      [ -n "$path" ] && [ -e "$TARGET/$path" ] && present=$((present + 1))
    done <<EOF
$DELETION_LIST
EOF
    echo "deletion paths present in target: $present"
  fi
  exit 0
fi

if [ -z "$TARGET" ]; then
  echo "refusing to deploy without --target (use --dry-run to preview)" >&2
  exit 2
fi
mkdir -p "$TARGET"
TARGET="$(cd "$TARGET" && pwd)"
if [ "$TARGET" = "$SOURCE" ] || [ "$TARGET" = "/" ]; then
  echo "refusing to deploy onto the source tree itself: $TARGET" >&2
  exit 2
fi

echo "deploying to: $TARGET"
for dir in "${CANONICAL_DIRS[@]}"; do
  while IFS= read -r rel; do
    mkdir -p "$TARGET/$(dirname "$rel")"
    cp -p "$SOURCE/$rel" "$TARGET/$rel"
  done <<EOF
$(list_files "$dir")
EOF
done

removed=0
while IFS= read -r path; do
  if [ -n "$path" ] && [ -f "$TARGET/$path" ]; then
    rm -f "$TARGET/$path"
    removed=$((removed + 1))
  fi
done <<EOF
$DELETION_LIST
EOF
echo "deployed $TOTAL_FILES files; removed $removed stale paths"
echo "verify with: (cd $TARGET && sha256sum -c <manifest>)"
