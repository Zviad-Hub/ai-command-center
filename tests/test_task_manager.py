import unittest
from unittest.mock import Mock, patch

from task_manager import build_public_task_summary, submit_task


class TaskManagerTests(unittest.TestCase):

    @patch("task_manager.save_tasks")
    @patch("task_manager.load_tasks", return_value=[])
    @patch("task_manager.get_manager")
    @patch("task_manager.route_task")
    def test_routes_department_specific_missions_and_context(
        self, route_mock, manager_factory, load_mock, save_mock
    ):
        route_mock.return_value = {
            "departments": ["media", "audit"],
            "missions": {
                "media": "Create the requested video.",
                "audit": "Independently audit the finished video."
            },
            "routing_method": "TEST"
        }

        media_manager = Mock()
        media_manager.receive_task.return_value = {
            "department": "media",
            "status": "REVIEW_REQUIRED",
            "artifact": "video-script",
            "edited_script": "Final edited script.",
            "fact_check": "VERIFIED claims were reviewed.",
            "validation": {"word_count_passed": True},
            "publication_approved": False
        }
        audit_manager = Mock()
        audit_manager.receive_task.return_value = {
            "department": "audit",
            "status": "PASSED_WITH_LIMITATIONS",
            "publication_approved": False,
            "summary": {"total_checks": 12, "passed_checks": 12, "failed_checks": 0},
            "final_decision": "CEO_APPROVAL_REQUIRED"
        }
        manager_factory.side_effect = [media_manager, audit_manager]

        with patch("task_manager.run_semantic_alignment_audit", return_value={
            "status": "PASS",
            "task_coverage": "COMPLETE",
            "summary": "All requested items are represented.",
            "missing_requirements": [],
            "unsupported_claims": [],
            "contradictions": [],
            "evidence_gaps": [],
            "human_review_required": True,
        }):
            record = submit_task("Create one video about an old mystery.")

        media_args = media_manager.receive_task.call_args
        self.assertEqual(media_args.args[0], "Create the requested video.")
        self.assertEqual(
            media_args.kwargs["context"]["original_task"],
            "Create one video about an old mystery."
        )
        self.assertEqual(
            media_args.kwargs["context"]["previous_results"],
            []
        )

        audit_args = audit_manager.receive_task.call_args
        self.assertEqual(
            audit_args.args[0],
            "Independently audit the finished video."
        )
        self.assertEqual(
            audit_args.kwargs["context"]["previous_results"],
            [media_manager.receive_task.return_value]
        )
        self.assertEqual(record["departments"], ["media", "audit"])
        self.assertEqual(len(record["results"]), 2)
        self.assertEqual(record["organization_audit"]["status"], "PASS")
        self.assertEqual(record["overall_status"], "READY_FOR_HUMAN_REVIEW")
        self.assertEqual(record["organization_audit"]["content_alignment_status"], "AI_REVIEW_PASS_HUMAN_REVIEW_REQUIRED")
        self.assertTrue(record["human_review_required"])
        save_mock.assert_called_once()

    @patch("task_manager.save_tasks")
    @patch("task_manager.load_tasks", return_value=[])
    @patch("task_manager.get_manager")
    @patch("task_manager.route_task")
    def test_falls_back_to_original_task_if_mission_missing(
        self, route_mock, manager_factory, load_mock, save_mock
    ):
        route_mock.return_value = {
            "departments": ["technical"],
            "missions": {}
        }
        manager = Mock()
        manager.receive_task.return_value = {
            "department": "technical",
            "status": "REVIEW_REQUIRED"
        }
        manager_factory.return_value = manager

        record = submit_task("Review this application.")

        self.assertEqual(
            manager.receive_task.call_args.args[0],
            "Review this application."
        )
        # A department's REVIEW_REQUIRED result must be reflected in the
        # organization-level verdict as well.
        self.assertEqual(record["overall_status"], "REVIEW_REQUIRED")
        self.assertEqual(record["organization_audit"]["status"], "REVIEW_REQUIRED")

    @patch("task_manager.save_tasks")
    @patch("task_manager.load_tasks", return_value=[])
    @patch("task_manager.get_manager")
    @patch("task_manager.route_task")
    def test_later_manager_cannot_mutate_previous_recorded_results(
        self, route_mock, manager_factory, load_mock, save_mock
    ):
        route_mock.return_value = {
            "departments": ["media", "audit"],
            "missions": {
                "media": "Create the media output.",
                "audit": "Review the media output."
            }
        }

        original_media_result = {
            "department": "media",
            "status": "COMPLETED",
            "report": {
                "title": "Original title",
                "findings": ["verified source"]
            }
        }
        media_manager = Mock()
        media_manager.receive_task.return_value = original_media_result

        audit_manager = Mock()

        def mutate_previous_results(task, context=None):
            previous = context["previous_results"][0]
            previous["report"]["title"] = "Tampered title"
            previous["report"]["findings"].append("fabricated finding")
            return {"department": "audit", "status": "COMPLETED"}

        audit_manager.receive_task.side_effect = mutate_previous_results
        manager_factory.side_effect = [media_manager, audit_manager]

        record = submit_task("Create and audit one media output.")

        self.assertEqual(
            record["results"][0]["report"],
            {
                "title": "Original title",
                "findings": ["verified source"]
            }
        )
        self.assertEqual(
            original_media_result["report"],
            {
                "title": "Original title",
                "findings": ["verified source"]
            }
        )

    def test_worker_can_override_director_routing_with_customer_departments(self):
        route_plan = {
            "departments": ["media"],
            "missions": {
                "finance": "Prepare the requested financial analysis.",
                "audit": "Audit the financial analysis.",
            },
        }
        finance_manager = Mock()
        finance_manager.receive_task.return_value = {
            "department": "finance", "status": "REVIEW_REQUIRED"
        }
        audit_manager = Mock()
        audit_manager.receive_task.return_value = {
            "department": "audit", "status": "REVIEW_REQUIRED"
        }
        with patch("task_manager.route_task", return_value=route_plan), \
             patch("task_manager.get_manager", side_effect=[finance_manager, audit_manager]), \
             patch("task_manager.audit_organization_task", return_value={
                 "status": "REVIEW_REQUIRED", "department_checks": []
             }), \
             patch("task_manager.run_semantic_alignment_audit", return_value={
                 "status": "UNAVAILABLE", "human_review_required": True
             }), \
             patch("task_manager.load_tasks"), patch("task_manager.save_tasks"):
            record = submit_task(
                "Prepare a financial analysis and audit it.",
                persist=False,
                requested_departments=["finance", "audit"],
                allow_system_health_check=False,
            )

        self.assertEqual(record["departments"], ["finance", "audit"])
        finance_manager.receive_task.assert_called_once()
        audit_manager.receive_task.assert_called_once()

    def test_queued_daily_report_uses_only_customer_selected_departments(self):
        tender_manager = Mock()
        tender_manager.receive_task.return_value = {
            "department": "tenders", "status": "REVIEW_REQUIRED"
        }
        with patch("task_manager.route_task") as director_mock, \
             patch("task_manager.get_manager", return_value=tender_manager), \
             patch("task_manager.audit_organization_task", return_value={
                 "status": "REVIEW_REQUIRED", "department_checks": []
             }), \
             patch("task_manager.run_semantic_alignment_audit", return_value={
                 "status": "UNAVAILABLE", "human_review_required": True
             }), \
             patch("task_manager.load_tasks"), patch("task_manager.save_tasks"):
            record = submit_task(
                "Daily tender report. Do not run finance or other departments.",
                persist=False,
                requested_departments=["tenders"],
                allow_system_health_check=False,
            )

        director_mock.assert_not_called()
        tender_manager.receive_task.assert_called_once()
        self.assertEqual(record["departments"], ["tenders"])
        self.assertEqual(
            [result["department"] for result in record["results"]],
            ["tenders"],
        )

    def test_queued_task_rejects_empty_customer_department_selection(self):
        with patch("task_manager.route_task") as director_mock:
            with self.assertRaisesRegex(ValueError, "At least one customer-selected"):
                submit_task(
                    "Daily report",
                    persist=False,
                    requested_departments=[],
                    allow_system_health_check=False,
                )
        director_mock.assert_not_called()

    def test_worker_execution_can_skip_local_file_persistence(self):
        route_plan = {
            "departments": ["technical"],
            "missions": {"technical": "Review the tenant request."}
        }
        manager = Mock()
        manager.receive_task.return_value = {
            "department": "technical",
            "status": "REVIEW_REQUIRED",
            "requires_ceo_approval": True,
        }
        with patch("task_manager.route_task", return_value=route_plan), \
             patch("task_manager.get_manager", return_value=manager), \
             patch("task_manager.audit_organization_task", return_value={
                 "status": "REVIEW_REQUIRED", "department_checks": []
             }), \
             patch("task_manager.run_semantic_alignment_audit", return_value={
                 "status": "UNAVAILABLE", "human_review_required": True
             }), \
             patch("task_manager.load_tasks") as load_mock, \
             patch("task_manager.save_tasks") as save_mock:
            record = submit_task("Review the tenant request.", persist=False)

        self.assertEqual(record["departments"], ["technical"])
        self.assertEqual(record["results"][0]["department"], "technical")
        load_mock.assert_not_called()
        save_mock.assert_not_called()

    def test_rejects_empty_ceo_task_before_routing(self):
        with patch("task_manager.route_task") as route_mock:
            with self.assertRaises(ValueError):
                submit_task("   ")
        route_mock.assert_not_called()


    def test_semantic_alignment_audit_runs_by_default(self):
        unavailable = {
            "status": "UNAVAILABLE",
            "summary": "Semantic review unavailable.",
            "human_review_required": True,
        }
        with patch.dict("os.environ", {}, clear=True), \
             patch("task_manager.route_task", return_value={
                 "departments": ["technical"], "missions": {"technical": "Review the app."}
             }), \
             patch("task_manager.get_manager") as manager_factory, \
             patch("task_manager.load_tasks", return_value=[]), \
             patch("task_manager.save_tasks"), \
             patch("task_manager.run_semantic_alignment_audit", return_value=unavailable) as semantic_mock:
            manager = Mock()
            manager.receive_task.return_value = {
                "department": "technical", "status": "REVIEW_REQUIRED"
            }
            manager_factory.return_value = manager

            record = submit_task("Review the app.")

        semantic_mock.assert_called_once()
        self.assertEqual(record["semantic_audit"]["status"], "UNAVAILABLE")
        self.assertEqual(record["overall_status"], "REVIEW_REQUIRED")

    def test_explicitly_disabled_semantic_audit_cannot_pass_overall_gate(self):
        valid_finance_result = {
            "department": "finance",
            "status": "COMPLETED",
            "report": "Finance report with calculations and assumptions.",
            "requires_ceo_approval": True,
            "execution_authorized": False,
            "execution_performed": False,
            "specialist_quality_validation": {"status": "PASS", "issues": []},
            "quality_review_passed": True,
        }
        audit_pass = {
            "status": "PASS",
            "department_checks": [{"department": "finance", "status": "PASS", "issues": []}],
            "issues": [],
            "content_alignment_status": "HUMAN_REVIEW_REQUIRED",
            "human_review_required": True,
            "limitations": [],
        }
        with patch.dict("os.environ", {"AI_ORGANIZATION_SEMANTIC_AUDIT": "false"}), \
             patch("task_manager.route_task", return_value={
                 "departments": ["finance"], "missions": {"finance": "Prepare the financial review."}
             }), \
             patch("task_manager.get_manager") as manager_factory, \
             patch("task_manager.load_tasks", return_value=[]), \
             patch("task_manager.save_tasks"), \
             patch("task_manager.audit_organization_task", return_value=audit_pass), \
             patch("task_manager.run_semantic_alignment_audit") as semantic_mock:
            manager = Mock()
            manager.receive_task.return_value = valid_finance_result
            manager_factory.return_value = manager

            record = submit_task("Prepare the financial review.")

        semantic_mock.assert_not_called()
        self.assertEqual(record["semantic_audit"]["status"], "NOT_RUN")
        self.assertEqual(record["overall_status"], "REVIEW_REQUIRED")

    def test_opt_in_semantic_revision_blocks_ready_for_human_review_status(self):
        valid_finance_result = {
            "department": "finance",
            "status": "COMPLETED",
            "report": "Finance report with calculations and assumptions.",
            "requires_ceo_approval": True,
            "execution_authorized": False,
            "execution_performed": False,
            "specialist_quality_validation": {"status": "PASS", "issues": []},
            "quality_review_passed": True,
        }
        audit_pass = {
            "status": "PASS",
            "department_checks": [{"department": "finance", "status": "PASS", "issues": []}],
            "issues": [],
            "content_alignment_status": "HUMAN_REVIEW_REQUIRED",
            "human_review_required": True,
            "limitations": [],
        }
        semantic_revision = {
            "status": "NEEDS_REVISION",
            "task_coverage": "PARTIAL",
            "summary": "One requested item is missing.",
            "missing_requirements": ["Cash-flow sensitivity analysis is missing."],
            "human_review_required": True,
        }
        with patch.dict("os.environ", {"AI_ORGANIZATION_SEMANTIC_AUDIT": "true"}), \
             patch("task_manager.route_task", return_value={
                 "departments": ["finance"], "missions": {"finance": "Prepare the financial review."}
             }), \
             patch("task_manager.get_manager") as manager_factory, \
             patch("task_manager.load_tasks", return_value=[]), \
             patch("task_manager.save_tasks"), \
             patch("task_manager.audit_organization_task", return_value=audit_pass), \
             patch("task_manager.run_semantic_alignment_audit", return_value=semantic_revision) as semantic_mock:
            manager = Mock()
            manager.receive_task.return_value = valid_finance_result
            manager_factory.return_value = manager

            record = submit_task("Prepare the financial review and cash-flow analysis.")

        semantic_mock.assert_called_once()
        self.assertEqual(record["semantic_audit"]["status"], "NEEDS_REVISION")
        self.assertEqual(record["overall_status"], "REVIEW_REQUIRED")
        self.assertEqual(
            record["organization_audit"]["content_alignment_status"],
            "AI_REVIEW_NEEDS_REVISION",
        )


    def test_public_task_summary_exposes_gate_statuses_without_private_content(self):
        record = {
            "id": "safe1234",
            "task": "PRIVATE CEO TASK",
            "overall_status": "REVIEW_REQUIRED",
            "departments": ["finance"],
            "results": [{
                "department": "finance",
                "status": "COMPLETED",
                "report": "PRIVATE FINANCIAL REPORT",
                "specialist_reports": {"analyst": "PRIVATE SPECIALIST OUTPUT"},
                "specialist_quality_validation": {"status": "PASS"},
                "quality_review_passed": True,
                "requires_ceo_approval": True,
                "execution_performed": False,
            }, {
                "department": "media",
                "status": "REVIEW_REQUIRED",
                "specialists": ["Research Agent"],
                "validation": {
                    "word_count_passed": True,
                    "visual_scene_count_passed": False,
                    "timestamps_passed": True,
                },
                "warnings": ["PRIVATE MEDIA WARNING"],
                "publication_approved": False,
            }, {
                "department": "audit",
                "status": "REVIEW_REQUIRED",
                "auditors": [{"auditor": "PRIVATE AUDITOR NAME"}],
                "summary": {
                    "total_checks": 12,
                    "passed_checks": 10,
                    "failed_checks": 2,
                },
                "final_decision": "CEO_APPROVAL_REQUIRED",
                "publication_approved": False,
            }],
            "organization_audit": {
                "status": "REVIEW_REQUIRED",
                "content_alignment_status": "HUMAN_REVIEW_REQUIRED",
                "department_checks": [{
                    "department": "finance",
                    "status": "REVIEW_REQUIRED",
                    "issues": ["PRIVATE AUDIT DETAIL"],
                }],
            },
            "semantic_audit": {
                "status": "NOT_RUN",
                "summary": "PRIVATE SEMANTIC SUMMARY",
            },
            "human_review_required": True,
        }

        summary = build_public_task_summary(record)
        rendered = repr(summary)

        self.assertEqual(summary["run_status"], "FINISHED")
        self.assertEqual(summary["overall_status"], "REVIEW_REQUIRED")
        self.assertEqual(
            summary["department_results"][0]["specialist_validation_status"],
            "PASS",
        )
        self.assertEqual(summary["organization_audit"]["department_checks"][0]["issue_count"], 1)
        self.assertEqual(
            summary["organization_audit"]["department_checks"][0]["issue_codes"],
            ["ORCHESTRATION_INTEGRITY_ISSUE"],
        )
        self.assertEqual(summary["semantic_audit"]["status"], "NOT_RUN")
        self.assertEqual(summary["semantic_audit"]["missing_requirement_count"], 0)
        media_row = summary["department_results"][1]
        self.assertEqual(media_row["script_validation"]["visual_scene_count_passed"], False)
        self.assertEqual(media_row["warning_count"], 1)
        audit_row = summary["department_results"][2]
        self.assertEqual(audit_row["audit_failed_checks"], 2)
        self.assertEqual(audit_row["final_decision"], "CEO_APPROVAL_REQUIRED")
        self.assertTrue(summary["human_review_required"])
        for private_text in (
            "PRIVATE CEO TASK",
            "PRIVATE FINANCIAL REPORT",
            "PRIVATE SPECIALIST OUTPUT",
            "PRIVATE AUDIT DETAIL",
            "PRIVATE SEMANTIC SUMMARY",
        ):
            self.assertNotIn(private_text, rendered)

    def test_public_task_summary_exposes_safe_failure_diagnostics_only(self):
        record = {
            "id": "diag1234",
            "overall_status": "REVIEW_REQUIRED",
            "departments": ["media", "audit"],
            "results": [{
                "department": "media",
                "status": "ERROR",
                "failed_stage": "Research Agent",
                "message": "PRIVATE PROVIDER ERROR WITH SECRET DATA",
                "research": {
                    "status": "NO_RESULTS",
                    "source_count": 0,
                    "full_page_count": 0,
                    "snippet_count": 0,
                    "query": "PRIVATE SEARCH QUERY",
                    "sources": [{"url": "https://private.example"}],
                },
            }, {
                "department": "audit",
                "status": "REVIEW_REQUIRED",
                "failed_checks": [
                    {"auditor": "Evidence Auditor", "check": "Source verification", "passed": False, "details": "PRIVATE DETAILS"},
                    {"auditor": "Integrity Auditor", "check": "Research data structure", "passed": False, "details": "PRIVATE DETAILS"},
                ],
            }],
            "organization_audit": {"status": "REVIEW_REQUIRED", "department_checks": []},
            "semantic_audit": {"status": "NOT_RUN"},
            "human_review_required": True,
        }

        summary = build_public_task_summary(record)
        media_row, audit_row = summary["department_results"]

        self.assertEqual(media_row["failed_stage"], "Research Agent")
        self.assertEqual(media_row["research_status"], "NO_RESULTS")
        self.assertEqual(media_row["research_source_count"], 0)
        self.assertEqual(audit_row["failed_check_names"], [
            "Source verification",
            "Research data structure",
        ])
        self.assertEqual(audit_row["failed_auditor_names"], [
            "Evidence Auditor",
            "Integrity Auditor",
        ])

        rendered = repr(summary)
        for private_text in (
            "PRIVATE PROVIDER ERROR",
            "PRIVATE SEARCH QUERY",
            "private.example",
            "PRIVATE DETAILS",
            "SECRET DATA",
        ):
            self.assertNotIn(private_text, rendered)

    def test_public_task_summary_fails_safely_for_invalid_input(self):
        summary = build_public_task_summary(None)
        self.assertEqual(summary["run_status"], "FAILED")
        self.assertEqual(summary["error_code"], "INVALID_TASK_RECORD")
        self.assertTrue(summary["human_review_required"])


    def test_audit_is_executed_after_other_departments_even_when_routed_first(self):
        technical_result = {
            "department": "technical",
            "status": "REVIEW_REQUIRED",
            "report": "Technical findings need review.",
        }
        audit_result = {
            "department": "audit",
            "status": "REVIEW_REQUIRED",
            "publication_approved": False,
            "summary": {"total_checks": 1, "passed_checks": 0, "failed_checks": 1},
            "final_decision": "CEO_APPROVAL_REQUIRED",
        }
        route = {
            "departments": ["audit", "technical"],
            "missions": {
                "audit": "Independently review all department outputs.",
                "technical": "Review the technical system.",
            },
        }
        with patch("task_manager.route_task", return_value=route), \
             patch("task_manager.get_manager") as manager_factory, \
             patch("task_manager.load_tasks", return_value=[]), \
             patch("task_manager.save_tasks"), \
             patch("task_manager.audit_organization_task", return_value={
                 "status": "REVIEW_REQUIRED",
                 "department_checks": [],
                 "issues": ["technical review required"],
             }), \
             patch("task_manager.run_semantic_alignment_audit", return_value={
                 "status": "NEEDS_REVISION",
                 "task_coverage": "PARTIAL",
                 "summary": "Technical work still needs review.",
             }):
            technical_manager = Mock()
            technical_manager.receive_task.return_value = technical_result
            audit_manager = Mock()
            audit_manager.receive_task.return_value = audit_result
            manager_factory.side_effect = [technical_manager, audit_manager]

            record = submit_task("Review technical system and independently audit it.")

        self.assertEqual(manager_factory.call_count, 2)
        audit_context = audit_manager.receive_task.call_args.kwargs["context"]
        self.assertEqual(audit_context["previous_results"], [technical_result])
        self.assertEqual(record["departments"], ["audit", "technical"])
        self.assertEqual(
            [item["department"] for item in record["results"]],
            ["technical", "audit"],
        )
        self.assertEqual(record["overall_status"], "REVIEW_REQUIRED")


    def test_public_task_summary_exposes_safe_specialist_failure_diagnostics(self):
        record = {
            "id": "pentdiag",
            "overall_status": "REVIEW_REQUIRED",
            "departments": ["pentester"],
            "results": [{
                "department": "pentester",
                "status": "REVIEW_REQUIRED",
                "specialist_reports": {"scope_analyst": "PRIVATE SPECIALIST REPORT"},
                "specialist_failures": [
                    {
                        "specialist": "web_security",
                        "error": "SPECIALIST_FAILED",
                        "error_code": "FALLBACK_PROVIDER_HTTP_402",
                        "message": "PRIVATE PROVIDER RESPONSE",
                    },
                    {
                        "specialist": "infrastructure_security",
                        "error": "SPECIALIST_FAILED",
                        "error_code": "FALLBACK_PROVIDER_HTTP_402",
                    },
                ],
                "specialist_not_run": [{
                    "specialist": "vulnerability_analyst",
                    "status": "NOT_RUN",
                    "reason": "PRIVATE INTERNAL DETAIL",
                }],
            }],
            "organization_audit": {"status": "REVIEW_REQUIRED", "department_checks": []},
            "semantic_audit": {"status": "UNAVAILABLE", "error_code": "FALLBACK_PROVIDER_HTTP_402"},
            "human_review_required": True,
        }

        summary = build_public_task_summary(record)
        row = summary["department_results"][0]

        self.assertEqual(row["specialist_completed_count"], 1)
        self.assertEqual(row["specialist_failure_count"], 2)
        self.assertEqual(row["specialist_not_run_count"], 1)
        self.assertEqual(row["specialist_selected_count"], 4)
        self.assertEqual(row["specialist_failure_codes"], ["FALLBACK_PROVIDER_HTTP_402"])

        rendered = repr(summary)
        for private_text in (
            "PRIVATE SPECIALIST REPORT",
            "PRIVATE PROVIDER RESPONSE",
            "PRIVATE INTERNAL DETAIL",
        ):
            self.assertNotIn(private_text, rendered)


if __name__ == "__main__":
    unittest.main()
