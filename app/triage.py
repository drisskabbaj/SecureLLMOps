# The API and the evaluation gate both use this module, so the gate measures the
# same prompt, parsing and retry that run in the cluster.
import hashlib
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

DEFAULT_PROMPT_PATH = Path(__file__).parent / "prompts" / "triage.txt"

# One token covers at least one byte, so this many bytes plus the prompt and the
# generated tokens always fit in the context window without silent truncation.
MAX_EXCERPT_BYTES = 2500
MAX_OUTPUT_TOKENS = 160
MAX_ATTEMPTS = 2
SEED = 42

DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
PROMPT_VERSION_PATTERN = re.compile(r"version: (\d+\.\d+\.\d+)")

CORRECTION = (
    "The previous reply was not valid. Reply again with only the JSON object and "
    "keep the summary under 20 words."
)


class Category(StrEnum):
    NETWORK = "network"
    STORAGE = "storage"
    MEMORY = "memory"
    AUTHENTICATION = "authentication"
    CONFIGURATION = "configuration"
    UNKNOWN = "unknown"


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class TriageResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Category
    severity: Severity
    summary: str = Field(min_length=1, max_length=400)

    @field_validator("summary")
    @classmethod
    def single_line(cls, value: str) -> str:
        value = value.strip()
        if not value or "\n" in value or "\r" in value:
            raise ValueError("summary must be one non-empty line")
        return value


# Written out by hand because length limits in the generated schema would be
# compiled into the sampling grammar, which is slow. Pydantic enforces them.
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": [item.value for item in Category]},
        "severity": {"type": "string", "enum": [item.value for item in Severity]},
        "summary": {"type": "string"},
    },
    "required": ["category", "severity", "summary"],
    "additionalProperties": False,
}


class ModelError(Exception):
    pass


class ModelTimeout(ModelError):
    pass


class InvalidModelOutput(Exception):
    """The output was still invalid after the retry. Carries no model text."""

    def __init__(self, input_tokens: int, output_tokens: int, attempts: int):
        super().__init__("model output did not match the schema")
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.attempts = attempts


@dataclass(frozen=True)
class ModelIdentity:
    name: str
    digest: str


@dataclass(frozen=True)
class ModelReply:
    content: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class TriageOutcome:
    result: TriageResult
    input_tokens: int
    output_tokens: int
    attempts: int


class ModelClient(Protocol):
    async def chat(self, messages: list[dict[str, str]]) -> ModelReply: ...

    async def identity(self) -> ModelIdentity: ...


@dataclass(frozen=True)
class Prompt:
    version: str
    system: str

    @classmethod
    def load(cls, path: Path = DEFAULT_PROMPT_PATH) -> Self:
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        header, _, body = text.partition("\n")
        match = PROMPT_VERSION_PATTERN.fullmatch(header.strip())
        if match is None or not body.strip():
            raise ValueError("prompt file must start with 'version: X.Y.Z' followed by the prompt")
        # The content hash exposes an edit that forgot to raise the version.
        content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        return cls(version=f"{match.group(1)}-{content_hash}", system=body.strip())

    def messages(self, excerpt: str) -> list[dict[str, str]]:
        # The excerpt must not be able to close its own delimiter.
        contained = re.sub(r"</?\s*log_excerpt\s*>", "[tag removed]", excerpt, flags=re.IGNORECASE)
        return [
            {"role": "system", "content": self.system},
            {"role": "user", "content": f"<log_excerpt>\n{contained}\n</log_excerpt>"},
        ]


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        context_length: int,
        inference_timeout: float,
        check_timeout: float = 2.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.model = model
        self.context_length = context_length
        self.inference_timeout = inference_timeout
        self.check_timeout = check_timeout
        self.http = httpx.AsyncClient(base_url=base_url, transport=transport, trust_env=False)

    async def close(self) -> None:
        await self.http.aclose()

    async def chat(self, messages: list[dict[str, str]]) -> ModelReply:
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "format": OUTPUT_SCHEMA,
            "options": {
                "temperature": 0,
                "seed": SEED,
                "num_predict": MAX_OUTPUT_TOKENS,
                # A different value than the server's would force a model reload.
                "num_ctx": self.context_length,
            },
        }
        timeout = httpx.Timeout(self.inference_timeout, connect=self.check_timeout)
        body = await self.request("POST", "/api/chat", timeout, payload)
        try:
            return ModelReply(
                content=str(body["message"]["content"]),
                input_tokens=int(body.get("prompt_eval_count", 0)),
                output_tokens=int(body.get("eval_count", 0)),
            )
        except (KeyError, TypeError, ValueError):
            raise ModelError("unexpected chat response") from None

    async def identity(self) -> ModelIdentity:
        body = await self.request("GET", "/api/tags", httpx.Timeout(self.check_timeout))
        try:
            digests = {str(m["name"]): full_digest(str(m["digest"])) for m in body["models"]}
        except (KeyError, TypeError):
            raise ModelError("unexpected model list") from None
        served = self.model if ":" in self.model else f"{self.model}:latest"
        if served not in digests:
            raise ModelError("the model server does not hold the served model")
        digest = digests[served]
        # The served name is usually an alias. The tag it was created from is
        # stored next to it with the same digest and is the more useful name.
        origin = sorted(name for name, value in digests.items() if value == digest)
        name = next((item for item in origin if item != served), served)
        return ModelIdentity(name=name, digest=digest)

    async def request(
        self, method: str, path: str, timeout: httpx.Timeout, payload: Any = None
    ) -> dict[str, Any]:
        # Failures are reported by type only. Response bodies and exception text
        # could contain parts of the prompt or the log excerpt.
        try:
            response = await self.http.request(method, path, json=payload, timeout=timeout)
            response.raise_for_status()
            body = response.json()
        except httpx.TimeoutException:
            raise ModelTimeout("model server timed out") from None
        except httpx.HTTPStatusError as exc:
            raise ModelError(f"model server returned {exc.response.status_code}") from None
        except (httpx.HTTPError, ValueError) as exc:
            raise ModelError(f"model server request failed: {type(exc).__name__}") from None
        if not isinstance(body, dict):
            raise ModelError("unexpected response type")
        return body


def full_digest(value: str) -> str:
    return value if value.startswith("sha256:") else f"sha256:{value}"


async def classify(client: ModelClient, prompt: Prompt, excerpt: str) -> TriageOutcome:
    messages = prompt.messages(excerpt)
    input_tokens = output_tokens = 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        reply = await client.chat(messages)
        input_tokens += reply.input_tokens
        output_tokens += reply.output_tokens
        try:
            result = TriageResult.model_validate_json(reply.content)
        except ValidationError:
            # Sampling is deterministic, so an identical request would fail again.
            messages = [*messages, {"role": "user", "content": CORRECTION}]
            continue
        return TriageOutcome(result, input_tokens, output_tokens, attempt)
    raise InvalidModelOutput(input_tokens, output_tokens, MAX_ATTEMPTS)
