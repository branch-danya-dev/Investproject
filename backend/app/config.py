from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="APP_", extra="ignore")

    environment: str = "local"
    version: str = "0.11.0-m11"
    # Optional: honor configured container proxies/CA for public ISS only.
    moex_trust_env: bool = False
    registry_ttl_seconds: int = 86400
    spec_ttl_seconds: int = 3600
    quote_ttl_seconds: int = 300
    schedule_ttl_seconds: int = 86400
    market_request_interval: float = 0.35
    market_auto_sync: bool = True
    manual_trading: bool = False
    portfolio_history_start: str = "2026-01-26T00:00:00"
    portfolio_sync_seconds: int = 900
    portfolio_access: Literal["password", "local"] = "password"
    portfolio_session_seconds: int = 28800
    db_host: str = "db"
    db_port: int = 5432
    db_name: str = "investment"
    db_user: str = "investment"
    db_password: SecretStr | None = None
    # Explicit override for isolated local tests, not required in Compose.
    database_url: SecretStr | None = None

    def sqlalchemy_url(self) -> URL:
        if self.database_url is not None:
            return make_url(self.database_url.get_secret_value())
        if self.db_password is None or not self.db_password.get_secret_value():
            raise ValueError("APP_DB_PASSWORD is required")
        return URL.create(
            "postgresql+psycopg", username=self.db_user,
            password=self.db_password.get_secret_value(), host=self.db_host,
            port=self.db_port, database=self.db_name,
        )
