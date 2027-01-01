# SecureLLMOps

Evaluating and running a self-hosted LLM service.

The service, `triage-api`, receives a log excerpt and returns a category, a severity and a one-sentence summary. A release is blocked when the prompt and the model score below a measured threshold.

| Component | Responsibility |
| --- | --- |
| FastAPI and Ollama | Classify log excerpts with a model whose digest is checked before it serves |
| Evaluation gate | Score the prompt and the model against 40 labeled cases |

## Requirements

Docker, Python 3.13 with `venv`, Git, GNU Make, curl, jq, unzip and xz on Linux x86_64. Plan for 2 CPUs, 4 GB of free memory and 12 GB of free disk space. No GPU is needed.

**Ubuntu or Debian:** install [Docker Engine](https://docs.docker.com/engine/install/). If your release has no Python 3.13, [uv](https://docs.astral.sh/uv/) can install it with `uv python install 3.13`.

**Windows:** install [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) with the WSL2 backend. Run all commands inside WSL and clone the repository into the WSL file system, not below `/mnt/c`.

## Quick start

Install the pinned versions of kind, kubectl, Helm, Terraform, Trivy and ShellCheck into `~/.local/bin`:

```bash
bash scripts/install-tools.sh
export PATH="$HOME/.local/bin:$PATH"
make test
make eval
```

The first `make eval` downloads the model server image and the model and takes a few minutes. The service answers a log excerpt like this:

```json
{"category":"storage","severity":"high","summary":"Backup job failed because its disk is full."}
```

## Commands

| Command | Effect |
| --- | --- |
| `make test` | Run the service and evaluation tests with a fake model |
| `make eval` | Score the current prompt with the local model |

## Model

[Model operations](docs/model-operations.md) has the measured scores.

## Limits

- The service has no deployment yet.
- The 40 evaluation cases are synthetic, and the prompt was improved while looking at them.
- One shared token identifies all callers.

[MIT license](LICENSE)
