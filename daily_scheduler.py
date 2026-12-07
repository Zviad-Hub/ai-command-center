"""Enqueue opted-in, tenant-scoped daily reports.

Run once each morning (08:00 Asia/Tbilisi) from a trusted GitHub Actions runner.
This process only calls a narrowly granted database RPC; it never executes agents.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from worker import SupabaseQueueClient, _load_configuration

logger = logging.getLogger("ai_command_center.daily_scheduler")


def run_daily_scheduler() -> list[dict]:
    base_url, service_key = _load_configuration()
    client = SupabaseQueueClient(base_url, service_key)
    try:
        rows = client.enqueue_daily_reports(datetime.now(timezone.utc).isoformat())
    finally:
        client.close()

    if not isinstance(rows, list):
        raise RuntimeError("Daily scheduler returned an invalid response.")

    summary: dict[str, int] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise RuntimeError("Daily scheduler returned an invalid row.")
        outcome = str(row.get("outcome", "UNKNOWN"))
        summary[outcome] = summary.get(outcome, 0) + 1

    logger.info("Daily report scheduling finished: %s", json.dumps(summary, sort_keys=True))
    return rows


if __name__ == "__main__":
    logging.basicConfig(
        level="INFO",
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    run_daily_scheduler()
