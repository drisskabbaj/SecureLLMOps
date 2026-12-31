import asyncio
import json
import threading

import pytest
from fastapi.testclient import TestClient

from app.credentials import CredentialError, TokenStore
from app.main import MAX_BODY_BYTES, ConfigurationError, Settings, create_app
from app.triage import MAX_EXCERPT_BYTES, ModelError, ModelIdentity, ModelReply, ModelTimeout

TOKEN = "t" * 40
DIGEST = "sha256:" + "a" * 64
AUTH = {"Authorization": f"Bearer {TOKEN}"}
EXCERPT = "kubelet: dial tcp 10.0.0.9:443: connect: connection refused"
VALID = '{"category":"network","severity":"medium","summary":"A connection was refused."}'

SETTINGS = {
    "credential_source": "file",
    "token_file": "/unused",
    "model_url": "http://model.test",
    "model_name": "triage-model",
    "model_digest": DIGEST,
}


class StaticSource:
    def __init__(self, token=TOKEN):
        self.token = token
        self.reads = 0

    def read(self):
        self.reads += 1
        if self.token is None:
            raise CredentialError("source unavailable")
        return self.token


class FakeModel:
    def __init__(self, reply=VALID, digest=DIGEST):
        self.reply = reply
        self.digest = digest
        self.identity_calls = 0
        self.chat_calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

    async def chat(self, messages):
        self.chat_calls += 1
        self.entered.set()
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        if isinstance(self.reply, Exception):
            raise self.reply
        return ModelReply(self.reply, input_tokens=50, output_tokens=10)

    async def identity(self):
        self.identity_calls += 1
        if self.digest is None:
            raise ModelError("unreachable")
        return ModelIdentity("qwen2.5:0.5b", self.digest)


class Service:
    def __init__(self, client, model, source):
        self.http = client
        self.model = model
        self.source = source


@pytest.fixture
def build_info(tmp_path):
    path = tmp_path / "build-info.json"
    path.write_text(json.dumps({"version": "0.1.0", "commit": "f" * 40}))
    return path


@pytest.fixture
def make_service(build_info):
    clients = []

    def factory(model=None, source=None, **overrides):
        model = model or FakeModel()
        source = source or StaticSource()
        store = TokenStore(source)
        if source.token is not None:
            store.refresh()
        app = create_app(
            Settings(**{**SETTINGS, **overrides}),
            store=store,
            client=model,
            build_info_path=build_info,
        )
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return Service(client, model, source)

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


def test_health_does_not_depend_on_token_or_model(make_service):
    model = FakeModel()
    model.digest = None
    service = make_service(model, StaticSource(None))
    assert service.http.get("/healthz").status_code == 200


def test_ready_when_token_and_expected_model_are_present(make_service):
    response = make_service().http.get("/readyz")
    assert response.status_code == 200
    assert response.json()["checks"] == {"token": True, "model": True}


@pytest.mark.parametrize(
    ("source", "digest", "checks"),
    [
        (StaticSource(None), DIGEST, {"token": False, "model": True}),
        (StaticSource(), "sha256:" + "b" * 64, {"token": True, "model": False}),
        (StaticSource(), None, {"token": True, "model": False}),
    ],
)
def test_not_ready(make_service, source, digest, checks):
    model = FakeModel()
    model.digest = digest
    response = make_service(model, source).http.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == checks


def test_probes_reuse_the_cached_model_check_and_token(make_service):
    service = make_service()
    service.http.get("/readyz")
    reads = service.source.reads
    for _ in range(5):
        service.http.get("/readyz")
        service.http.get("/healthz")
    assert service.model.identity_calls == 1
    assert service.source.reads == reads


@pytest.mark.parametrize(
    "header",
    [None, "", "Bearer", "Bearer ", "Bearer wrong", f"Basic {TOKEN}", TOKEN, f"Bearer {TOKEN}x"],
)
@pytest.mark.parametrize(("method", "path"), [("GET", "/v1/release"), ("POST", "/v1/triage")])
def test_invalid_credentials_are_rejected(make_service, header, method, path):
    headers = {} if header is None else {"Authorization": header}
    service = make_service()
    response = service.http.request(method, path, headers=headers, content=b"not json")
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert TOKEN not in response.text
    assert service.model.chat_calls == 0


def test_release_reports_the_observed_model(make_service):
    observed = "sha256:" + "b" * 64
    response = make_service(FakeModel(digest=observed)).http.get("/v1/release", headers=AUTH)
    body = response.json()
    assert body["commit"] == "f" * 40
    assert body["version"] == "0.1.0"
    assert body["prompt_version"]
    assert body["model"] == {"name": "qwen2.5:0.5b", "digest": observed}


def test_release_does_not_guess_when_the_model_server_is_down(make_service):
    model = FakeModel()
    model.digest = None
    response = make_service(model).http.get("/v1/release", headers=AUTH)
    assert response.status_code == 503
    assert DIGEST not in response.text


def test_triage_returns_a_classification_and_logs_no_content(make_service, capsys):
    response = make_service().http.post("/v1/triage", headers=AUTH, json={"excerpt": EXCERPT})
    assert response.status_code == 200
    assert response.json() == json.loads(VALID)
    output = capsys.readouterr().out
    record = next(json.loads(line) for line in output.splitlines() if '"event":"triage"' in line)
    assert record["outcome"] == "ok"
    assert record["input_tokens"] == 50
    assert record["output_tokens"] == 10
    assert record["model_digest"] == DIGEST
    assert record["duration_ms"] >= 0
    for private in (EXCERPT, TOKEN, "connection was refused"):
        assert private not in output


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"[]",
        b'{"excerpt": ""}',
        b'{"excerpt": "   "}',
        b'{"excerpt": 5}',
        b'{"excerpt": "x", "model": "other"}',
        json.dumps({"excerpt": "x" * (MAX_EXCERPT_BYTES + 1)}).encode(),
        json.dumps({"excerpt": "\u20ac" * (MAX_EXCERPT_BYTES // 3 + 1)}).encode(),
    ],
)
def test_invalid_requests_never_reach_the_model(make_service, body):
    service = make_service()
    response = service.http.post("/v1/triage", headers=AUTH, content=body)
    assert response.status_code == 422
    assert service.model.chat_calls == 0


def test_oversized_body_is_rejected(make_service):
    service = make_service()
    response = service.http.post("/v1/triage", headers=AUTH, content=b"x" * (MAX_BODY_BYTES + 1))
    assert response.status_code == 413


@pytest.mark.parametrize(
    ("reply", "status", "outcome"),
    [
        ("raw-model-text", 502, "invalid_output"),
        (ModelTimeout("slow"), 504, "timeout"),
        (ModelError("down"), 503, "model_error"),
    ],
)
def test_model_failures(make_service, capsys, reply, status, outcome):
    service = make_service(FakeModel(reply))
    response = service.http.post("/v1/triage", headers=AUTH, json={"excerpt": EXCERPT})
    assert response.status_code == status
    output = capsys.readouterr().out
    assert f'"outcome":"{outcome}"' in output
    assert "raw-model-text" not in response.text + output
    assert service.model.chat_calls == (2 if status == 502 else 1)


def test_saturation_returns_retry_after_and_then_recovers(make_service):
    model = FakeModel()
    model.release.clear()
    service = make_service(model)
    results = []

    def slow_request():
        response = service.http.post("/v1/triage", headers=AUTH, json={"excerpt": EXCERPT})
        results.append(response.status_code)

    worker = threading.Thread(target=slow_request)
    worker.start()
    try:
        assert model.entered.wait(5)
        busy = service.http.post("/v1/triage", headers=AUTH, json={"excerpt": EXCERPT})
        assert service.http.get("/readyz").status_code == 200
    finally:
        model.release.set()
        worker.join(5)
    assert busy.status_code == 503
    assert int(busy.headers["Retry-After"]) > 0
    assert results == [200]
    again = service.http.post("/v1/triage", headers=AUTH, json={"excerpt": EXCERPT})
    assert again.status_code == 200


def test_inference_timeout_covers_the_whole_request(make_service):
    model = FakeModel()
    model.release.clear()
    service = make_service(model, inference_timeout=0.05)
    response = service.http.post("/v1/triage", headers=AUTH, json={"excerpt": EXCERPT})
    assert response.status_code == 504


@pytest.mark.parametrize(
    "changes",
    [
        {"credential_source": ""},
        {"credential_source": "auto"},
        {"token_file": ""},
        {"secret_id": "also-set"},
        {"credential_source": "aws", "token_file": "", "secret_id": "", "aws_region": "x"},
        {"credential_source": "aws", "secret_id": "s", "aws_region": "x"},
        {"model_digest": "sha256:abc"},
        {"model_digest": ""},
        {"max_concurrency": 0},
    ],
)
def test_contradictory_settings_are_rejected(changes):
    with pytest.raises(ConfigurationError):
        Settings(**{**SETTINGS, **changes})


def test_settings_from_env_rejects_bad_numbers():
    with pytest.raises(ConfigurationError):
        Settings.from_env({"MAX_CONCURRENCY": "many"})
