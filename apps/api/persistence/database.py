"""Database URL and JSON value helpers."""

from __future__ import annotations

import json
import os
from typing import Any, Iterable, Mapping
from urllib.parse import quote


class DatabaseConfigurationError(RuntimeError):
    """Raised when a runtime database target was not configured explicitly."""


def normalize_database_url(value: str) -> str:
    """Use the psycopg 3 SQLAlchemy dialect for common PostgreSQL URLs."""
    for prefix in ("postgres://", "postgresql://"):
        if value.startswith(prefix):
            return "postgresql+psycopg://" + value.removeprefix(prefix)
    return value


def build_postgres_url_from_env() -> str:
    """Build an escaped password URL when POSTGRES_* variables are provided."""
    password = os.getenv("POSTGRES_PASSWORD", "")
    if not password:
        raise DatabaseConfigurationError(
            "未配置 PostgreSQL 数据库：请设置 DATABASE_URL，或设置 POSTGRES_PASSWORD "
            "并按需设置 POSTGRES_HOST、POSTGRES_PORT、POSTGRES_USER、POSTGRES_DB；"
            "DOTTY_DATA_DIR 只决定文件资产目录，不能作为数据库配置。"
        )
    user = quote(os.getenv("POSTGRES_USER", "dotty_app"), safe="")
    encoded_password = quote(password, safe="")
    host = os.getenv("POSTGRES_HOST", "127.0.0.1")
    port = os.getenv("POSTGRES_PORT", "5432")
    database = quote(os.getenv("POSTGRES_DB", "dotty_tutor"), safe="")
    sslmode = os.getenv("POSTGRES_SSLMODE", "")
    query = f"?sslmode={quote(sslmode, safe='')}" if sslmode else ""
    return f"postgresql+psycopg://{user}:{encoded_password}@{host}:{port}/{database}{query}"


def resolve_database_url(explicit_url: str | None = None) -> str:
    """Resolve an explicit target or a configured PostgreSQL environment."""
    candidate = explicit_url or os.getenv("DATABASE_URL")
    if candidate:
        normalized = normalize_database_url(candidate)
        if not normalized.startswith("postgresql"):
            label = "数据库 URL" if explicit_url else "DATABASE_URL"
            raise DatabaseConfigurationError(f"{label} 必须指向 PostgreSQL。")
        return normalized
    return build_postgres_url_from_env()


def decode_json(value: Any) -> Any:
    """Return a JSON value from either the driver's native value or text."""
    return json.loads(value) if isinstance(value, str) else value


def _snake_to_camel(name: str) -> str:
    head, *tail = name.split("_")
    return head + "".join(part.capitalize() for part in tail)


def row_to_camel(
    row: Mapping[Any, Any],
    *,
    json_cols: Iterable[str] = (),
    strip_json_suffix: bool = True,
    omit: Iterable[str] = (),
    rename: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Map a SQLAlchemy row mapping from snake_case columns to camelCase API keys."""
    json_set = set(json_cols)
    omit_set = set(omit)
    rename_map = rename or {}
    result: dict[str, Any] = {}
    for key, value in row.items():
        if key in omit_set:
            continue
        if key in json_set:
            value = decode_json(value) if value is not None else None
            out_key = rename_map.get(key) or _snake_to_camel(key.removesuffix("_json") if strip_json_suffix else key)
        else:
            out_key = rename_map.get(key) or _snake_to_camel(key)
        result[out_key] = value
    return result
