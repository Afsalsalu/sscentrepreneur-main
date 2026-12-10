import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from django.urls import reverse
from sib_api_v3_sdk.rest import ApiException

from exam.views import main_email_send
from integrations.services import (
    SyncResult,
    build_exempted_user_payload,
    build_qualified_user_payload,
    sync_exempted_user,
)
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
            status=DocumentValidation.STATUS_VERIFIED,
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
        self.assertEqual(account.exam_status, "Passed")
        self.assertIsNone(account.exam_completed_at)
        self.assertFalse(MainExamProgress.objects.filter(user=self.source_user).exists())

    @patch("exam.views._get_brevo_transactional_emails_api")
    @patch("exam.exemptions.sync_exempted_user")
    def test_approval_and_retry_email_use_working_transport_and_reuse_credentials(
        self, sync_mock, brevo_factory
    ):
        sync_mock.return_value = SyncResult(True, "succeeded", "ready", 200)
        api_instance = brevo_factory.return_value
        api_instance.send_transac_email.side_effect = [
            ApiException("temporary failure"),
            {"messageId": "stubbed"},
        ]

        with self.captureOnCommitCallbacks(execute=True):
            outcome = self.approve(schedule_processing=True)

        exemption = MainExamExemption.objects.get(pk=outcome.exemption.pk)
        account = CentreUserAccount.objects.get(pk=exemption.centre_account_id)
        original_account_id = account.pk
        original_password_hash = self.source_user.password
        original_username = self.source_user.username
        self.assertEqual(exemption.email_status, MainExamExemption.EMAIL_FAILED)
        self.assertEqual(api_instance.send_transac_email.call_count, 1)

        result = process_exemption(exemption.pk, stage="email")

        self.assertEqual(result.email_status, MainExamExemption.EMAIL_SENT)
        self.assertEqual(api_instance.send_transac_email.call_count, 2)
        self.assertEqual(CentreUserAccount.objects.get().pk, original_account_id)
        self.assertEqual(self.source_user.password, original_password_hash)
        self.assertEqual(self.source_user.username, original_username)
        self.assertTrue(
            MainExamRegistration.objects.get(user=self.source_user).is_mail_send
        )
        self.assertFalse(MainExamProgress.objects.filter(user=self.source_user).exists())

    @patch("exam.views._get_brevo_transactional_emails_api")
    def test_normal_main_exam_credentials_use_working_brevo_transport(self, brevo_factory):
        account = ensure_centre_user_account_for_pass(
            self.candidate, self.source_user, username="main-centre"
        )
        api_instance = brevo_factory.return_value
        api_instance.send_transac_email.return_value = {"messageId": "stubbed"}

        self.assertTrue(main_email_send(account))

        brevo_factory.assert_called_once_with()
        api_instance.send_transac_email.assert_called_once()
        email_data = api_instance.send_transac_email.call_args.args[0]
        self.assertEqual(email_data.to, [{"email": self.candidate.email}])
        self.assertIn(f"Username:</strong> {account.user.username}", email_data.html_content)
        self.assertIn(f"Password:</strong> {account.mobile}", email_data.html_content)

    @patch("exam.views._get_brevo_transactional_emails_api")
    def test_main_exam_credentials_logs_safe_brevo_error_details(self, brevo_factory):
        account = ensure_centre_user_account_for_pass(
            self.candidate, self.source_user, username="main-centre"
        )
        api_instance = brevo_factory.return_value
        cases = (
            (
                400,
                '{"code":"invalid_parameter\\nsecret","message":"do-not-log"}',
                "400",
                "invalid_parameter_secret",
                "do-not-log",
            ),
            (None, "", "unavailable", "unavailable", ""),
            (502, "not-json", "502", "unavailable", "not-json"),
        )

        for status, body, expected_status, expected_code, forbidden_text in cases:
            with self.subTest(status=status, body=body):
                api_exception = ApiException(status=status, reason="Brevo failure")
                api_exception.body = body
                api_instance.send_transac_email.side_effect = api_exception

                with self.assertLogs("exam.views", level="WARNING") as captured:
                    self.assertFalse(main_email_send(account))

                log_message = "\n".join(captured.output)
                self.assertIn(f"http_status={expected_status}", log_message)
                self.assertIn(f"brevo_error_code={expected_code}", log_message)
                self.assertIn("error_type=ApiException", log_message)
                self.assertNotIn("candidate@example.com", log_message)
                if forbidden_text:
                    self.assertNotIn(forbidden_text, log_message)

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

    def test_exemption_payload_uses_receiver_qualification_contract(self):
        exemption = self.approve().exemption
        payload = build_exempted_user_payload(self.candidate, exemption)

        self.assertEqual(payload["exam_status"], "Passed")
        self.assertEqual(payload["qualification_type"], "main_exam_exemption")
        self.assertEqual(payload["approved_at"], exemption.approved_at.isoformat())
        self.assertTrue(timezone.is_aware(exemption.approved_at))
        self.assertEqual(
            payload["exemption_metadata"],
            {
                "reason": exemption.exemption_reason,
                "reference": f"sscentrepreneur:main-exam-exemption:{exemption.pk}",
                "approved_by": exemption.approved_by_name,
            },
        )
        self.assertNotIn("exam_completed_at", payload)
        self.assertNotIn("marks", payload)
        self.assertNotIn("exemption", payload)

    def test_normal_pass_payload_keeps_recorded_completion_and_no_exemption_type(self):
        completed_at = timezone.now() - timedelta(hours=2)
        MainExamProgress.objects.create(
            user=self.source_user,
            status="Passed",
            total_questions=10,
            correct_answers=8,
            attempt_number=1,
            completed_at=completed_at,
        )

        payload = build_qualified_user_payload(self.candidate)

        self.assertEqual(payload["exam_status"], "Passed")
        self.assertEqual(payload["exam_completed_at"], completed_at.isoformat())
        self.assertNotIn("qualification_type", payload)
        self.assertNotIn("exemption_metadata", payload)

    @override_settings(
        SSCEGOV_SYNC_ENDPOINT="https://receiver.example.test/sync",
        SSCEGOV_INTEGRATION_API_KEY="test-api-key",
        SSCEGOV_INTEGRATION_HMAC_SECRET="test-hmac-secret",
    )
    @patch("integrations.services.requests.post")
    def test_exemption_sync_requires_actual_receiver_confirmation(self, post_mock):
        exemption = self.approve().exemption
        post_mock.return_value.status_code = 200

        for response_data, expected_message in (
            ({"ok": True, "account_ready": True}, "valid centre_user_id"),
            ({"ok": True, "account_ready": False, "centre_user_id": 41}, "readiness"),
            ({"ok": False, "account_ready": True, "centre_user_id": 41}, "confirm"),
        ):
            post_mock.return_value.json.return_value = response_data
            result = sync_exempted_user(self.candidate, exemption)
            self.assertFalse(result.success)
            self.assertIn(expected_message, result.message)

        post_mock.return_value.json.return_value = {
            "ok": True,
            "account_ready": True,
            "centre_user_id": 41,
        }
        result = sync_exempted_user(self.candidate, exemption)

        self.assertTrue(result.success)
        self.assertEqual(result.http_status, 200)
        request_payload = json.loads(post_mock.call_args.kwargs["data"])
        self.assertEqual(request_payload["qualification_type"], "main_exam_exemption")
        self.assertEqual(
            post_mock.call_args.kwargs["headers"]["X-SSCEGOV-Idempotency-Key"],
            f"sscentrepreneur:main-exam-exemption:{exemption.pk}",
        )

    @override_settings(
        SSCEGOV_SYNC_ENDPOINT="https://receiver.example.test/sync",
        SSCEGOV_INTEGRATION_API_KEY="test-api-key",
        SSCEGOV_INTEGRATION_HMAC_SECRET="test-hmac-secret",
    )
    @patch("exam.views.main_email_send", return_value=True)
    @patch("integrations.services.requests.post")
    def test_invalid_receiver_response_does_not_complete_sync_or_send_email(
        self, post_mock, email_mock
    ):
        exemption = self.approve().exemption
        post_mock.return_value.status_code = 200
        post_mock.return_value.json.return_value = {
            "ok": True,
            "account_ready": False,
            "centre_user_id": 41,
        }

        result = process_exemption(exemption.pk)

        self.assertEqual(result.sync_status, MainExamExemption.SYNC_FAILED)
        self.assertEqual(result.email_status, MainExamExemption.EMAIL_PENDING)
        email_mock.assert_not_called()

    @patch("exam.views.main_email_send", return_value=True)
    @patch("exam.exemptions.sync_exempted_user")
    def test_repeated_exemption_request_reuses_account_and_email(self, sync_mock, email_mock):
        sync_mock.return_value = SyncResult(True, "succeeded", "ready", 200)
        first = self.approve().exemption

        process_exemption(first.pk)
        second = self.approve(approved_by_name="Second click")
        process_exemption(second.exemption.pk)

        self.assertEqual(first.pk, second.exemption.pk)
        self.assertEqual(CentreUserAccount.objects.filter(user=self.source_user).count(), 1)
        self.assertEqual(MainExamProgress.objects.filter(user=self.source_user).count(), 0)
        self.assertEqual(email_mock.call_count, 1)
        self.assertEqual(sync_mock.call_count, 1)

    @patch("exam.exemptions.sync_exempted_user")
    def test_admin_marks_exemption_as_passed_and_approved_without_exam(self, sync_mock):
        sync_mock.return_value = SyncResult(True, "succeeded", "ready", 200)
        exemption = self.approve().exemption
        process_exemption(exemption.pk)
        account = CentreUserAccount.objects.get()
        account_admin = admin.site._registry[CentreUserAccount]

        self.assertEqual(account_admin.qualification_status(account), "Passed")
        self.assertEqual(account_admin.qualified_by(account), "Approved Without Exam")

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
        list_response = self.client.get(reverse("web:super_exam_exemptions"))
        self.assertContains(list_response, "super-exemption-table")
        self.assertContains(list_response, "Bulk approval review")
        detail_url = reverse(
            "web:super_exam_exemption_detail", kwargs={"pk": self.candidate.pk}
        )
        response = self.client.get(detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Approve Without Exam")
        self.assertContains(response, "Required confirmations")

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
