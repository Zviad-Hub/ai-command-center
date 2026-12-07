import unittest
from unittest.mock import Mock, patch

from daily_scheduler import run_daily_scheduler


class DailySchedulerTests(unittest.TestCase):
    @patch("daily_scheduler.SupabaseQueueClient")
    @patch("daily_scheduler._load_configuration", return_value=("https://example.supabase.co", "server-secret"))
    def test_scheduler_calls_only_the_database_enqueue_rpc(self, _load_config, client_class):
        client = Mock()
        client.enqueue_daily_reports.return_value = [
            {"outcome": "ENQUEUED", "organization_id": "org-1", "user_id": "user-1"}
        ]
        client_class.return_value = client

        rows = run_daily_scheduler()

        self.assertEqual(rows[0]["outcome"], "ENQUEUED")
        client_class.assert_called_once_with("https://example.supabase.co", "server-secret")
        client.enqueue_daily_reports.assert_called_once()
        self.assertTrue(client.enqueue_daily_reports.call_args.args[0].endswith("+00:00"))
        client.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
