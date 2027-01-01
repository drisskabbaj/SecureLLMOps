# SecureLLMOps

A self-hosted LLM service that classifies log excerpts.

The service, `triage-api`, receives a log excerpt and returns a category, a severity and a one-sentence summary.

| Component | Responsibility |
| --- | --- |
| FastAPI and Ollama | Classify log excerpts with a model whose digest is checked before it serves |

## Requirements

Docker, Python 3.13 with `venv`, Git, GNU Make, curl, jq, unzip and xz on Linux x86_64.

**Ubuntu or Debian:** install [Docker Engine](https://docs.docker.com/engine/install/). If your release has no Python 3.13, [uv](https://docs.astral.sh/uv/) can install it with `uv python install 3.13`.

**Windows:** install [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) with the WSL2 backend. Run all commands inside WSL and clone the repository into the WSL file system, not below `/mnt/c`.

## Quick start

Install the pinned versions of kind, kubectl, Helm, Terraform, Trivy and ShellCheck into `~/.local/bin`:

```bash
bash scripts/install-tools.sh
export PATH="$HOME/.local/bin:$PATH"
make test
```

The service answers a log excerpt like this:

```json
{"category":"storage","severity":"high","summary":"Backup job failed because its disk is full."}
```

## Commands

| Command | Effect |
| --- | --- |
| `make test` | Run the service tests with a fake model |

## Limits

- The service has no deployment yet.
- The quality of the answers is not measured yet.
- One shared token identifies all callers.

[MIT license](LICENSE)
