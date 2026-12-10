import base64
import json
import shutil
import tempfile
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .aadhaar_secure_qr import AadhaarQrIdentity, AadhaarSecureQrInvalid
from .models import DocumentValidation, MainExamQuestion
from .models.user_registration import TemporaryUser


class DocumentValidationFlowTests(TestCase):
    image_data_url = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )

    def setUp(self):
        self.media_root = tempfile.mkdtemp(prefix="document-validation-")
        self.media_override = override_settings(MEDIA_ROOT=self.media_root)
        self.media_override.enable()
        self.user = get_user_model().objects.create_user(
            username="document-candidate",
            password="candidate-password",
        )
        self.candidate = TemporaryUser.objects.create(
            user=self.user,
            name="Candidate One",
            mobile="9876543210",
            email="candidate@example.com",
            state="Kerala",
            district="Ernakulam",
            panchayat="Sample Centre",
            ward_number="1",
            gender="female",
            aadhaar_number="123456789012",
            date_of_birth=date(1990, 1, 2),
            address="Sample address",
            payment=True,
        )
        self.client.force_login(self.user)

    def tearDown(self):
        self.media_override.disable()
        shutil.rmtree(self.media_root, ignore_errors=True)

    def scan_payload(self, *, qr=b"synthetic-secure-qr"):
        return json.dumps(
            {
                "consent": True,
                "consent_version": "aadhaar-secure-qr-v1",
                "face_image": self.image_data_url,
                "document_image": self.image_data_url,
                "qr_payload": base64.b64encode(qr).decode("ascii"),
            }
        )

    def post_scan(self, *, qr=b"synthetic-secure-qr"):
        return self.client.post(
            reverse("exam:document_validation_scan"),
            data=self.scan_payload(qr=qr),
            content_type="application/json",
        )

    @patch("exam.document_validation.verify_secure_qr_payload")
    @override_settings(AADHAAR_SECURE_QR_AUTO_COMPLETE=True)
    def test_matching_signed_scan_verifies_and_duplicate_is_idempotent(self, verifier):
        verifier.return_value = AadhaarQrIdentity(
            last_four="9012", name="Candidate One", dob="1990-01-02"
        )

        first = self.post_scan()
        duplicate = self.post_scan(qr=b"different-duplicate")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["status"], DocumentValidation.STATUS_VERIFIED)
        self.assertEqual(duplicate.json()["status"], DocumentValidation.STATUS_VERIFIED)
        verifier.assert_called_once_with(b"synthetic-secure-qr")
        validation = DocumentValidation.objects.get(user=self.candidate)
        self.assertEqual(validation.scan_attempts, 1)
        self.assertIsNotNone(validation.signature_verified_at)
        self.assertNotIn("synthetic-secure-qr", str(validation.__dict__))

    @patch("exam.document_validation.verify_secure_qr_payload", side_effect=AadhaarSecureQrInvalid())
    def test_invalid_signature_and_ordinary_qr_require_rescan(self, verifier):
        response = self.post_scan(qr=b"ordinary-qr-content")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], DocumentValidation.STATUS_RESCAN_REQUIRED)
        self.assertEqual(response.json()["reason"], "invalid_signature")
        self.assertEqual(DocumentValidation.objects.get(user=self.candidate).scan_attempts, 1)
        verifier.assert_called_once()

    @patch("exam.document_validation.verify_secure_qr_payload")
    def test_last_four_mismatch_requires_rescan(self, verifier):
        verifier.return_value = AadhaarQrIdentity(
            last_four="0000", name="Candidate One", dob="1990"
        )

        response = self.post_scan()

        self.assertEqual(response.json()["status"], DocumentValidation.STATUS_RESCAN_REQUIRED)
        self.assertEqual(response.json()["reason"], "last_four_mismatch")

    @patch("exam.document_validation.verify_secure_qr_payload")
    def test_name_difference_routes_to_staff_review(self, verifier):
        verifier.return_value = AadhaarQrIdentity(
            last_four="9012", name="Different Person", dob="1990"
        )

        response = self.post_scan()

        self.assertEqual(response.json()["status"], DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED)
        validation = DocumentValidation.objects.get(user=self.candidate)
        self.assertEqual(validation.status_reason, "name_mismatch")
        self.assertIsNotNone(validation.signature_verified_at)

    @patch("exam.document_validation.verify_secure_qr_payload")
    def test_dob_difference_preserves_year_only_precision_and_routes_to_staff_review(self, verifier):
        verifier.return_value = AadhaarQrIdentity(
            last_four="9012", name="Candidate One", dob="1991"
        )

        response = self.post_scan()

        self.assertEqual(response.json()["status"], DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED)
        self.assertEqual(response.json()["reason"], "dob_mismatch")

    @patch("exam.document_validation.verify_secure_qr_payload")
    def test_unavailable_verifier_routes_to_staff_review_without_auto_completion(self, verifier):
        from .aadhaar_secure_qr import AadhaarSecureQrVerifierUnavailable

        verifier.side_effect = AadhaarSecureQrVerifierUnavailable()

        response = self.post_scan()

        self.assertEqual(response.json()["status"], DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED)
        self.assertEqual(response.json()["reason"], "verifier_unavailable")

    def test_unreadable_qr_can_submit_both_captures_for_staff_review(self):
        response = self.client.post(
            reverse("exam:document_validation_scan"),
            data=self.scan_payload(qr=b""),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["status"],
            DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED,
        )
        validation = DocumentValidation.objects.get(user=self.candidate)
        self.assertEqual(validation.status_reason, "qr_unreadable")
        self.assertFalse(bool(validation.signature_verified_at))

    def test_invalid_input_and_unauthorized_access_are_rejected(self):
        invalid = self.client.post(
            reverse("exam:document_validation_scan"),
            data=json.dumps({"consent": True}),
            content_type="application/json",
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertFalse(DocumentValidation.objects.filter(user=self.candidate).exists())

        self.client.logout()
        unauthorized = self.client.post(
            reverse("exam:document_validation_scan"),
            data=self.scan_payload(),
            content_type="application/json",
        )
        self.assertEqual(unauthorized.status_code, 302)
        self.assertIn("login", unauthorized.url)

    def test_scan_requires_csrf(self):
        self.client.handler.enforce_csrf_checks = True
        response = self.client.post(
            reverse("exam:document_validation_scan"),
            data=self.scan_payload(),
            content_type="application/json",
        )
        self.client.handler.enforce_csrf_checks = False

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("exam:entrepreneur_userlogin"))

    @patch("exam.document_validation.verify_secure_qr_payload")
    def test_superuser_can_audit_staff_review_and_non_superuser_cannot(self, verifier):
        verifier.return_value = AadhaarQrIdentity(
            last_four="9012", name="Different Person", dob="1990"
        )
        self.post_scan()
        decision_url = reverse(
            "web:super_document_validation_decision", kwargs={"pk": self.candidate.pk}
        )

        denied = self.client.post(decision_url, {"decision": "verify"})
        self.assertEqual(denied.status_code, 403)

        reviewer = get_user_model().objects.create_superuser(
            username="document-reviewer", password="reviewer-password"
        )
        self.client.force_login(reviewer)
        approved = self.client.post(decision_url, {"decision": "verify"})

        self.assertEqual(approved.status_code, 302)
        validation = DocumentValidation.objects.get(user=self.candidate)
        self.assertEqual(validation.status, DocumentValidation.STATUS_VERIFIED)
        self.assertEqual(validation.reviewed_by_id, reviewer.pk)
        self.assertIsNotNone(validation.reviewed_at)

        MainExamQuestion.objects.create(question_text="Staff-approved entry question")
        self.client.force_login(self.user)
        session = self.client.session
        session["exam_questions"] = list(
            MainExamQuestion.objects.values_list("pk", flat=True)
        )
        session.save()
        main_exam = self.client.get(reverse("exam:main_exam"))
        self.assertEqual(main_exam.status_code, 200)

    def test_main_exam_requires_verified_document(self):
        response = self.client.get(reverse("exam:main_exam"))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("exam:document_validation"))

    def test_document_validation_page_exposes_three_step_camera_flow(self):
        response = self.client.get(reverse("exam:document_validation"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Capture photo")
        self.assertContains(response, "Hold the Aadhaar QR code inside the frame.")
        self.assertContains(response, "QR detected. Verifying")
        self.assertContains(response, "web/js/vendor/zxing-browser.min.js")
