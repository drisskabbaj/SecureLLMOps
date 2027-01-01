# Shared settings and helpers. Source this file, do not run it.
# shellcheck shell=bash

cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

# Runtime files live outside the repository. On a Windows drive mounted in WSL2,
# every local user could read them.
STATE_DIR=${STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/cloud-devsecops-platform}
PYTHON=${PYTHON:-$PWD/.venv/bin/python}
export PYTHONDONTWRITEBYTECODE=1

die() { echo "ERROR: $*" >&2; exit 1; }
ok() { echo "ok    $*"; }

require() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null || die "$tool is required. See Requirements in README.md."
  done
}

require_docker() {
  require docker
  docker info >/dev/null 2>&1 || die "Docker is not running or not accessible"
}

require_python() {
  command -v "$PYTHON" >/dev/null || die "No Python environment at $PYTHON. Run make venv."
}

init_state_dir() {
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR"
}

model_server_image() {
  jq -r '"docker.io/ollama/ollama:" + .images["ollama/ollama"]' <(sed 1d versions.yml)
}
