import os
import threading
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx

from usage_meter import record_provider_usage

from worker import (
    QueueServiceError,
    SupabaseQueueClient,
    _lease_heartbeat_loop,
    _load_configuration,
    process_one,
)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.task_id = str(uuid4())
        self.claim_token = str(uuid4())
        self.claim = {
            "id": self.task_id,
            "organization_id": str(uuid4()),
            "claim_token": self.claim_token,
            "description": "Prepare a technical review of the customer request.",
            "requested_departments": ["technical", "audit"],
        }

    def test_temporary_claim_failure_does_not_crash_worker_loop(self):
        queue = Mock()
        queue.claim_next.side_effect = RuntimeError("private service detail")
        with patch("worker.submit_task") as submit:
            self.assertFalse(process_one(queue))
        submit.assert_not_called()
        queue.finish.assert_not_called()

    def test_empty_queue_does_not_execute(self):
        queue = Mock()
        queue.claim_next.return_value = None
        with patch("worker.submit_task") as submit:
            self.assertFalse(process_one(queue))
        submit.assert_not_called()
        queue.finish.assert_not_called()

    def test_claim_executes_requested_departments_without_local_persistence(self):
        queue = Mock()
        queue.claim_next.return_value = self.claim
        queue.finish.return_value = "completed"
        record = {"overall_status": "REVIEW_REQUIRED", "results": []}
        with patch("worker.submit_task", return_value=record) as submit:
            self.assertTrue(process_one(queue))

        submit.assert_called_once_with(
            self.claim["description"],
            persist=False,
            requested_departments=["technical", "audit"],
            allow_system_health_check=False,
            disable_workspace_access=True,
        )
        queue.finish.assert_called_once_with(
            self.task_id,
            self.claim_token,
            success=True,
            result=record,
        )

    def test_provider_usage_is_persisted_before_task_completion(self):
        queue = Mock()
        queue.claim_next.return_value = self.claim
        queue.finish.return_value = "completed"

        def execute(*args, **kwargs):
            record_provider_usage(
                provider="groq",
                model="test-model",
                agent="finance_analyst",
                usage={"prompt_tokens": 17, "completion_tokens": 9, "total_tokens": 26},
                request_id="provider-request-123",
            )
            return {"overall_status": "PASS", "results": []}

        with patch("worker.submit_task", side_effect=execute):
            self.assertTrue(process_one(queue))

        queue.record_usage.assert_called_once()
        organization_id, task_id, events = queue.record_usage.call_args.args
        self.assertEqual(organization_id, self.claim["organization_id"])
        self.assertEqual(task_id, self.task_id)
        self.assertEqual(events[0]["provider"], "groq")
        self.assertEqual(events[0]["agent"], "finance_analyst")
        self.assertEqual(events[0]["prompt_tokens"], 17)
        self.assertEqual(events[0]["completion_tokens"], 9)
        queue.finish.assert_called_once()
        calls = [call[0] for call in queue.mock_calls]
        self.assertLess(calls.index("record_usage"), calls.index("finish"))

    def test_queue_client_persists_usage_through_service_role_rpc(self):
        seen = {}

        def handler(request):
            seen["path"] = request.url.path
            seen["authorization"] = request.headers.get("authorization")
            seen["body"] = request.read().decode("utf-8")
            return httpx.Response(200, json=1)

        client = SupabaseQueueClient(
            "https://example.supabase.co",
            "server-only-secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            count = client.record_usage(
                self.claim["organization_id"],
                self.task_id,
                [{
                    "event_id": str(uuid4()),
                    "provider": "groq",
                    "model": "test-model",
                    "agent": "finance_analyst",
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                    "request_id": None,
                }],
            )
        finally:
            client.close()

        self.assertEqual(count, 1)
        self.assertEqual(
            seen["path"],
            "/rest/v1/rpc/record_organization_task_usage",
        )
        self.assertEqual(seen["authorization"], "Bearer server-only-secret")
        self.assertIn(self.claim["organization_id"], seen["body"])
        self.assertIn(self.task_id, seen["body"])

    def test_pipeline_failure_logs_safe_location_without_exception_message(self):
        queue = Mock()
        queue.claim_next.return_value = self.claim
        queue.finish.return_value = "queued"
        with self.assertLogs("ai_command_center.worker", level="ERROR") as captured:
            with patch("worker.submit_task", side_effect=RuntimeError("private provider detail")):
                self.assertTrue(process_one(queue))

        output = "\\n".join(captured.output)
        self.assertIn("error_type=RuntimeError", output)
        self.assertIn("test_worker.py:", output)
        self.assertNotIn("private provider detail", output)
        queue.finish.assert_called_once_with(
            self.task_id,
            self.claim_token,
            success=False,
            error_code="WORKER_EXECUTION_FAILED",
        )

    def test_oversized_result_is_retried_without_storing_partial_output(self):
        queue = Mock()
        queue.claim_next.return_value = self.claim
        with patch("worker.MAX_RESULT_BYTES", 32), patch(
            "worker.submit_task", return_value={"report": "x" * 100}
        ):
            self.assertTrue(process_one(queue))

        queue.finish.assert_called_once_with(
            self.task_id,
            self.claim_token,
            success=False,
            error_code="RESULT_TOO_LARGE",
        )

    def test_invalid_department_claim_is_not_executed(self):
        queue = Mock()
        queue.claim_next.return_value = {
            **self.claim,
            "requested_departments": ["unknown"],
        }
        with patch("worker.submit_task") as submit:
            self.assertTrue(process_one(queue))
        submit.assert_not_called()
        queue.finish.assert_not_called()

    def test_queue_client_uses_server_secret_and_sanitizes_errors(self):
        seen = {}

        def handler(request):
            seen["authorization"] = request.headers.get("authorization")
            seen["apikey"] = request.headers.get("apikey")
            seen["path"] = request.url.path
            return httpx.Response(200, json=[])

        client = SupabaseQueueClient(
            "https://example.supabase.co",
            "server-only-secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            self.assertIsNone(client.claim_next())
        finally:
            client.close()

        self.assertEqual(seen["authorization"], "Bearer server-only-secret")
        self.assertEqual(seen["apikey"], "server-only-secret")
        self.assertEqual(seen["path"], "/rest/v1/rpc/claim_next_organization_task")

        failed = SupabaseQueueClient(
            "https://example.supabase.co",
            "server-only-secret",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(500, text="private SQL details")
            ),
        )
        try:
            with self.assertRaises(QueueServiceError) as raised:
                failed.claim_next()
            self.assertNotIn("private SQL details", str(raised.exception))
        finally:
            failed.close()

    def test_renew_lease_calls_server_rpc_and_validates_response(self):
        seen = {}

        def handler(request):
            seen["path"] = request.url.path
            seen["payload"] = request.read().decode("utf-8")
            return httpx.Response(200, json="renewed")

        client = SupabaseQueueClient(
            "https://example.supabase.co",
            "server-only-secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            status = client.renew_lease(self.task_id, self.claim_token, lease_seconds=300)
        finally:
            client.close()

        self.assertEqual(status, "renewed")
        self.assertEqual(
            seen["path"],
            "/rest/v1/rpc/renew_organization_task_lease",
        )
        self.assertIn('"p_task_id":"' + self.task_id + '"', seen["payload"])
        self.assertIn('"p_claim_token":"' + self.claim_token + '"', seen["payload"])
        self.assertIn('"p_lease_seconds":300', seen["payload"])

    def test_lease_heartbeat_renews_until_stopped(self):
        queue = Mock()
        renewed = threading.Event()
        queue.renew_lease.side_effect = lambda *args, **kwargs: (
            renewed.set() or "renewed"
        )
        stop = threading.Event()
        thread = threading.Thread(
            target=_lease_heartbeat_loop,
            args=(queue, self.task_id, self.claim_token, stop, 0.01),
        )
        thread.start()
        self.assertTrue(renewed.wait(timeout=1))
        stop.set()
        thread.join(timeout=1)
        self.assertFalse(thread.is_alive())
        queue.renew_lease.assert_called()

    def test_lease_heartbeat_stops_when_claim_is_stale(self):
        queue = Mock()
        queue.renew_lease.return_value = "STALE_CLAIM"
        stop = threading.Event()
        _lease_heartbeat_loop(
            queue, self.task_id, self.claim_token, stop, interval_seconds=0
        )
        queue.renew_lease.assert_called_once_with(self.task_id, self.claim_token)

    def test_worker_configuration_requires_https_and_service_secret(self):
        with patch.dict(os.environ, {
            "SUPABASE_URL": "http://example.supabase.co",
            "SUPABASE_SERVICE_ROLE_KEY": "secret",
        }, clear=False):
            with self.assertRaises(Exception):
                _load_configuration()


if __name__ == "__main__":
    unittest.main()
