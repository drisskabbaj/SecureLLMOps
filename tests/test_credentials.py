import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError

from app.credentials import (
    CredentialError,
    FileTokenSource,
    SecretsManagerTokenSource,
    TokenStore,
)

TOKEN = "a" * 40
OTHER = "b" * 40


class FakeSecretsManager:
    def __init__(self, result):
        self.result = result
        self.requested = []

    def get_secret_value(self, SecretId):
        self.requested.append(SecretId)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_file_source_loads_and_strips_the_token(tmp_path):
    path = tmp_path / "token"
    path.write_text(f"{TOKEN}\n")
    store = TokenStore(FileTokenSource(path))
    assert not store.loaded
    assert store.refresh() is True
    assert store.matches(TOKEN)


def test_missing_file_is_an_error(tmp_path):
    store = TokenStore(FileTokenSource(tmp_path / "absent"))
    with pytest.raises(CredentialError):
        store.refresh()
    assert not store.loaded
    assert not store.matches("")


@pytest.mark.parametrize("content", ["", "   \n", "short"])
def test_weak_tokens_are_rejected(tmp_path, content):
    path = tmp_path / "token"
    path.write_text(content)
    with pytest.raises(CredentialError):
        TokenStore(FileTokenSource(path)).refresh()


def test_rotation_replaces_the_old_token(tmp_path):
    path = tmp_path / "token"
    path.write_text(TOKEN)
    store = TokenStore(FileTokenSource(path))
    store.refresh()
    assert store.refresh() is False
    path.write_text(OTHER)
    assert store.refresh() is True
    assert store.matches(OTHER)
    assert not store.matches(TOKEN)


def test_failed_refresh_keeps_the_last_valid_token(tmp_path):
    path = tmp_path / "token"
    path.write_text(TOKEN)
    store = TokenStore(FileTokenSource(path))
    store.refresh()
    path.unlink()
    with pytest.raises(CredentialError):
        store.refresh()
    assert store.matches(TOKEN)


def test_non_ascii_candidate_is_compared_safely(tmp_path):
    path = tmp_path / "token"
    path.write_text(TOKEN)
    store = TokenStore(FileTokenSource(path))
    store.refresh()
    assert not store.matches("\u00e9" * 40)


def test_aws_source_reads_only_the_configured_secret():
    client = FakeSecretsManager({"SecretString": TOKEN})
    store = TokenStore(SecretsManagerTokenSource("lab/token", "eu-north-1", client))
    store.refresh()
    assert client.requested == ["lab/token"]
    assert store.matches(TOKEN)


@pytest.mark.parametrize(
    "failure",
    [
        ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": f"denied {TOKEN}"}},
            "GetSecretValue",
        ),
        ConnectTimeoutError(endpoint_url="https://example.test"),
        {"SecretBinary": b"x"},
    ],
)
def test_aws_failure_does_not_fall_back_or_leak(failure):
    store = TokenStore(
        SecretsManagerTokenSource("lab/token", "eu-north-1", FakeSecretsManager(failure))
    )
    with pytest.raises(CredentialError) as caught:
        store.refresh()
    assert TOKEN not in str(caught.value)
    assert caught.value.__cause__ is None
    assert not store.loaded


def test_aws_client_has_bounded_timeouts_and_retries():
    client = SecretsManagerTokenSource("lab/token", "eu-north-1").connect()
    config = client.meta.config
    assert config.connect_timeout == 2
    assert config.read_timeout == 3
    assert config.retries["total_max_attempts"] == 3
