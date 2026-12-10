from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from exam.models import DocumentValidation, TemporaryUser

AADHAAR = "987654321098"


class ManualDocumentApprovalTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.superuser = users.create_superuser(
            username="manual-admin", email="admin@example.com", password="test-pass"
        )
        self.staff = users.create_user(
            username="manual-staff", password="test-pass", is_staff=True
        )
        self.plain = users.create_user(username="manual-plain", password="test-pass")
        self.candidate_user = users.create_user(username="candidate", password="test-pass")
        self.candidate = TemporaryUser.objects.create(
            user=self.candidate_user,
            name="Manual Candidate",
            mobile="9000000002",
            email="candidate@example.com",
            state="Kerala",
            district="Ernakulam",
            panchayat="Test Panchayat",
            ward_number="1",
            aadhaar_number=AADHAAR,
            address="Test address",
            payment=True,
        )
        self.validation = DocumentValidation.objects.create(
            user=self.candidate,
            photo="document_validation/face.jpg",
            aadhaar="document_validation/document.jpg",
            status=DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED,
            status_reason="verifier_unavailable",
        )
        self.url = reverse(
            "web:super_document_validation_decision", args=[self.candidate.pk]
        )
        self.list_url = reverse("web:super_document_validations")
        self.detail_url = (
            reverse("web:super_candidate_detail", args=[self.candidate.pk])
            + "?source=temporary"
        )

    def _post(self, user, decision="manual_approve", confirm=True, follow=False):
        self.client.force_login(user)
        data = {"decision": decision}
        if confirm:
            data["confirm_checks"] = "on"
        return self.client.post(self.url, data, follow=follow)

    def _assert_unchanged(self, status=DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED):
        self.validation.refresh_from_db()
        self.assertEqual(self.validation.status, status)
        self.assertEqual(self.validation.status_reason, "verifier_unavailable")
        self.assertIsNone(self.validation.reviewed_by)
        self.assertIsNone(self.validation.reviewed_at)

    def _assert_approved_by(self, user):
        self.validation.refresh_from_db()
        self.assertEqual(self.validation.status, DocumentValidation.STATUS_MANUAL_VERIFIED)
        self.assertEqual(self.validation.status_reason, "manual_staff_verified")
        self.assertEqual(self.validation.reviewed_by, user)
        self.assertIsNotNone(self.validation.reviewed_at)
        self.assertIsNone(self.validation.signature_verified_at)

    def test_superuser_can_approve_manually(self):
        self._post(self.superuser)
        self._assert_approved_by(self.superuser)

    def test_staff_can_approve_manually(self):
        self._post(self.staff)
        self._assert_approved_by(self.staff)

    def test_missing_confirmation_is_rejected(self):
        self._post(self.staff, confirm=False)
        self._assert_unchanged()

    def test_non_staff_is_rejected(self):
        self.assertEqual(self._post(self.plain).status_code, 403)
        self._assert_unchanged()

    def test_staff_cannot_use_other_decisions(self):
        for decision in ("verify", "rescan"):
            self.assertEqual(self._post(self.staff, decision).status_code, 403)
        self._assert_unchanged()

    def test_wrong_status_is_rejected(self):
        self.validation.status = DocumentValidation.STATUS_PENDING
        self.validation.save(update_fields=["status"])
        self._post(self.superuser)
        self._assert_unchanged(DocumentValidation.STATUS_PENDING)

    def test_pages_show_control_without_identity_data(self):
        for user in (self.superuser, self.staff):
            self.client.force_login(user)
            for url in (self.list_url, reverse("web:super_exam_documents"), self.detail_url):
                response = self.client.get(url)
                self.assertContains(response, "Approve (manual)")
                self.assertContains(response, 'name="confirm_checks"')
                self._assert_no_identity_data(response)
                if user.is_superuser:
                    self.assertContains(response, 'value="rescan"')
                else:
                    self.assertNotContains(response, 'value="rescan"')

    def test_response_after_approval_has_no_identity_data(self):
        response = self._post(self.staff, follow=True)
        self.assertEqual(response.status_code, 200)
        self._assert_no_identity_data(response)

    def _assert_no_identity_data(self, response):
        self.assertNotContains(response, AADHAAR)
        self.assertNotContains(response, "document_validation/")

    def test_approval_unlocks_candidate_and_survives_rescan(self):
        self._post(self.superuser)
        self.client.force_login(self.candidate_user)
        response = self.client.get(reverse("exam:document_validation"))
        self.assertRedirects(
            response, reverse("exam:main_exam"), fetch_redirect_response=False
        )
        response = self.client.get(reverse("exam:main_exam"))
        self.assertNotEqual(response.headers.get("Location"), reverse("exam:document_validation"))
