"""Schema metadata for legacy_textbook_cleanup_manifests (retained for migration 0024 parity)."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, Float, MetaData, String, Table

from persistence.schema import json_document

legacy_cleanup_metadata = MetaData()

legacy_textbook_cleanup_manifests = Table(
    "legacy_textbook_cleanup_manifests",
    legacy_cleanup_metadata,
    Column("manifest_id", String(64), primary_key=True),
    Column("upload_id", String(64), nullable=False, unique=True),
    Column("fingerprint", String(64), nullable=False),
    Column("snapshot_json", json_document, nullable=False),
    Column("status", String(16), nullable=False, default="applied"),
    Column("applied_at", Float, nullable=False),
    Column("restored_at", Float),
    CheckConstraint("status IN ('applied', 'restored')", name="ck_legacy_cleanup_manifest_status"),
)

__all__ = ["legacy_cleanup_metadata", "legacy_textbook_cleanup_manifests"]
