import unittest

from usage_meter import (
    begin_usage_context,
    get_usage_events,
    record_provider_usage,
    reset_usage_context,
)


class UsageMeterTests(unittest.TestCase):
    def test_records_only_provider_reported_non_negative_token_counts(self):
        token = begin_usage_context()
        try:
            record_provider_usage(
                provider="Groq",
                model="model-a",
                usage={"prompt_tokens": 10, "completion_tokens": 5},
                request_id="req-1",
            )
            events = get_usage_events()
        finally:
            reset_usage_context(token)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["provider"], "groq")
        self.assertEqual(events[0]["total_tokens"], 15)
        self.assertEqual(events[0]["request_id"], "req-1")
        self.assertEqual(get_usage_events(), [])

    def test_ignores_missing_invalid_or_negative_usage(self):
        token = begin_usage_context()
        try:
            record_provider_usage(provider="groq", model="m", usage={})
            record_provider_usage(
                provider="groq", model="m",
                usage={"prompt_tokens": -1, "completion_tokens": 4},
            )
            record_provider_usage(
                provider="groq", model="m",
                usage={"prompt_tokens": True, "completion_tokens": 4},
            )
            self.assertEqual(get_usage_events(), [])
        finally:
            reset_usage_context(token)

    def test_usage_is_not_collected_outside_a_task_context(self):
        record_provider_usage(
            provider="groq", model="m",
            usage={"prompt_tokens": 1, "completion_tokens": 1},
        )
        self.assertEqual(get_usage_events(), [])


if __name__ == "__main__":
    unittest.main()
