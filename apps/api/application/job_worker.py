"""Minimal PostgreSQL-backed background Worker.

Worker 只负责领取任务、调用注册表中的 handler 和收敛执行状态；业务 handler 仍由应用
服务实现，因此本模块不依赖 FastAPI。handler 的唯一契约是
``handler(payload, cancellation_check)``，其中 cancellation_check 是无参数布尔函数。
"""

from __future__ import annotations

import importlib
import inspect
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event
from typing import Any, Callable, Mapping

from observability import log_event
from persistence.job_store import JobStore

CancellationCheck = Callable[[], bool]
JobHandler = Callable[..., Any]
CompletionCleanup = Callable[[], None]

# HTTP 状态码到"值得重试"的既有映射，供 handler 把 HTTPException 转换成
# RetryableJobError/TerminalJobError；批次熔断（textbook_processing.generate_full_paper）
# 复用同一集合判断"上游超时/限流"信号，避免两处各写一套状态码规则。
RETRYABLE_HTTP_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})


class JobCancelled(Exception):
    """handler 在安全点主动退出时使用。"""


class JobFailure(Exception):
    """可显式标记 retryable/terminal 的结构化任务失败。"""

    retryable = False
    code = "job_failure"

    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details = dict(details or {})


class RetryableJobError(JobFailure):
    retryable = True
    code = "retryable_error"


class TerminalJobError(JobFailure):
    retryable = False
    code = "terminal_error"


@dataclass(frozen=True)
class RegisteredTask:
    name: str
    handler: JobHandler
    accepts_execution_context: bool = False


@dataclass(frozen=True)
class JobExecutionContext:
    """Trusted claim metadata used by domain checkpoints to fence late output."""

    job_id: str
    worker_id: str
    attempt_count: int
    lease_expires_at: float


@dataclass(frozen=True)
class CancellableJobResult:
    """A handler result with compensation for a cancellation race.

    A cooperative handler can observe cancellation before returning, but a
    request may arrive after it returns and before ``complete_success``
    commits. Domain handlers that have already written durable side effects
    attach an idempotent cleanup callback so the Worker can compensate when
    the job converges to ``cancelled``.
    """

    value: Any
    on_cancel: CompletionCleanup | None = None


class TaskRegistry:
    """按稳定 jobType 注册 handler，避免 Worker 通过条件分支耦合业务。"""

    def __init__(self) -> None:
        self._tasks: dict[str, RegisteredTask] = {}

    def register(self, job_type: str, handler: JobHandler, *, replace: bool = False) -> JobHandler:
        if not job_type or not job_type.strip():
            raise ValueError("job_type 不能为空")
        if job_type in self._tasks and not replace:
            raise ValueError(f"任务类型已经注册：{job_type}")
        try:
            accepts_context = len(inspect.signature(handler).parameters) >= 3
        except (TypeError, ValueError):
            accepts_context = False
        self._tasks[job_type] = RegisteredTask(job_type, handler, accepts_context)
        return handler

    def decorator(self, job_type: str, *, replace: bool = False) -> Callable[[JobHandler], JobHandler]:
        def _register(handler: JobHandler) -> JobHandler:
            return self.register(job_type, handler, replace=replace)

        return _register

    def get(self, job_type: str) -> JobHandler | None:
        task = self._tasks.get(job_type)
        return task.handler if task else None

    def run(
        self,
        job_type: str,
        payload: dict[str, Any],
        cancellation_check: CancellationCheck,
        context: JobExecutionContext,
    ) -> Any:
        task = self._tasks.get(job_type)
        if task is None:
            raise LookupError(f"未注册任务类型：{job_type}")
        if task.accepts_execution_context:
            return task.handler(payload, cancellation_check, context)
        return task.handler(payload, cancellation_check)

    def items(self) -> tuple[tuple[str, JobHandler], ...]:
        """Expose registered handlers for composing domain registries."""
        return tuple((name, task.handler) for name, task in self._tasks.items())

    def __contains__(self, job_type: str) -> bool:
        return job_type in self._tasks


class JobWorker:
    """单进程任务执行器；数据库租约负责跨进程互斥与崩溃恢复。"""

    def __init__(
        self,
        store: JobStore,
        registry: TaskRegistry,
        *,
        worker_id: str | None = None,
        lease_seconds: float = 60.0,
        poll_interval: float = 1.0,
        concurrency: int = 1,
    ) -> None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds 必须大于 0")
        if poll_interval < 0:
            raise ValueError("poll_interval 不能小于 0")
        if concurrency < 1:
            raise ValueError("concurrency 必须大于等于 1")
        self.store = store
        self.registry = registry
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:12]}"
        self.lease_seconds = lease_seconds
        self.poll_interval = poll_interval
        self.concurrency = concurrency

    @staticmethod
    def _error_payload(error: Exception, *, retryable: bool, code: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": type(error).__name__,
            "code": code or ("retryable_error" if retryable else "terminal_error"),
            "message": str(error)[:1000],
            "retryable": retryable,
        }
        if isinstance(error, JobFailure) and error.details:
            payload["details"] = error.details
        return payload

    def run_once(self) -> dict[str, Any] | None:
        """执行一个任务；无任务时返回 None，便于 CLI 和单元测试复用。"""
        self.store.recover_expired_leases()
        job = self.store.claim_next(self.worker_id, lease_seconds=self.lease_seconds)
        if job is None:
            return None
        job_id = job["jobId"]
        context = JobExecutionContext(
            job_id=job_id,
            worker_id=self.worker_id,
            attempt_count=int(job["attemptCount"]),
            lease_expires_at=float(job["leaseExpiresAt"]),
        )
        if not self.store.execution_is_current(job_id, self.worker_id, context.attempt_count):
            return self.store.get_job(job_id)
        if self.store.is_cancel_requested(job_id):
            return self.store.mark_cancelled(
                job_id, self.worker_id, expected_attempt_count=context.attempt_count,
            )
        handler = self.registry.get(job["jobType"])
        if handler is None:
            error = TerminalJobError(f"未注册任务类型：{job['jobType']}")
            return self.store.complete_failure(
                job_id, self.worker_id, self._error_payload(error, retryable=False, code="unknown_job_type"),
                retryable=False, expected_attempt_count=context.attempt_count,
            )

        def cancellation_check() -> bool:
            return self.store.is_cancel_requested(job_id)

        self.store.update_progress(
            job_id,
            progress=10,
            message="正在执行后台任务",
            worker_id=self.worker_id,
            expected_attempt_count=context.attempt_count,
        )

        # 长任务必须在自己的租约过期前续租，否则另一个 Worker 会把仍在执行的
        # handler 当成崩溃任务重新领取。续租线程只维护租约，不参与结果收敛；即使
        # 数据库短暂不可用，也不能用后台线程异常覆盖 handler 的主结果。
        heartbeat_stop = threading.Event()
        lease_lost = threading.Event()
        heartbeat_errors: list[Exception] = []
        heartbeat_interval = max(self.lease_seconds / 3.0, 0.01)

        def renew_lease() -> None:
            while not heartbeat_stop.wait(heartbeat_interval):
                try:
                    if not self.store.heartbeat(
                        job_id,
                        self.worker_id,
                        lease_seconds=self.lease_seconds,
                        expected_attempt_count=context.attempt_count,
                    ):
                        heartbeat_errors.append(RuntimeError("任务租约已不属于当前 Worker"))
                        lease_lost.set()
                        return
                except Exception as error:  # Handler result remains the primary outcome.
                    heartbeat_errors.append(error)
                    lease_lost.set()
                    return

        heartbeat_thread = threading.Thread(
            target=renew_lease,
            name=f"job-lease-{job_id[:12]}",
            daemon=True,
        )
        heartbeat_thread.start()
        on_cancel: CompletionCleanup | None = None

        def cleanup_after_cancel() -> None:
            if on_cancel is None:
                return
            try:
                on_cancel()
            except Exception as error:  # Cleanup must not prevent job convergence.
                log_event(
                    "background_job.cancel_cleanup.failed",
                    level=40,
                    job_id=job_id,
                    worker_id=self.worker_id,
                    error_type=type(error).__name__,
                    error=str(error)[:300],
                )

        def settle_cancel_or_stale() -> dict[str, Any] | None:
            current = self.store.get_job(job_id)
            if (current and current["status"] == "running"
                    and current["leaseOwner"] == self.worker_id
                    and current["attemptCount"] == context.attempt_count
                    and current["cancelRequested"]):
                cleanup_after_cancel()
                return self.store.mark_cancelled(
                    job_id, self.worker_id, expected_attempt_count=context.attempt_count,
                )
            return current

        try:
            execution = self.registry.run(job["jobType"], job["payload"], cancellation_check, context)
            if isinstance(execution, CancellableJobResult):
                result = execution.value
                on_cancel = execution.on_cancel
            else:
                result = execution
            # 租约丢失表示数据库已经不再承认当前 Worker 的所有权。此时不能继续
            # 写入成功/失败状态，否则会覆盖接管该任务的新 Worker 的执行结果。
            if lease_lost.is_set() or not self.store.execution_is_current(
                job_id, self.worker_id, context.attempt_count,
            ):
                return settle_cancel_or_stale()
            if cancellation_check():
                cleanup_after_cancel()
                return self.store.mark_cancelled(
                    job_id, self.worker_id, expected_attempt_count=context.attempt_count,
                )
            try:
                return self.store.complete_success(
                    job_id, self.worker_id, result,
                    expected_attempt_count=context.attempt_count,
                )
            except ValueError:
                # A cancellation can race the final check. Re-read the row and
                # honor the request instead of leaving an orphaned lease.
                current = self.store.get_job(job_id)
                if (current and current["status"] == "running" and current["cancelRequested"]
                        and current["attemptCount"] == context.attempt_count):
                    cleanup_after_cancel()
                    return self.store.mark_cancelled(
                        job_id, self.worker_id, expected_attempt_count=context.attempt_count,
                    )
                return current
        except JobCancelled as error:
            if lease_lost.is_set() or not self.store.execution_is_current(
                job_id, self.worker_id, context.attempt_count,
            ):
                return settle_cancel_or_stale()
            cleanup_after_cancel()
            return self.store.mark_cancelled(job_id, self.worker_id, expected_attempt_count=context.attempt_count)
        except JobFailure as error:
            if lease_lost.is_set() or not self.store.execution_is_current(
                job_id, self.worker_id, context.attempt_count,
            ):
                return settle_cancel_or_stale()
            if cancellation_check():
                cleanup_after_cancel()
                return self.store.mark_cancelled(
                    job_id, self.worker_id, expected_attempt_count=context.attempt_count,
                )
            return self.store.complete_failure(
                job_id,
                self.worker_id,
                self._error_payload(error, retryable=error.retryable, code=error.code),
                retryable=error.retryable,
                expected_attempt_count=context.attempt_count,
            )
        except Exception as error:  # Unknown failures are bounded retries for transient runtimes.
            if lease_lost.is_set() or not self.store.execution_is_current(
                job_id, self.worker_id, context.attempt_count,
            ):
                return settle_cancel_or_stale()
            if cancellation_check():
                cleanup_after_cancel()
                return self.store.mark_cancelled(
                    job_id, self.worker_id, expected_attempt_count=context.attempt_count,
                )
            return self.store.complete_failure(
                job_id,
                self.worker_id,
                self._error_payload(error, retryable=True, code="unhandled_error"),
                retryable=True,
                expected_attempt_count=context.attempt_count,
            )
        finally:
            heartbeat_stop.set()
            heartbeat_thread.join()
            if heartbeat_errors:
                error = heartbeat_errors[0]
                log_event(
                    "background_job.heartbeat.failed",
                    level=30,
                    job_id=job_id,
                    worker_id=self.worker_id,
                    error_type=type(error).__name__,
                    error=str(error)[:300],
                )

    def _run_loop(self, stop_event: Event) -> None:
        while not stop_event.is_set():
            if self.run_once() is None:
                stop_event.wait(self.poll_interval)

    def run_forever(self, *, stop_event: Event | None = None) -> None:
        """轮询直到 stop_event 被设置；concurrency > 1 时通过独立租约并行消费任务。"""
        stop_event = stop_event or Event()
        if self.concurrency <= 1:
            self._run_loop(stop_event)
            return
        workers = [
            JobWorker(
                self.store,
                self.registry,
                worker_id=f"{self.worker_id}-w{index + 1}",
                lease_seconds=self.lease_seconds,
                poll_interval=self.poll_interval,
                concurrency=1,
            )
            for index in range(self.concurrency)
        ]
        with ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="dotty-worker") as pool:
            futures = [pool.submit(worker._run_loop, stop_event) for worker in workers]
            for future in futures:
                future.result()


def load_registry(spec: str | None) -> TaskRegistry:
    """加载 ``module:attribute`` 注册表，CLI 默认使用空注册表。"""
    if not spec:
        return TaskRegistry()
    module_name, separator, attribute = spec.partition(":")
    if not separator or not module_name or not attribute:
        raise ValueError("registry 必须是 module:attribute")
    value = getattr(importlib.import_module(module_name), attribute)
    if not isinstance(value, TaskRegistry):
        raise TypeError("registry attribute 必须是 TaskRegistry")
    return value


def main(argv: list[str] | None = None) -> None:
    """命令行入口：``python -m application.job_worker``。"""
    import argparse

    default_concurrency = max(1, int(os.getenv("DOTTY_WORKER_CONCURRENCY", "1")))
    parser = argparse.ArgumentParser(description="Run Dotty background jobs")
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--worker-id", default=None)
    parser.add_argument("--lease-seconds", type=float, default=60.0)
    parser.add_argument("--poll-interval", type=float, default=1.0)
    parser.add_argument("--concurrency", type=int, default=default_concurrency)
    parser.add_argument("--once", action="store_true", help="process at most one job")
    parser.add_argument("--registry", help="module:attribute containing a TaskRegistry")
    args = parser.parse_args(argv)

    store = JobStore(database_url=args.database_url)
    try:
        worker = JobWorker(
            store,
            load_registry(args.registry),
            worker_id=args.worker_id,
            lease_seconds=args.lease_seconds,
            poll_interval=args.poll_interval,
            concurrency=args.concurrency,
        )
        if args.once:
            worker.run_once()
        else:
            worker.run_forever()
    except KeyboardInterrupt:
        return
    finally:
        store.close()


if __name__ == "__main__":  # pragma: no cover - exercised by CLI smoke tests
    main()
