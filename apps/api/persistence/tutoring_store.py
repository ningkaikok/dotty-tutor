"""PostgreSQL persistence for tutor threads and bounded messages."""

from __future__ import annotations

import time
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine

from domain.constants import DEMO_LEARNER_ID
from persistence.database import decode_json, row_to_camel

TUTOR_TURN_IDEMPOTENCY_RETENTION_SECONDS = 24 * 60 * 60

tutoring_metadata = MetaData()
json_document = JSON().with_variant(JSONB(), "postgresql")

tutor_threads = Table(
    "tutor_threads",
    tutoring_metadata,
    Column("thread_id", String(64), primary_key=True),
    Column("mistake_id", String(64), nullable=False),
    Column("learner_id", String(128), nullable=False),
    Column("stage", String(32), nullable=False, default="diagnose"),
    Column("summary", Text, nullable=False, default=""),
    Column("hint_level", Integer, nullable=False, default=0),
    Column("message_count", Integer, nullable=False, default=0),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
)

tutor_inputs = Table(
    "tutor_inputs",
    tutoring_metadata,
    Column("input_id", String(64), primary_key=True),
    Column("thread_id", String(64), ForeignKey("tutor_threads.thread_id", ondelete="SET NULL")),
    Column("mistake_id", String(64), nullable=False),
    Column("learner_id", String(128), nullable=False),
    Column("mode", String(32), nullable=False),
    Column("content", Text, nullable=False, default=""),
    Column("interaction_result_json", json_document, nullable=False, default=dict),
    Column("status", String(32), nullable=False),
    Column("observation_json", json_document),
    Column("formula_recognitions_json", json_document, nullable=False, default=dict),
    Column("canvas_state_json", json_document),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
)

tutor_artifacts = Table(
    "tutor_artifacts",
    tutoring_metadata,
    Column("artifact_id", String(64), primary_key=True),
    Column("input_id", String(64), ForeignKey("tutor_inputs.input_id", ondelete="CASCADE"), nullable=False),
    Column("thread_id", String(64)),
    Column("learner_id", String(128), nullable=False),
    Column("kind", String(32), nullable=False),
    Column("media_type", String(255), nullable=False),
    Column("filename", Text, nullable=False),
    Column("byte_size", Integer, nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("storage_path", Text, nullable=False),
    Column("created_at", Float, nullable=False),
)

tutor_observation_events = Table(
    "tutor_observation_events",
    tutoring_metadata,
    Column("event_id", String(64), primary_key=True),
    Column("input_id", String(64), ForeignKey("tutor_inputs.input_id", ondelete="CASCADE"), nullable=False),
    Column("learner_id", String(128), nullable=False),
    Column("decision", String(32), nullable=False),
    Column("payload_json", json_document, nullable=False, default=dict),
    Column("created_at", Float, nullable=False),
)

tutor_messages = Table(
    "tutor_messages",
    tutoring_metadata,
    Column("message_id", String(64), primary_key=True),
    Column("thread_id", String(64), ForeignKey("tutor_threads.thread_id", ondelete="CASCADE"), nullable=False),
    Column("input_id", String(64), ForeignKey("tutor_inputs.input_id", ondelete="SET NULL")),
    Column("role", String(16), nullable=False),
    Column("content", Text, nullable=False),
    Column("input_mode", String(32), nullable=False, default="text"),
    Column("assessment", String(32)),
    Column("action_json", json_document, nullable=False, default=dict),
    Column("model_run_json", json_document, nullable=False, default=dict),
    Column("created_at", Float, nullable=False),
)

tutor_turn_requests = Table(
    "tutor_turn_requests",
    tutoring_metadata,
    Column("request_key", String(64), primary_key=True),
    Column("thread_id", String(64), ForeignKey("tutor_threads.thread_id", ondelete="CASCADE"), nullable=False),
    Column("request_hash", String(64), nullable=False),
    Column("response_json", json_document, nullable=False),
    Column("created_at", Float, nullable=False),
)

tutor_tool_events = Table(
    "tutor_tool_events",
    tutoring_metadata,
    Column("event_id", String(64), primary_key=True),
    Column("thread_id", String(64), ForeignKey("tutor_threads.thread_id", ondelete="SET NULL")),
    Column("input_id", String(64), ForeignKey("tutor_inputs.input_id", ondelete="SET NULL")),
    Column("learner_id", String(128), nullable=False),
    Column("tool_name", String(64), nullable=False),
    Column("proposal_json", json_document, nullable=False, default=dict),
    Column("policy_version", String(64), nullable=False),
    Column("decision", String(16), nullable=False),
    Column("reason", Text, nullable=False, default=""),
    Column("execution_status", String(32), nullable=False, default="shadow"),
    Column("result_ref_json", json_document, nullable=False, default=dict),
    Column("idempotency_key", String(128), nullable=False),
    Column("created_at", Float, nullable=False),
)

Index("idx_tutor_turn_requests_thread", tutor_turn_requests.c.thread_id)
Index("idx_tutor_threads_mistake", tutor_threads.c.mistake_id, tutor_threads.c.learner_id, unique=True)
Index("idx_tutor_threads_updated", tutor_threads.c.learner_id, tutor_threads.c.updated_at.desc())
Index("idx_tutor_messages_thread", tutor_messages.c.thread_id, tutor_messages.c.created_at)
Index("idx_tutor_inputs_thread", tutor_inputs.c.thread_id, tutor_inputs.c.created_at)
Index("idx_tutor_artifacts_input", tutor_artifacts.c.input_id, tutor_artifacts.c.created_at)
Index("idx_tutor_observation_events_input", tutor_observation_events.c.input_id, tutor_observation_events.c.created_at)
Index("idx_tutor_tool_events_thread", tutor_tool_events.c.thread_id, tutor_tool_events.c.created_at)
Index("idx_tutor_tool_events_idempotency", tutor_tool_events.c.idempotency_key, unique=True)


class ConcurrentTurnError(RuntimeError):
    """Raised when a tutor turn was generated from a stale thread version."""


class TutoringStore:
    """Persist tutoring state without coupling it to textbook upload records."""

    def __init__(self, *, engine: Engine | None = None, database_url: str | None = None) -> None:
        if engine is None:
            if not database_url:
                raise ValueError("engine 或 database_url 必须提供一个")
            self.engine = create_engine(database_url, future=True)
        else:
            self.engine = engine

    def create_or_get(self, mistake_id: str, learner_id: str = DEMO_LEARNER_ID) -> dict[str, Any]:
        if existing := self.find_for_mistake(mistake_id, learner_id):
            return existing
        now = time.time()
        thread_id = uuid.uuid4().hex
        try:
            with self.engine.begin() as connection:
                connection.execute(tutor_threads.insert().values(
                    thread_id=thread_id, mistake_id=mistake_id, learner_id=learner_id,
                    stage="diagnose", summary="", hint_level=0, message_count=0,
                    created_at=now, updated_at=now,
                ))
        except Exception:
            if existing := self.find_for_mistake(mistake_id, learner_id):
                return existing
            raise
        return self.get(thread_id) or {}

    def find_for_mistake(self, mistake_id: str, learner_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(tutor_threads).where(
                tutor_threads.c.mistake_id == mistake_id, tutor_threads.c.learner_id == learner_id,
            )).mappings().first()
        return self._serialize_thread(row) if row else None

    def get(self, thread_id: str, *, message_limit: int = 40) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(tutor_threads).where(tutor_threads.c.thread_id == thread_id)).mappings().first()
            if not row:
                return None
            messages = connection.execute(select(tutor_messages).where(
                tutor_messages.c.thread_id == thread_id,
            ).order_by(tutor_messages.c.created_at.desc()).limit(max(1, min(message_limit, 100)))).mappings().all()
        item = self._serialize_thread(row)
        item["messages"] = [self._serialize_message(m) for m in reversed(messages)]
        return item

    def recent_messages(self, thread_id: str, limit: int = 6) -> list[dict[str, Any]]:
        thread = self.get(thread_id, message_limit=limit)
        return thread["messages"] if thread else []

    def create_input(
        self, *, thread_id: str, mistake_id: str, learner_id: str, mode: str, content: str,
        interaction_result: dict[str, Any], status: str, observation: dict[str, Any] | None,
        formula_recognitions: list[dict[str, Any]] | None = None,
        canvas_state: dict[str, Any] | None = None, artifact: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        input_id = uuid.uuid4().hex
        now = time.time()
        with self.engine.begin() as connection:
            connection.execute(tutor_inputs.insert().values(
                input_id=input_id, thread_id=thread_id, mistake_id=mistake_id, learner_id=learner_id,
                mode=mode, content=content, interaction_result_json=interaction_result, status=status,
                observation_json=observation, formula_recognitions_json=formula_recognitions or [],
                canvas_state_json=canvas_state, created_at=now, updated_at=now,
            ))
            if artifact:
                connection.execute(tutor_artifacts.insert().values(**{**artifact, "input_id": input_id}))
        return self.get_input(input_id) or {}

    def get_input(self, input_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(tutor_inputs).where(tutor_inputs.c.input_id == input_id)).mappings().first()
            if not row:
                return None
            artifacts = connection.execute(select(tutor_artifacts).where(
                tutor_artifacts.c.input_id == input_id,
            ).order_by(tutor_artifacts.c.created_at)).mappings().all()
            events = connection.execute(select(tutor_observation_events).where(
                tutor_observation_events.c.input_id == input_id,
            ).order_by(tutor_observation_events.c.created_at)).mappings().all()
        item = self._serialize_input(row)
        item["artifacts"] = [self._serialize_artifact(v) for v in artifacts]
        item["observationEvents"] = [self._serialize_event(v) for v in events]
        return item

    def append_observation_decision(
        self, input_id: str, *, learner_id: str, decision: str, payload: dict[str, Any],
    ) -> dict[str, Any] | None:
        current = self.get_input(input_id)
        if not current or current["learnerId"] != learner_id:
            return None
        status = {"confirm": "confirmed", "correct": "confirmed", "reject": "rejected"}.get(decision)
        if status is None:
            raise ValueError("未知的观察决策")
        now = time.time()
        with self.engine.begin() as connection:
            connection.execute(tutor_observation_events.insert().values(
                event_id=uuid.uuid4().hex, input_id=input_id, learner_id=learner_id,
                decision=decision, payload_json=payload, created_at=now,
            ))
            connection.execute(tutor_inputs.update().where(
                tutor_inputs.c.input_id == input_id,
            ).values(status=status, updated_at=now))
        return self.get_input(input_id)

    def append_tool_event(
        self, *, thread_id: str | None, input_id: str | None, learner_id: str, tool_name: str,
        proposal: dict[str, Any], policy_version: str, decision: str, reason: str,
        execution_status: str = "shadow", result_ref: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        event_id = uuid.uuid4().hex
        key = idempotency_key or event_id
        with self.engine.connect() as connection:
            existing = connection.execute(select(tutor_tool_events).where(
                tutor_tool_events.c.idempotency_key == key,
            )).mappings().first()
        if existing:
            return self._serialize_tool_event(existing)
        values = {
            "event_id": event_id, "thread_id": thread_id, "input_id": input_id, "learner_id": learner_id,
            "tool_name": tool_name, "proposal_json": proposal, "policy_version": policy_version,
            "decision": decision, "reason": reason, "execution_status": execution_status,
            "result_ref_json": result_ref or {}, "idempotency_key": key, "created_at": time.time(),
        }
        with self.engine.begin() as connection:
            connection.execute(tutor_tool_events.insert().values(**values))
        return self._serialize_tool_event(values)

    def list_tool_events(self, thread_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(tutor_tool_events).where(
                tutor_tool_events.c.thread_id == thread_id,
            ).order_by(tutor_tool_events.c.created_at.desc()).limit(max(1, min(limit, 200)))).mappings().all()
        return [self._serialize_tool_event(row) for row in reversed(rows)]

    def delete_for_mistake(self, mistake_id: str, learner_id: str = DEMO_LEARNER_ID) -> int:
        with self.engine.begin() as connection:
            thread_ids = list(connection.execute(select(tutor_threads.c.thread_id).where(
                tutor_threads.c.mistake_id == mistake_id, tutor_threads.c.learner_id == learner_id,
            )).scalars().all())
            if not thread_ids:
                return 0
            connection.execute(delete(tutor_messages).where(tutor_messages.c.thread_id.in_(thread_ids)))
            connection.execute(delete(tutor_threads).where(tutor_threads.c.thread_id.in_(thread_ids)))
        return len(thread_ids)

    def advance_stage(self, thread_id: str, stage: str, *, summary: str | None = None) -> dict[str, Any] | None:
        stage_order = {"diagnose": 0, "explain": 1, "practice": 2, "verify": 3}
        if stage not in stage_order:
            raise ValueError(f"未知陪练阶段: {stage}")
        current = self.get(thread_id, message_limit=1)
        if not current:
            return None
        if stage_order[stage] < stage_order.get(current["stage"], 0):
            return self.get(thread_id)
        values: dict[str, Any] = {"stage": stage, "updated_at": time.time()}
        if summary is not None:
            values["summary"] = summary[-2_000:]
        with self.engine.begin() as connection:
            connection.execute(tutor_threads.update().where(tutor_threads.c.thread_id == thread_id).values(**values))
        return self.get(thread_id)

    def append_turn(
        self, thread_id: str, *, student_content: str, input_mode: str, assistant_content: str,
        assessment: str | None, action: dict[str, Any], model_run: dict[str, Any], stage: str,
        hint_level: int, summary: str, input_id: str | None = None,
        expected_message_count: int | None = None, request_key: str | None = None,
        request_hash: str | None = None, replay_response: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        if not self.get(thread_id, message_limit=1):
            return None
        timestamp = time.time() if now is None else now
        with self.engine.begin() as connection:
            connection.execute(tutor_messages.insert(), [
                {"message_id": uuid.uuid4().hex, "thread_id": thread_id, "input_id": input_id, "role": "student",
                 "content": student_content, "input_mode": input_mode, "assessment": None,
                 "action_json": {}, "model_run_json": {}, "created_at": timestamp},
                {"message_id": uuid.uuid4().hex, "thread_id": thread_id, "input_id": input_id, "role": "assistant",
                 "content": assistant_content, "input_mode": "text", "assessment": assessment,
                 "action_json": action, "model_run_json": model_run, "created_at": timestamp + 0.000001},
            ])
            stmt = tutor_threads.update().where(tutor_threads.c.thread_id == thread_id)
            if expected_message_count is not None:
                stmt = stmt.where(tutor_threads.c.message_count == expected_message_count)
            result = connection.execute(stmt.values(
                stage=stage, summary=summary[-2_000:], hint_level=hint_level,
                message_count=tutor_threads.c.message_count + 2, updated_at=timestamp,
            ))
            if result.rowcount != 1:
                raise ConcurrentTurnError("辅导线程已被其他请求更新，请刷新后重试")
            if request_key:
                if not request_hash or replay_response is None:
                    raise ValueError("幂等辅导请求缺少请求摘要或响应快照")
                connection.execute(delete(tutor_turn_requests).where(
                    tutor_turn_requests.c.created_at < timestamp - TUTOR_TURN_IDEMPOTENCY_RETENTION_SECONDS,
                ))
                connection.execute(tutor_turn_requests.insert().values(
                    request_key=request_key, thread_id=thread_id, request_hash=request_hash,
                    response_json=replay_response, created_at=timestamp,
                ))
        return self.get(thread_id)

    def get_turn_request(self, thread_id: str, request_key: str, *, now: float | None = None) -> dict[str, Any] | None:
        timestamp = time.time() if now is None else now
        with self.engine.connect() as connection:
            row = connection.execute(select(tutor_turn_requests).where(
                tutor_turn_requests.c.thread_id == thread_id,
                tutor_turn_requests.c.request_key == request_key,
                tutor_turn_requests.c.created_at >= timestamp - TUTOR_TURN_IDEMPOTENCY_RETENTION_SECONDS,
            )).mappings().first()
        return {"requestHash": row["request_hash"], "response": decode_json(row["response_json"])} if row else None

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(tutor_artifacts).where(tutor_artifacts.c.artifact_id == artifact_id)).mappings().first()
        return self._serialize_artifact(row, include_storage_path=True) if row else None

    @staticmethod
    def _serialize_thread(row: Any) -> dict[str, Any]:
        return row_to_camel(row)

    @staticmethod
    def _serialize_message(row: Any) -> dict[str, Any]:
        result = row_to_camel(row, json_cols=("action_json", "model_run_json"))
        result.setdefault("inputId", None)
        result["action"] = result["action"] or {}
        result["modelRun"] = result["modelRun"] or {}
        return result

    @staticmethod
    def _serialize_input(row: Any) -> dict[str, Any]:
        result = row_to_camel(row, json_cols=("interaction_result_json", "observation_json", "formula_recognitions_json", "canvas_state_json"))
        interaction = result["interactionResult"] or {}
        result.update(
            schemaVersion="tutor-input-v1", text=result["content"], interactionResult=interaction,
            structuredAnswer=interaction, artifacts=[], formulaRecognitions=result["formulaRecognitions"] or [],
        )
        return result

    @staticmethod
    def _serialize_artifact(row: Any, *, include_storage_path: bool = False) -> dict[str, Any]:
        result = row_to_camel(row)
        result["threadId"] = result["threadId"] or ""
        result["storagePath"] = result["storagePath"] if include_storage_path else None
        return result

    @staticmethod
    def _serialize_event(row: Any) -> dict[str, Any]:
        result = row_to_camel(row, json_cols=("payload_json",))
        result["payload"] = result["payload"] or {}
        return result

    @staticmethod
    def _serialize_tool_event(row: Any) -> dict[str, Any]:
        result = row_to_camel(row, json_cols=("proposal_json", "result_ref_json"))
        result["proposal"] = result["proposal"] or {}
        result["resultRef"] = result["resultRef"] or {}
        return result

    def close(self) -> None:
        self.engine.dispose()
