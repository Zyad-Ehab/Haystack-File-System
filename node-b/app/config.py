"""Environment-driven configuration for the object store.

Everything is read once at startup. A value we cannot default safely raises
here rather than showing up as a confusing 500 on the first request.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PLACEHOLDER_TOKENS = {"", "CHANGE_ME_SHARED_SECRET"}


class ConfigError(RuntimeError):
    """Raised when the environment cannot produce a usable configuration."""


def _int(name: str, default: int | None = None) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        if default is None:
            raise ConfigError(f"{name} is required")
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _str(name: str, default: str | None = None) -> str:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        if default is None:
            raise ConfigError(f"{name} is required")
        return default
    return raw.strip()


@dataclass(frozen=True)
class Config:
    volume_dir: Path
    volume_id: int
    max_volume_bytes: int
    max_object_bytes: int
    fsync_on_write: bool
    redis_url: str
    blob_cache_ttl: int
    blob_cache_max_bytes: int
    store_token: str
    port: int
    log_level: str

    def describe(self) -> str:
        """One line for the boot log. Never prints the token."""
        return (
            f"dir={self.volume_dir} volume={self.volume_id} "
            f"max_volume={self.max_volume_bytes} max_object={self.max_object_bytes} "
            f"fsync={self.fsync_on_write} cache_ttl={self.blob_cache_ttl}s "
            f"token={'set' if self.store_token not in PLACEHOLDER_TOKENS else 'MISSING'}"
        )


def load() -> Config:
    token = _str("STORE_TOKEN")
    if token in PLACEHOLDER_TOKENS:
        raise ConfigError(
            "STORE_TOKEN is still the placeholder. Generate one with "
            "`openssl rand -hex 32` and use the same value on both nodes."
        )

    return Config(
        volume_dir=Path(_str("VOLUME_DIR", "/data/volumes")),
        volume_id=_int("VOLUME_ID", 1),
        max_volume_bytes=_int("MAX_VOLUME_BYTES", 10 * 1024**3),
        max_object_bytes=_int("MAX_OBJECT_BYTES", 20 * 1024**2),
        fsync_on_write=_bool("FSYNC_ON_WRITE", False),
        redis_url=_str("REDIS_URL", "redis://redis:6379/0"),
        blob_cache_ttl=_int("BLOB_CACHE_TTL", 600),
        blob_cache_max_bytes=_int("BLOB_CACHE_MAX_BYTES", 1024**2),
        store_token=token,
        port=_int("PORT", 8001),
        log_level=_str("LOG_LEVEL", "info"),
    )
