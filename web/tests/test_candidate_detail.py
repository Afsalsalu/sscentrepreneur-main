from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from exam.models.user_registration import TemporaryUser, UserRegistration


class SuperCandidateDetailDistrictTests(TestCase):
    def setUp(self):
        admin = get_user_model().objects.create_superuser(
            username="district-admin", email="admin@example.com", password="test-pass"
        )
        self.client.force_login(admin)

    def _create(self, model, district):
        return model.objects.create(
            name="Test Candidate",
            mobile="9000000001",
            email="candidate@example.com",
            state="Kerala",
            district=district,
            panchayat="Test Panchayat",
            ward_number="1",
            aadhaar_number="000000000001",
            address="Test address",
        )

    def _assert_district(self, record, source, expected):
        url = reverse("web:super_candidate_detail", args=[record.pk])
        response = self.client.get(url, {"source": source})
        self.assertContains(response, f"<dt>District</dt><dd>{expected}</dd>", html=True)

    def test_temporary_candidate_shows_district(self):
        record = self._create(TemporaryUser, "Ernakulam")
        self._assert_district(record, "temporary", "Ernakulam")

    def test_temporary_candidate_without_district_shows_dash(self):
        record = self._create(TemporaryUser, "")
        self._assert_district(record, "temporary", "—")

    def test_registration_candidate_still_shows_district(self):
        record = self._create(UserRegistration, "Thrissur")
        self._assert_district(record, "registration", "Thrissur")
