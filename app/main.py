import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Self

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from app.credentials import (
    CredentialError,
    FileTokenSource,
    SecretsManagerTokenSource,
    TokenSource,
    TokenStore,
)
from app.triage import (
    DIGEST_PATTERN,
    MAX_EXCERPT_BYTES,
    InvalidModelOutput,
    ModelClient,
    ModelError,
    ModelIdentity,
    ModelTimeout,
    OllamaClient,
    Prompt,
    TriageResult,
    classify,
)

BUILD_INFO_PATH = Path(__file__).parent / "build-info.json"

# JSON escaping can expand one byte to six characters, plus the object itself.
MAX_BODY_BYTES = MAX_EXCERPT_BYTES * 6 + 256
TOKEN_RETRY_SECONDS = 5.0
RETRY_AFTER_SECONDS = 10

logger = logging.getLogger("triage-api")


class ConfigurationError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    credential_source: str
    model_url: str
    model_name: str
    model_digest: str
    token_file: str = ""
    secret_id: str = ""
    aws_region: str = ""
    context_length: int = 4096
    max_concurrency: int = 1
    inference_timeout: float = 60.0
    model_check_ttl: float = 5.0
    token_refresh_seconds: float = 300.0

    def __post_init__(self):
        if self.credential_source == "file":
            if not self.token_file or self.secret_id:
                raise ConfigurationError("source 'file' needs TOKEN_FILE and no SECRET_ID")
        elif self.credential_source == "aws":
            if not self.secret_id or not self.aws_region or self.token_file:
                raise ConfigurationError(
                    "source 'aws' needs SECRET_ID and AWS_REGION and no TOKEN_FILE"
                )
        else:
            raise ConfigurationError("CREDENTIAL_SOURCE must be 'file' or 'aws'")
        if not self.model_url or not self.model_name:
            raise ConfigurationError("MODEL_URL and MODEL_NAME are required")
        if DIGEST_PATTERN.fullmatch(self.model_digest) is None:
            raise ConfigurationError("MODEL_DIGEST must be a full sha256 digest")
        if self.max_concurrency < 1 or self.inference_timeout <= 0:
            raise ConfigurationError("MAX_CONCURRENCY and INFERENCE_TIMEOUT must be positive")

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Self:
        try:
            return cls(
                credential_source=env.get("CREDENTIAL_SOURCE", ""),
                token_file=env.get("TOKEN_FILE", ""),
                secret_id=env.get("SECRET_ID", ""),
                aws_region=env.get("AWS_REGION", ""),
                model_url=env.get("MODEL_URL", ""),
                model_name=env.get("MODEL_NAME", ""),
                model_digest=env.get("MODEL_DIGEST", ""),
                context_length=int(env.get("MODEL_CONTEXT_LENGTH", "4096")),
                max_concurrency=int(env.get("MAX_CONCURRENCY", "1")),
                inference_timeout=float(env.get("INFERENCE_TIMEOUT", "60")),
            )
        except ValueError:
            raise ConfigurationError("a numeric setting is not a number") from None


class TriageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    excerpt: str

    @field_validator("excerpt")
    @classmethod
    def bounded(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("excerpt must not be empty")
        if len(value.encode("utf-8", "surrogatepass")) > MAX_EXCERPT_BYTES:
            raise ValueError(f"excerpt must not exceed {MAX_EXCERPT_BYTES} bytes")
        return value


class ModelCheck:
    """Caches the model identity so that probes do not load the model server."""

    def __init__(self, client: ModelClient, ttl: float, clock: Callable[[], float]):
        self.client = client
        self.ttl = ttl
        self.clock = clock
        self.lock = asyncio.Lock()
        self.expires = float("-inf")
        self.cached: ModelIdentity | None = None

    async def identity(self) -> ModelIdentity | None:
        async with self.lock:
            if self.clock() >= self.expires:
                try:
                    self.cached = await self.client.identity()
                except ModelError:
                    self.cached = None
                self.expires = self.clock() + self.ttl
            return self.cached


def log_event(event: str, **fields: Any) -> None:
    logger.info(json.dumps({"event": event, **fields}, separators=(",", ":")))


def configure_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False


def token_source(settings: Settings) -> TokenSource:
    if settings.credential_source == "aws":
        return SecretsManagerTokenSource(settings.secret_id, settings.aws_region)
    return FileTokenSource(Path(settings.token_file))


async def refresh_token_forever(store: TokenStore, interval: float) -> None:
    """Load the token in the background so that probes never call AWS."""
    while True:
        try:
            if await asyncio.to_thread(store.refresh):
                log_event("token_loaded")
        except CredentialError as exc:
            log_event("token_refresh_failed", reason=str(exc), using_previous=store.loaded)
        except Exception as exc:
            # The loop must survive any failure of the source.
            log_event(
                "token_refresh_failed", reason=type(exc).__name__, using_previous=store.loaded
            )
        await asyncio.sleep(interval if store.loaded else TOKEN_RETRY_SECONDS)


async def read_limited(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, "request body too large")
    return bytes(body)


def create_app(
    settings: Settings | None = None,
    *,
    store: TokenStore | None = None,
    client: ModelClient | None = None,
    build_info_path: Path = BUILD_INFO_PATH,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    configure_logging()
    settings = settings or Settings.from_env(os.environ)
    store = store or TokenStore(token_source(settings))
    owned_client: OllamaClient | None = None
    if client is None:
        client = owned_client = OllamaClient(
            settings.model_url,
            settings.model_name,
            context_length=settings.context_length,
            inference_timeout=settings.inference_timeout,
        )
    prompt = Prompt.load()
    build_info = json.loads(build_info_path.read_text(encoding="utf-8"))
    model_check = ModelCheck(client, settings.model_check_ttl, clock)
    slots = asyncio.Semaphore(settings.max_concurrency)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(refresh_token_forever(store, settings.token_refresh_seconds))
        try:
            yield
        finally:
            task.cancel()
            if owned_client is not None:
                await owned_client.close()

    app = FastAPI(
        title="triage-api", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )

    def require_token(authorization: Annotated[str | None, Header()] = None) -> None:
        scheme, _, credential = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not store.matches(credential.strip()):
            raise HTTPException(
                401, "missing or invalid credentials", headers={"WWW-Authenticate": "Bearer"}
            )

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        identity = await model_check.identity()
        checks = {
            "token": store.loaded,
            "model": identity is not None and identity.digest == settings.model_digest,
        }
        ready = all(checks.values())
        return JSONResponse(
            {"status": "ready" if ready else "not ready", "checks": checks},
            status_code=200 if ready else 503,
        )

    @app.get("/v1/release", dependencies=[Depends(require_token)])
    async def release() -> dict[str, Any]:
        identity = await model_check.identity()
        if identity is None:
            raise HTTPException(503, "model server unavailable")
        return {
            "version": build_info["version"],
            "commit": build_info["commit"],
            "prompt_version": prompt.version,
            "model": {"name": identity.name, "digest": identity.digest},
        }

    # The body is read by hand so that authentication and the size limit apply
    # before any of it is parsed.
    @app.post("/v1/triage", dependencies=[Depends(require_token)])
    async def triage(request: Request) -> TriageResult:
        body = await read_limited(request)
        try:
            excerpt = TriageRequest.model_validate_json(body).excerpt
        except ValidationError:
            raise HTTPException(
                422,
                "body must be a JSON object with a non-empty 'excerpt' "
                f"of at most {MAX_EXCERPT_BYTES} bytes",
            ) from None

        started = clock()
        usage = {"input_tokens": 0, "output_tokens": 0, "attempts": 0}
        outcome = "error"
        digest: str | None = None
        try:
            if slots.locked():
                outcome = "saturated"
                raise HTTPException(
                    503, "service is busy", headers={"Retry-After": str(RETRY_AFTER_SECONDS)}
                )
            async with slots:
                identity = await model_check.identity()
                digest = identity.digest if identity else None
                async with asyncio.timeout(settings.inference_timeout):
                    reply = await classify(client, prompt, excerpt)
            outcome = "ok"
            usage = {
                "input_tokens": reply.input_tokens,
                "output_tokens": reply.output_tokens,
                "attempts": reply.attempts,
            }
            return reply.result
        except InvalidModelOutput as exc:
            outcome = "invalid_output"
            usage = {
                "input_tokens": exc.input_tokens,
                "output_tokens": exc.output_tokens,
                "attempts": exc.attempts,
            }
            raise HTTPException(502, "the model returned an invalid result") from None
        except (ModelTimeout, TimeoutError):
            outcome = "timeout"
            raise HTTPException(504, "the model did not answer in time") from None
        except ModelError:
            outcome = "model_error"
            raise HTTPException(
                503,
                "model server unavailable",
                headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
            ) from None
        finally:
            log_event(
                "triage",
                outcome=outcome,
                duration_ms=round((clock() - started) * 1000),
                model_digest=digest,
                **usage,
            )

    return app
