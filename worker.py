"""Independent PostgreSQL-backed worker for tenant organization tasks.

Run with: python worker.py
Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in the worker environment.
The service-role credential must never be exposed to the customer API or browser.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import threading
import time
import traceback
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import httpx

from task_manager import VALID_DEPARTMENTS, submit_task
from usage_meter import begin_usage_context, get_usage_events, reset_usage_context

logger = logging.getLogger("ai_command_center.worker")
MAX_RESULT_BYTES = 1_000_000
DEFAULT_LEASE_SECONDS = 300
LEASE_HEARTBEAT_INTERVAL_SECONDS = DEFAULT_LEASE_SECONDS // 3


class WorkerConfigurationError(RuntimeError):
    pass


class QueueServiceError(RuntimeError):
    pass


def _load_configuration() -> tuple[str, str]:
    base_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    parsed = urlparse(base_url)
    try:
        parsed.port
    except ValueError as exc:
        raise WorkerConfigurationError("Invalid Supabase URL configuration.") from exc

    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
        or not service_key
    ):
        raise WorkerConfigurationError(
            "Worker requires a valid HTTPS SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY."
        )
    return base_url, service_key


class SupabaseQueueClient:
    """Small server-only PostgREST RPC client using the service-role secret."""

    def __init__(self, base_url: str, service_role_key: str, transport=None):
        if not service_role_key:
            raise WorkerConfigurationError("Service-role key is required.")
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(20.0, connect=5.0),
            transport=transport,
            headers={
                "apikey": service_role_key,
                "Authorization": f"Bearer {service_role_key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )

    def close(self) -> None:
        self._client.close()

    def _rpc(self, name: str, payload: dict[str, Any]) -> Any:
        if not re.fullmatch(r"[a-z_]{1,80}", name):
            raise ValueError("Invalid RPC name.")
        try:
            response = self._client.post(f"/rest/v1/rpc/{name}", json=payload)
        except httpx.HTTPError as exc:
            raise QueueServiceError("Queue service is temporarily unavailable.") from exc
        if response.status_code < 200 or response.status_code >= 300:
            # Provider bodies can contain database details; never put them in logs.
            raise QueueServiceError(
                f"Queue RPC {name} failed with HTTP {response.status_code}."
            )
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise QueueServiceError("Queue service returned invalid JSON.") from exc

    def claim_next(self, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> dict[str, Any] | None:
        rows = self._rpc(
            "claim_next_organization_task",
            {"p_lease_seconds": lease_seconds},
        )
        if rows is None or rows == []:
            return None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise QueueServiceError("Queue returned an invalid claim response.")
        return rows[0]

    def renew_lease(self, task_id: str, claim_token: str,
                    lease_seconds: int = DEFAULT_LEASE_SECONDS) -> str:
        response = self._rpc(
            "renew_organization_task_lease",
            {
                "p_task_id": task_id,
                "p_claim_token": claim_token,
                "p_lease_seconds": lease_seconds,
            },
        )
        if not isinstance(response, str):
            raise QueueServiceError("Queue returned an invalid lease renewal response.")
        return response

    def finish(
        self,
        task_id: str,
        claim_token: str,
        *,
        success: bool,
        result: dict[str, Any] | None = None,
        error_code: str | None = None,
        retry_delay_seconds: int = 30,
    ) -> str:
        response = self._rpc(
            "finish_organization_task",
            {
                "p_task_id": task_id,
                "p_claim_token": claim_token,
                "p_success": success,
                "p_result": result,
                "p_error_code": error_code,
                "p_retry_delay_seconds": retry_delay_seconds,
            },
        )
        if not isinstance(response, str):
            raise QueueServiceError("Queue returned an invalid completion response.")
        return response

    def enqueue_daily_reports(self, run_at: str) -> list[dict[str, Any]]:
        """Enqueue one quota-checked daily report for each opted-in tenant member."""
        rows = self._rpc(
            "enqueue_daily_organization_reports",
            {"p_run_at": run_at},
        )
        if rows is None:
            return []
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise QueueServiceError("Daily scheduler returned an invalid response.")
        return rows

    def record_usage(self, organization_id: str, task_id: str,
                     events: list[dict[str, Any]]) -> int:
        """Persist provider-reported usage before a task is marked complete."""
        if not events:
            return 0
        response = self._rpc(
            "record_organization_task_usage",
            {
                "p_organization_id": organization_id,
                "p_task_id": task_id,
                "p_events": events,
            },
        )
        if isinstance(response, bool) or not isinstance(response, int) or response < 0:
            raise QueueServiceError("Usage ledger returned an invalid insert count.")
        return response


def _validate_claim(task: dict[str, Any]) -> tuple[str, str, str, list[str]]:
    try:
        task_id = str(UUID(str(task.get("id"))))
        claim_token = str(UUID(str(task.get("claim_token"))))
    except (ValueError, TypeError, AttributeError) as exc:
        raise QueueServiceError("Claim is missing valid task or lease identifiers.") from exc

    description = task.get("description")
    departments = task.get("requested_departments", [])
    if not isinstance(description, str) or not description.strip():
        raise QueueServiceError("Claim contains an invalid task description.")
    if not isinstance(departments, list):
        raise QueueServiceError("Claim contains invalid department selection.")
    if (
        any(not isinstance(item, str) or item not in VALID_DEPARTMENTS for item in departments)
        or len(departments) != len(set(departments))
    ):
        raise QueueServiceError("Claim contains unsupported department selection.")
    return task_id, claim_token, description.strip(), departments


def _lease_heartbeat_loop(
    queue: SupabaseQueueClient,
    task_id: str,
    claim_token: str,
    stop_event: threading.Event,
    interval_seconds: float = LEASE_HEARTBEAT_INTERVAL_SECONDS,
) -> None:
    """Extend a live claim periodically; never revive an expired or replaced claim."""
    while not stop_event.wait(interval_seconds):
        try:
            status = queue.renew_lease(task_id, claim_token)
            if status != "renewed":
                logger.warning("Worker lease is no longer valid; task_id=%s", task_id)
                return
        except Exception as exc:
            # Retry transient failures on the next interval; do not leak provider details.
            logger.warning(
                "Worker lease renewal failed; task_id=%s error_type=%s",
                task_id,
                type(exc).__name__,
            )


def _stop_lease_heartbeat(
    stop_event: threading.Event,
    heartbeat_thread: threading.Thread | None,
) -> None:
    if heartbeat_thread is not None:
        stop_event.set()
        # The HTTP client has a bounded 20-second request timeout.
        heartbeat_thread.join()


def process_one(queue: SupabaseQueueClient) -> bool:
    """Claim and process one task. Returns False when the queue is empty."""
    try:
        task = queue.claim_next()
    except Exception as exc:
        logger.error("Could not claim a task; error_type=%s", type(exc).__name__)
        return False
    if task is None:
        return False

    task_id = "unknown"
    claim_token = None
    heartbeat_stop = threading.Event()
    heartbeat_thread = None
    usage_context_token = None
    organization_id = None
    try:
        task_id, claim_token, description, departments = _validate_claim(task)
        organization_id = str(UUID(str(task.get("organization_id"))))
        usage_context_token = begin_usage_context()
        heartbeat_thread = threading.Thread(
            target=_lease_heartbeat_loop,
            args=(queue, task_id, claim_token, heartbeat_stop),
            name=f"task-lease-{task_id[:8]}",
            daemon=True,
        )
        heartbeat_thread.start()

        record = submit_task(
            description,
            persist=False,
            requested_departments=departments,
            allow_system_health_check=False,
            disable_workspace_access=True,
        )
        usage_events = get_usage_events()
        if usage_events:
            queue.record_usage(organization_id, task_id, usage_events)
        reset_usage_context(usage_context_token)
        usage_context_token = None
        _stop_lease_heartbeat(heartbeat_stop, heartbeat_thread)
        heartbeat_thread = None

        encoded = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(encoded.encode("utf-8")) > MAX_RESULT_BYTES:
            queue.finish(
                task_id,
                claim_token,
                success=False,
                error_code="RESULT_TOO_LARGE",
            )
            logger.warning("Task result exceeded storage limit; task_id=%s", task_id)
            return True

        status = queue.finish(
            task_id,
            claim_token,
            success=True,
            result=record,
        )
        if status == "STALE_CLAIM":
            logger.warning("Worker lease expired before completion; task_id=%s", task_id)
        elif status != "completed":
            logger.error("Unexpected task completion state=%s task_id=%s", status, task_id)
        else:
            logger.info("Task execution finished; task_id=%s", task_id)
    except Exception as exc:
        _stop_lease_heartbeat(heartbeat_stop, heartbeat_thread)
        heartbeat_thread = None
        usage_record_failed = False
        if usage_context_token is not None:
            pending_usage = get_usage_events()
            try:
                if pending_usage and organization_id is not None and task_id != "unknown":
                    queue.record_usage(organization_id, task_id, pending_usage)
            except Exception:
                usage_record_failed = True
                logger.error("Could not persist provider usage; task_id=%s", task_id)
            finally:
                reset_usage_context(usage_context_token)
                usage_context_token = None
        # Do not log task contents, provider messages, or credentials.
        # Log only code locations and exception class. Exception messages and
        # source lines may contain customer text, provider payloads, or secrets.
        frames = traceback.extract_tb(exc.__traceback__)
        safe_frames = [
            f"{os.path.basename(frame.filename)}:{frame.lineno}:{frame.name}"
            for frame in frames[-8:]
        ]
        logger.error(
            "Task execution failed; task_id=%s error_type=%s failure_location=%s traceback_frames=%s",
            task_id,
            type(exc).__name__,
            safe_frames[-1] if safe_frames else "unavailable",
            " <- ".join(safe_frames) if safe_frames else "unavailable",
        )
        if claim_token is not None and task_id != "unknown":
            try:
                status = queue.finish(
                    task_id,
                    claim_token,
                    success=False,
                    error_code="USAGE_METERING_FAILED" if usage_record_failed else "WORKER_EXECUTION_FAILED",
                )
                logger.warning(
                    "Task failure recorded; task_id=%s state=%s",
                    task_id,
                    status,
                )
            except Exception as finish_exc:
                logger.error(
                    "Could not record task failure; task_id=%s error_type=%s",
                    task_id,
                    type(finish_exc).__name__,
                )
    finally:
        _stop_lease_heartbeat(heartbeat_stop, heartbeat_thread)
    return True


def run_worker(*, poll_seconds: float = 2.0, once: bool = False) -> None:
    if poll_seconds < 0.2 or poll_seconds > 60:
        raise ValueError("Poll interval must be between 0.2 and 60 seconds.")
    base_url, service_key = _load_configuration()
    queue = SupabaseQueueClient(base_url, service_key)
    logger.info("Task worker started.")
    try:
        while True:
            found = process_one(queue)
            if once:
                return
            if not found:
                time.sleep(poll_seconds)
    finally:
        queue.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Command Center tenant task worker")
    parser.add_argument("--once", action="store_true", help="Process at most one queued task.")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    args = parser.parse_args()
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    run_worker(poll_seconds=args.poll_seconds, once=args.once)


if __name__ == "__main__":
    main()
