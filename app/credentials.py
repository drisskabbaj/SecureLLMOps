import hmac
from pathlib import Path
from typing import Any, Protocol

MIN_TOKEN_LENGTH = 32


class CredentialError(Exception):
    """The token could not be loaded. The message never contains the token."""


class TokenSource(Protocol):
    def read(self) -> str: ...


class FileTokenSource:
    def __init__(self, path: Path):
        self.path = path

    def read(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CredentialError(f"token file unreadable: {type(exc).__name__}") from None


class SecretsManagerTokenSource:
    def __init__(self, secret_id: str, region: str, client: Any = None):
        self.secret_id = secret_id
        self.region = region
        self.client = client

    def connect(self) -> Any:
        if self.client is None:
            # Imported here so that the local profile never loads the AWS SDK.
            import boto3
            from botocore.config import Config

            self.client = boto3.client(
                "secretsmanager",
                region_name=self.region,
                config=Config(
                    connect_timeout=2,
                    read_timeout=3,
                    retries={"mode": "standard", "total_max_attempts": 3},
                ),
            )
        return self.client

    def read(self) -> str:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self.connect().get_secret_value(SecretId=self.secret_id)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "Unknown")
            raise CredentialError(f"Secrets Manager request failed: {code}") from None
        except BotoCoreError as exc:
            raise CredentialError(f"Secrets Manager request failed: {type(exc).__name__}") from None
        token = response.get("SecretString")
        if not isinstance(token, str):
            raise CredentialError("secret has no string value")
        return token


class TokenStore:
    def __init__(self, source: TokenSource):
        self.source = source
        self.token: bytes | None = None

    @property
    def loaded(self) -> bool:
        return self.token is not None

    def refresh(self) -> bool:
        """Reload the token and return True when it changed. A failure keeps the last valid one."""
        token = self.source.read().strip().encode("utf-8")
        if len(token) < MIN_TOKEN_LENGTH:
            raise CredentialError(f"token is shorter than {MIN_TOKEN_LENGTH} bytes")
        changed = self.token is None or not hmac.compare_digest(self.token, token)
        self.token = token
        return changed

    def matches(self, candidate: str) -> bool:
        if self.token is None:
            return False
        return hmac.compare_digest(self.token, candidate.encode("utf-8", "surrogateescape"))
