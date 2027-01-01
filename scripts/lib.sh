# Shared settings and helpers. Source this file, do not run it.
# shellcheck shell=bash

cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

die() { echo "ERROR: $*" >&2; exit 1; }
ok() { echo "ok    $*"; }

require() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null || die "$tool is required. See Requirements in README.md."
  done
}
