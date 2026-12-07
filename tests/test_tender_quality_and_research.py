import unittest
from unittest.mock import patch

from department_quality import validate_specialist_reports
from research_agent import build_tender_queries


class TenderQualityAndResearchTests(unittest.TestCase):

    def test_georgian_specialist_evidence_phrases_pass_role_contract(self):
        reports = {
            "eligibility_analyst": (
                "შესაბამისობის კრიტერიუმები: ოფიციალური სატენდერო განცხადება "
                "არ არის წარმოდგენილი; მოთხოვნები ვერ დასტურდება. "
                "მტკიცებულება და გადამოწმება საჭიროა."
            ),
            "compliance_document_analyst": (
                "დოკუმენტების ჩამონათვალი და მოთხოვნები: დოკუმენტები არ არის "
                "მოწოდებული; მოქმედების ვადა გაურკვეველია; მტკიცებულება აკლია."
            ),
            "pricing_risk_analyst": (
                "ფასისა და ღირებულების ანალიზი ვერ სრულდება; რაოდენობა და "
                "ხარჯები არ არის მოწოდებული. რისკი, ვარაუდი და გაურკვევლობა."
            ),
        }
        result = validate_specialist_reports("tenders", reports)
        self.assertEqual(result["status"], "PASS", result["issues"])

    def test_english_eligibility_report_can_state_missing_official_documents(self):
        reports = {
            "eligibility_analyst": (
                "Tender Eligibility – Summary. Eligibility criteria cannot be confirmed "
                "because no official tender documentation was provided. The supplied "
                "items are unverified search snippets, not official evidence."
            ),
            "compliance_document_analyst": (
                "Compliance document checklist: required documents are not provided; "
                "validity is unclear and evidence is missing."
            ),
            "pricing_risk_analyst": (
                "Pricing and cost review: financial risk and uncertainty remain because "
                "quantities, costs and official pricing evidence are missing."
            ),
        }
        result = validate_specialist_reports("tenders", reports)
        self.assertEqual(result["status"], "PASS", result["issues"])

    def test_tender_queries_cover_all_four_requested_categories(self):
        queries = build_tender_queries(
            "მოძებნე საკვები, ტრანსპორტი, აკუმულატორები და საქონელი."
        )
        self.assertEqual(
            [item["category"] for item in queries],
            [
                "food_and_catering",
                "transport_services",
                "accumulators_and_batteries",
                "general_goods_for_resale",
            ],
        )
        self.assertTrue(
            all(
                "site:tendero.ge" in item["query"]
                and "site:tendermonitor.ge" in item["query"]
                and "site:tenders.procurement.gov.ge" in item["query"]
                for item in queries
            )
        )
        self.assertIn("CPV 15000000 15800000", queries[0]["query"])
        self.assertIn("CPV 60100000 60120000", queries[1]["query"])
        self.assertIn("CPV 31400000 31431000", queries[2]["query"])
        self.assertIn("CPV 30000000 39000000 44000000", queries[3]["query"])
        self.assertTrue(all("სავარაუდო ღირებულება" in item["query"] for item in queries))


if __name__ == "__main__":
    unittest.main()
