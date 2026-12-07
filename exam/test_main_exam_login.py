from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from exam.models.user_registration import MainExamRegistration


class MainExamLoginTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.candidate = user_model.objects.create_user(
            username="candidate-login",
            password="account-password",
        )
        self.other_candidate = user_model.objects.create_user(
            username="other-candidate",
            password="account-password",
        )
        self.registration = MainExamRegistration.objects.create(
            user=self.candidate,
            username="00012345",
            password="exam-password",
            mobile="9000000001",
        )
        MainExamRegistration.objects.create(
            user=self.other_candidate,
            username="00054321",
            password="other-exam-password",
            mobile="9000000002",
        )
        self.url = reverse("exam:main_exam_login")

    def post(self, username="00012345", password="exam-password"):
        return self.client.post(
            self.url,
            {"username": username, "password": password},
        )

    def test_missing_fields_show_field_specific_errors(self):
        self.client.force_login(self.candidate)

        response = self.post(username="", password="")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter your Main Exam username.")
        self.assertContains(response, "Enter your Main Exam password.")

    def test_unknown_username_is_rejected_without_traceback(self):
        self.client.force_login(self.candidate)

        response = self.post(username="00099999")

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "This username does not match your Main Exam registration.",
        )
        self.assertContains(response, 'value="00099999"')

    def test_wrong_password_is_rejected_and_password_is_not_echoed(self):
        self.client.force_login(self.candidate)

        response = self.post(password="wrong-password")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Incorrect Main Exam password.")
        self.assertNotContains(response, "wrong-password")

    def test_username_for_another_candidate_is_rejected(self):
        self.client.force_login(self.candidate)

        response = self.post(username="00054321", password="other-exam-password")

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "This username does not match your Main Exam registration.",
        )

    def test_valid_login_redirects_to_document_validation(self):
        self.client.force_login(self.candidate)

        response = self.post()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("exam:document_validation"))

    def test_unauthenticated_invalid_credentials_use_combined_message(self):
        response = self.post(username="00099999", password="wrong-password")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Incorrect Main Exam username or password")
