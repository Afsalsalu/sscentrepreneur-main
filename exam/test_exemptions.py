from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from integrations.services import SyncResult, build_exempted_user_payload
from web.models import CentreUserAccount

from .exemptions import (
    ExemptionApprovalError,
    approve_main_exam_exemption,
    exemption_ineligibility_reasons,
    process_exemption,
)
from .local_accounts import ensure_centre_user_account_for_pass
from .models import (
    DocumentValidation,
    ExamCategory,
    MainExamExemption,
    MainExamProgress,
    TecExamProgress,
)
from .models.user_registration import MainExamRegistration, TemporaryUser


class MainExamExemptionTests(TestCase):
    def setUp(self):
        self.user_model = get_user_model()
        self.source_user = self.user_model.objects.create_user(
            username="tec-source",
            email="candidate@example.com",
            password="candidate-password",
            usertype="centre",
        )
        self.candidate = TemporaryUser.objects.create(
            user=self.source_user,
            name="Candidate One",
            mobile="9876543210",
            email="candidate@example.com",
            state="Kerala",
            district="Kozhikode",
            panchayat="Test Centre",
            ward_number="1",
            gender="female",
            aadhaar_number="123456789012",
            address="Candidate address",
            payment=True,
        )
        MainExamRegistration.objects.create(
            user=self.source_user,
            username="TEC000001",
            password=self.candidate.mobile,
            mobile=self.candidate.mobile,
        )
        DocumentValidation.objects.create(
            user=self.candidate,
            photo="document-validation/photo.jpg",
            aadhaar="document-validation/aadhaar.jpg",
        )
        for number in range(5):
            category = ExamCategory.objects.create(
                name=f"TEC {number}", slug=f"tec-{number}"
            )
            TecExamProgress.objects.create(
                user=self.candidate,
                exam_category=category,
                status="Passed",
                correct_answers=5,
                total_questions=5,
            )
        self.approver = self.user_model.objects.create_user(
            username="staff-reviewer", password="staff-password", is_staff=True
        )

    def approve(self, **overrides):
        values = {
            "approved_by_name": "Reviewed by Staff",
            "exemption_reason": "Verified details and exemption eligibility.",
            "details_verified": True,
            "eligibility_confirmed": True,
            "submitted_by": self.approver,
            "schedule_processing": False,
        }
        values.update(overrides)
        return approve_main_exam_exemption(self.candidate.pk, **values)

    def test_approval_is_audited_and_does_not_create_an_exam_pass(self):
        outcome = self.approve()

        self.assertEqual(outcome.result, "approved")
        exemption = MainExamExemption.objects.get(candidate=self.candidate)
        self.assertEqual(exemption.tec_number, "TEC000001")
        self.assertEqual(exemption.approved_by_name, "Reviewed by Staff")
        self.assertEqual(exemption.submitted_by_id, self.approver.pk)
        self.assertEqual(exemption.centre_account_status, "pending")
        self.assertFalse(MainExamProgress.objects.filter(user=self.source_user).exists())
        self.assertFalse(TemporaryUser.objects.get(pk=self.candidate.pk).main_exam_passed)

    def test_missing_fields_and_unconfirmed_eligibility_are_rejected(self):
        with self.assertRaises(ExemptionApprovalError):
            self.approve(approved_by_name="   ")
        with self.assertRaises(ExemptionApprovalError):
            self.approve(exemption_reason="\t")
        with self.assertRaises(ExemptionApprovalError):
            self.approve(details_verified=False)
        with self.assertRaises(ExemptionApprovalError):
            self.approve(eligibility_confirmed=False)
        self.assertFalse(MainExamExemption.objects.exists())

    def test_non_exam_prerequisites_are_enforced(self):
        self.candidate.payment = False
        self.candidate.save(update_fields=["payment"])
        with self.assertRaises(ExemptionApprovalError):
            self.approve()
        self.assertIn("payment", " ".join(exemption_ineligibility_reasons(self.candidate)))

    def test_duplicate_approval_does_not_replace_audit(self):
        first = self.approve()
        second = self.approve(
            approved_by_name="Another Staff",
            exemption_reason="A second click.",
        )

        self.assertEqual(first.exemption.pk, second.exemption.pk)
        self.assertEqual(second.result, "already_approved")
        exemption = MainExamExemption.objects.get(pk=first.exemption.pk)
        self.assertEqual(exemption.approved_by_name, "Reviewed by Staff")
        self.assertEqual(MainExamExemption.objects.count(), 1)

    @patch("exam.exemptions.process_exemption")
    def test_external_processing_is_registered_after_approval_transaction(self, process_mock):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            outcome = self.approve(schedule_processing=True)
            self.assertTrue(MainExamExemption.objects.filter(pk=outcome.exemption.pk).exists())
        self.assertEqual(len(callbacks), 1)
        process_mock.assert_not_called()

    @patch("exam.views.main_email_send")
    @patch("exam.exemptions.sync_exempted_user")
    def test_sync_then_email_and_retry_are_independent(self, sync_mock, email_mock):
        exemption = self.approve().exemption
        sync_mock.return_value = SyncResult(False, "failed", "temporary receiver failure")
        result = process_exemption(exemption.pk)
        self.assertEqual(result.sync_status, MainExamExemption.SYNC_FAILED)
        email_mock.assert_not_called()

        sync_mock.return_value = SyncResult(True, "succeeded", "ready")
        email_mock.return_value = True
        result = process_exemption(exemption.pk, stage="sync")
        self.assertEqual(result.sync_status, MainExamExemption.SYNC_SUCCEEDED)
        self.assertEqual(result.email_status, MainExamExemption.EMAIL_SENT)
        email_mock.assert_called_once()
        account = CentreUserAccount.objects.get(pk=result.centre_account_id)
        self.assertEqual(account.exam_status, "Exempted")
        self.assertIsNone(account.exam_completed_at)
        self.assertFalse(MainExamProgress.objects.filter(user=self.source_user).exists())

    @patch("exam.exemptions.sync_exempted_user")
    def test_preexisting_account_is_reused_without_overwriting_exam_status(self, sync_mock):
        account = ensure_centre_user_account_for_pass(
            self.candidate, self.source_user, username="existing-centre"
        )
        exemption = self.approve().exemption
        sync_mock.return_value = SyncResult(False, "failed", "mocked failure")
        process_exemption(exemption.pk)

        self.assertEqual(CentreUserAccount.objects.count(), 1)
        self.assertEqual(
            MainExamExemption.objects.get(pk=exemption.pk).centre_account_id,
            account.pk,
        )
        self.assertEqual(CentreUserAccount.objects.get(pk=account.pk).exam_status, "Passed")

    @patch("exam.views.main_email_send")
    @patch("exam.exemptions.sync_exempted_user")
    def test_existing_credentials_email_record_prevents_a_duplicate_send(self, sync_mock, email_mock):
        sync_mock.return_value = SyncResult(True, "succeeded", "ready")
        MainExamRegistration.objects.filter(user=self.source_user).update(is_mail_send=True)
        exemption = self.approve().exemption

        result = process_exemption(exemption.pk)

        self.assertEqual(result.email_status, MainExamExemption.EMAIL_SENT)
        self.assertIn("existing", result.email_message)
        email_mock.assert_not_called()

    def test_exemption_payload_is_not_a_fabricated_pass(self):
        exemption = self.approve().exemption
        payload = build_exempted_user_payload(self.candidate, exemption)

        self.assertEqual(payload["exam_status"], "Exempted")
        self.assertEqual(payload["qualification_type"], "main_exam_exemption")
        self.assertNotIn("exam_completed_at", payload)
        self.assertNotIn("marks", payload)

    @patch("exam.views.razorpay.Client")
    def test_candidate_dashboard_shows_exemption_and_separate_fulfilment_statuses(self, razorpay_client):
        razorpay_client.return_value.order.create.return_value = {"id": "local-order"}
        self.approve()
        self.client.force_login(self.source_user)
        response = self.client.get(reverse("exam:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Main Exam Exempted · Centre Approved")
        self.assertContains(response, "Centre account: Pending")
        self.assertContains(response, "SSCEGOV sync: Pending")
        self.assertContains(response, "Email: Pending")
        self.assertNotContains(response, "Start Exam")

    @patch("exam.exemptions.process_exemption")
    def test_super_dashboard_single_and_bulk_routes_are_post_only_and_audited(self, process_mock):
        self.client.force_login(self.approver)
        detail_url = reverse(
            "web:super_exam_exemption_detail", kwargs={"pk": self.candidate.pk}
        )
        response = self.client.get(detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Approve Without Exam")

        bulk_response = self.client.post(
            reverse("web:super_exam_exemption_bulk_approve"),
            {
                "candidate_ids": [str(self.candidate.pk)],
                f"details_verified_{self.candidate.pk}": "on",
                f"eligibility_confirmed_{self.candidate.pk}": "on",
                f"approved_by_name_{self.candidate.pk}": "Bulk Reviewer",
                f"exemption_reason_{self.candidate.pk}": "Bulk reviewed and verified.",
            },
        )
        self.assertEqual(bulk_response.status_code, 302)
        self.assertEqual(MainExamExemption.objects.count(), 1)
        self.assertEqual(
            MainExamExemption.objects.get().approved_by_name, "Bulk Reviewer"
        )
        process_mock.assert_not_called()

    def test_authenticated_non_staff_cannot_open_exemption_dashboard(self):
        self.client.force_login(self.source_user)
        response = self.client.get(reverse("web:super_exam_exemptions"))
        self.assertEqual(response.status_code, 403)
