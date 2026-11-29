import os
import unittest
from unittest.mock import patch

from technical_department import run_technical_department


class TenantWorkerIsolationTests(unittest.TestCase):
    def test_worker_context_disables_shared_local_workspace(self):
        with patch.dict(os.environ, {"AI_COMMAND_CENTER_WORKSPACE": "/tmp/shared-workspace"}), \
             patch("technical_department.list_files") as list_files, \
             patch("technical_department.run_technical_manager", return_value={
                 "status": "INVALID"
             }):
            result = run_technical_department(
                "Review this tenant request.",
                context={"disable_workspace_access": True},
            )

        list_files.assert_not_called()
        self.assertEqual(result["department"], "technical")
        self.assertEqual(result["status"], "REVIEW_REQUIRED")

    def test_non_worker_local_mode_keeps_existing_workspace_behavior(self):
        with patch.dict(os.environ, {"AI_COMMAND_CENTER_WORKSPACE": "/tmp/shared-workspace"}), \
             patch("technical_department.list_files", return_value={"files": []}) as list_files, \
             patch("technical_department.run_technical_manager", return_value={
                 "status": "INVALID"
             }):
            run_technical_department("Review this local project.")

        list_files.assert_called_once_with(limit=100)


if __name__ == "__main__":
    unittest.main()
