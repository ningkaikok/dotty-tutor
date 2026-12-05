"""各领域 Store 共享的 PostgreSQL 连接生命周期。"""

from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.sql.schema import Table

from observability import log_event
from persistence.database import resolve_database_url


class EngineStoreMixin:
    """Reusable transaction & read-connection context over a SQLAlchemy Engine."""

    engine: Engine
    _active_connection: ContextVar[Connection | None]

    def _init_engine_context(self, engine: Engine, prefix: str = "store") -> None:
        self.engine = engine
        self._active_connection = ContextVar(f"{prefix}_connection_{id(self)}", default=None)

    @contextmanager
    def atomic(self) -> Iterator[Connection]:
        active = self._active_connection.get()
        if active is not None:
            yield active
            return
        with self.engine.begin() as connection:
            token = self._active_connection.set(connection)
            try:
                yield connection
            finally:
                self._active_connection.reset(token)

    @contextmanager
    def read_connection(self) -> Iterator[Connection]:
        active = self._active_connection.get()
        if active is not None:
            yield active
        else:
            with self.engine.connect() as connection:
                yield connection

    def _upsert(
        self,
        connection: Connection,
        table: Table,
        values: dict[str, Any],
        conflict_columns: list[str],
        update_columns: list[str],
    ) -> None:
        stmt = postgresql_insert(table).values(**values)
        connection.execute(stmt.on_conflict_do_update(
            index_elements=[table.c[name] for name in conflict_columns],
            set_={name: getattr(stmt.excluded, name) for name in update_columns},
        ))


class DatabaseStore(EngineStoreMixin):
    """统一管理 PostgreSQL Engine 和文件资产目录。"""

    def __init__(
        self,
        database_url: str | None = None,
        data_root: str | Path | None = None,
        *,
        engine: Engine | None = None,
    ) -> None:
        configured_root = data_root or os.getenv("DOTTY_DATA_DIR")
        self.root = Path(configured_root).expanduser().resolve() if configured_root else Path(__file__).resolve().parents[3] / "data"
        self.upload_root = self.root / "uploads"
        self.upload_root.mkdir(parents=True, exist_ok=True)
        self._file_assets: Any | None = None
        if engine is not None:
            self.database_url = str(engine.url)
            self._owns_engine = False
            self._init_engine_context(engine)
        else:
            self.database_url = resolve_database_url(database_url)
            self._owns_engine = True
            pool_size = max(1, int(os.getenv("DOTTY_DB_POOL_SIZE", "10")))
            max_overflow = max(0, int(os.getenv("DOTTY_DB_MAX_OVERFLOW", "20")))
            self._init_engine_context(
                create_engine(
                    self.database_url,
                    future=True,
                    pool_pre_ping=True,
                    pool_size=pool_size,
                    max_overflow=max_overflow,
                )
            )

    @property
    def backend(self) -> str:
        return self.engine.dialect.name

    def ping(self) -> bool:
        try:
            with self.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            from persistence.migration_support import schema_is_ready

            return schema_is_ready(self.engine, require_version=True)
        except Exception as error:
            log_event("database.ping.failed", level=40, database=self.backend if hasattr(self, "engine") else "unknown",
                      error_type=type(error).__name__, error=str(error)[:300], exc_info=True)
            return False

    def _ensure_initialized(self) -> None:
        return None

    @property
    def file_assets(self) -> Any:
        """Return the managed-file adapter sharing this store's root and engine."""
        if self._file_assets is None:
            from infrastructure.files.file_storage import FileAssetStore

            self._file_assets = FileAssetStore(engine=self.engine, data_root=self.root)
        return self._file_assets

    def schema_status(self) -> dict[str, Any]:
        from persistence.migration_support import schema_report

        return schema_report(self.engine, require_version=True)

    def close(self) -> None:
        if self._file_assets is not None:
            self._file_assets.close()
        if self._owns_engine:
            self.engine.dispose()
