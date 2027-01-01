#!/usr/bin/env bash
# Runs the evaluation gate against the pinned Ollama image and the profile's model.
#
# Usage: scripts/eval.sh local|aws [run_eval options...]
#        MODEL_CACHE_DIR  directory that keeps downloaded models
#
# Exit status: 0 passed, 1 below a threshold, 2 the evaluation could not run.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

# Status 1 is reserved for a model below a threshold, so other errors must not use it.
die() { echo "ERROR: $*" >&2; exit 2; }

profile=${1:-}
[[ $profile == local || $profile == aws ]] || die "Usage: eval.sh local|aws [run_eval options...]"
shift
require_python
require jq
require_docker
init_state_dir

model=$(jq -er --arg profile "$profile" '.[$profile].model' evals/thresholds.json) ||
  die "evals/thresholds.json has no model for $profile"
cache=${MODEL_CACHE_DIR:-$STATE_DIR/models}
mkdir -p "$cache"

# The image alone needs about 9 GiB, so it is pulled before the disk is checked.
image=$(model_server_image)
docker image inspect "$image" >/dev/null 2>&1 || docker pull -q "$image" >&2 || exit 2
if [[ ! -e $cache/manifests-v2/ollama.com/library/${model/://} ]]; then
  needed=2
  [[ $profile == local ]] || needed=6
  free=$(df --output=avail --block-size=1G "$cache" | tail -n 1 | tr -d ' ')
  ((free >= needed)) || die "$model needs $needed GiB of free disk, only $free GiB left"
fi

echo "Starting the model server" >&2
container=$(docker run -d --rm --user "$(id -u):$(id -g)" \
  -e HOME=/tmp -e OLLAMA_MODELS=/models -e OLLAMA_HOST=0.0.0.0:11434 \
  -e OLLAMA_CONTEXT_LENGTH=4096 -e OLLAMA_NUM_PARALLEL=1 -e OLLAMA_KEEP_ALIVE=-1 \
  -e OLLAMA_NO_CLOUD=1 -v "$cache:/models" -p 127.0.0.1::11434 "$image") || exit 2
trap 'docker stop --time 5 "$container" >/dev/null 2>&1 || true' EXIT
for attempt in {1..60}; do
  docker exec "$container" ollama list >/dev/null 2>&1 && break
  ((attempt < 60)) || die "The model server did not start"
  sleep 1
done
echo "Fetching $model" >&2
docker exec "$container" ollama pull "$model" >/dev/null 2>&1 || die "Could not pull $model"
port=$(docker port "$container" 11434/tcp | head -n 1 | sed 's/.*://') ||
  die "The model server has stopped"
"$PYTHON" -m evals.run_eval --profile "$profile" --base-url "http://127.0.0.1:$port" "$@"
