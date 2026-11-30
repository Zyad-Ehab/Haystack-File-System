"""Configuration for the directory / front-end node."""
from __future__ import annotations

import os
from dataclasses import dataclass

PLACEHOLDER_TOKENS = {"", "CHANGE_ME_SHARED_SECRET"}


class ConfigError(RuntimeError):
    """Raised when the environment cannot produce a usable configuration."""


def _str(name: str, default: str | None = None) -> str:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        if default is None:
            raise ConfigError(f"{name} is required")
        return default
    return raw.strip()


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


@dataclass(frozen=True)
class Config:
    mongo_uri: str
    mongo_db: str
    redis_url: str
    dir_cache_ttl: int
    store_base_url: str
    store_token: str
    max_upload_bytes: int
    connect_timeout: float
    read_timeout: float
    upload_timeout: float
    port: int
    log_level: str

    def describe(self) -> str:
        return (
            f"mongo={self.mongo_db} store={self.store_base_url} "
            f"dir_ttl={self.dir_cache_ttl}s upload_max={self.max_upload_bytes} "
            f"timeouts={self.connect_timeout}/{self.read_timeout}/{self.upload_timeout}s "
            f"token={'set' if self.store_token not in PLACEHOLDER_TOKENS else 'MISSING'}"
        )


def load() -> Config:
    token = _str("STORE_TOKEN")
    if token in PLACEHOLDER_TOKENS:
        raise ConfigError("STORE_TOKEN is still the placeholder; generate one with `openssl rand -hex 32`")

    store_base_url = _str("STORE_BASE_URL").rstrip("/")
    if "CHANGE_ME" in store_base_url:
        raise ConfigError(
            "STORE_BASE_URL still contains CHANGE_ME; set it to Node B's LAN "
            "address, e.g. http://192.168.1.30:8001"
        )
    if not store_base_url.startswith(("http://", "https://")):
        raise ConfigError("STORE_BASE_URL must start with http:// or https://")
    # Loopback is allowed for a single-machine demo, but inside a container
    # "localhost" is the container itself, not the host. README says to use the
    # LAN address; config.py just prints it so a misconfiguration is visible.

    return Config(
        mongo_uri=_str("MONGO_URI", "mongodb://mongo:27017"),
        mongo_db=_str("MONGO_DB", "haystack"),
        redis_url=_str("REDIS_URL", "redis://redis:6379/0"),
        dir_cache_ttl=_int("DIR_CACHE_TTL", 300),
        store_base_url=store_base_url,
        store_token=token,
        max_upload_bytes=_int("MAX_UPLOAD_BYTES", 20 * 1024**2),
        connect_timeout=_float("STORAGE_TIMEOUT_CONNECT", 1.0),
        read_timeout=_float("STORAGE_TIMEOUT_READ", 3.0),
        upload_timeout=_float("STORAGE_TIMEOUT_UPLOAD", 10.0),
        port=_int("PORT", 8000),
        log_level=_str("LOG_LEVEL", "info"),
    )
