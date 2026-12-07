from datetime import datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from exam.models import ExamCategory, Question
from exam.models.user_registration import UserRegistration


class SuperUserDashboardAccessTests(TestCase):
    static_route_names = (
        "super_dashboard",
        "super_profile",
        "super_change_password",
        "super_activity",
        "super_centres",
        "super_centres_active",
        "super_centres_inactive",
        "super_centres_pending",
        "super_exam_registrations",
        "super_exam_candidates",
        "super_temporary_candidates",
        "super_main_exam",
        "super_main_progress",
        "super_tec_progress",
        "super_exam_documents",
        "super_document_validations",
        "super_exam_validations",
        "super_exam_certificates",
        "super_exam_categories",
        "super_exam_category_add",
        "super_questions",
        "super_question_add",
        "super_main_questions",
        "super_main_question_add",
        "super_exam_resources",
        "super_resource_add",
        "super_exam_payments",
        "super_registration_states",
        "super_registration_state_add",
        "super_registration_districts",
        "super_registration_district_add",
        "super_registration_panchayats",
        "super_registration_panchayat_add",
        "super_payments",
        "super_registration_payments",
        "super_certificate_payments",
        "super_wallet_transactions",
        "super_states",
        "super_services",
        "super_downloads",
        "super_online_classes",
        "super_announcements",
        "super_reports",
        "super_centre_report",
        "super_exam_report",
        "super_payment_report",
        "super_integrations",
        "super_settings",
    )

    def setUp(self):
        self.client = Client()
        self.dashboard_url = reverse("web:super_dashboard")
        self.user_model = get_user_model()

    def test_anonymous_user_is_sent_to_login(self):
        response = self.client.get(self.dashboard_url)

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_non_superuser_receives_forbidden(self):
        user = self.user_model.objects.create_user(
            username="ordinary-dashboard-user", password="safe-password"
        )
        self.client.force_login(user)

        response = self.client.get(self.dashboard_url)

        self.assertEqual(response.status_code, 403)

    def test_superuser_can_access_dashboard(self):
        user = self.user_model.objects.create_superuser(
            username="dashboard-superuser", password="safe-password"
        )
        self.client.force_login(user)

        response = self.client.get(self.dashboard_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "web/super_dashboard/dashboard.html")
        self.assertIn("kpi_cards", response.context)

    def test_empty_database_renders_safe_empty_states(self):
        user = self.user_model.objects.create_superuser(
            username="empty-dashboard-superuser", password="safe-password"
        )
        self.client.force_login(user)

        response = self.client.get(self.dashboard_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["recent_activity"], [])
        self.assertEqual(response.context["recent_centres"], [])
        self.assertEqual(response.context["registration_chart"]["series"][0]["data"], [0] * 30)

    def test_every_static_super_dashboard_route_is_protected_and_renders_empty_database(self):
        urls = {name: reverse(f"web:{name}") for name in self.static_route_names}

        for name, url in urls.items():
            with self.subTest(route=name, access="anonymous"):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/login/", response["Location"])

        user = self.user_model.objects.create_user(
            username="ordinary-route-user", password="safe-password"
        )
        self.client.force_login(user)
        for name, url in urls.items():
            with self.subTest(route=name, access="non-superuser"):
                self.assertEqual(self.client.get(url).status_code, 403)

        user.is_superuser = True
        user.save(update_fields=["is_superuser"])
        for name, url in urls.items():
            with self.subTest(route=name, access="superuser"):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "head-office/")

    def test_exam_operation_route_family_is_stable(self):
        expected = {
            "super_exam_candidates": "/super-dashboard/exams/candidates/",
            "super_temporary_candidates": "/super-dashboard/exams/temporary-candidates/",
            "super_document_validations": "/super-dashboard/exams/document-validations/",
            "super_exam_validations": "/super-dashboard/exams/exam-validations/",
            "super_main_progress": "/super-dashboard/exams/main-progress/",
            "super_tec_progress": "/super-dashboard/exams/tec-progress/",
            "super_exam_categories": "/super-dashboard/exams/categories/",
            "super_questions": "/super-dashboard/exams/questions/",
            "super_main_questions": "/super-dashboard/exams/main-questions/",
            "super_exam_resources": "/super-dashboard/exams/resources/",
            "super_exam_payments": "/super-dashboard/exams/payments/",
            "super_registration_states": "/super-dashboard/exams/locations/states/",
            "super_registration_districts": "/super-dashboard/exams/locations/districts/",
            "super_registration_panchayats": "/super-dashboard/exams/locations/panchayats/",
        }
        self.assertEqual({name: reverse(f"web:{name}") for name in expected}, expected)

    def test_dynamic_detail_routes_resolve_without_exposing_legacy_pages(self):
        centre_url = reverse("web:super_centre_detail", kwargs={"pk": 1})
        candidate_url = reverse("web:super_candidate_detail", kwargs={"pk": 1})
        self.assertEqual(centre_url, "/super-dashboard/centres/1/")
        self.assertEqual(candidate_url, "/super-dashboard/exams/candidates/1/")

        user = self.user_model.objects.create_superuser(
            username="route-superuser", password="safe-password"
        )
        self.client.force_login(user)
        overview = self.client.get(self.dashboard_url)
        self.assertEqual(overview.status_code, 200)
        self.assertNotContains(overview, "head-office/")
        self.assertContains(overview, "/super-dashboard/centres/")

    def test_invalid_custom_date_range_falls_back_without_error(self):
        user = self.user_model.objects.create_superuser(
            username="date-filter-superuser", password="safe-password"
        )
        self.client.force_login(user)

        response = self.client.get(
            self.dashboard_url,
            {"range": "custom", "from": "not-a-date", "to": "2026-11-18"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["date_filter"]["key"], "30d")
        self.assertTrue(response.context["date_filter_error"])

    def test_today_date_filter_limits_registration_trend(self):
        user = self.user_model.objects.create_superuser(
            username="trend-filter-superuser", password="safe-password"
        )
        today = timezone.now().astimezone(ZoneInfo("Asia/Kolkata")).date()
        candidate = UserRegistration.objects.create(
            user=user,
            name="Today Candidate",
            mobile="9000000001",
            email="today-candidate@example.com",
            state="Kerala",
            district="Ernakulam",
            panchayat="Kochi",
            ward_number="1",
            gender="male",
            aadhaar_number="123456789012",
            address="Test address",
        )
        UserRegistration.objects.filter(pk=candidate.pk).update(
            registration_date=timezone.make_aware(datetime.combine(today, time(hour=9)), ZoneInfo("Asia/Kolkata"))
        )
        self.client.force_login(user)

        response = self.client.get(self.dashboard_url, {"range": "today"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["date_filter"]["key"], "today")
        self.assertEqual(response.context["registration_chart"]["series"][0]["data"], [1])

    def test_superuser_can_create_category_and_question_inside_dashboard(self):
        user = self.user_model.objects.create_superuser(
            username="exam-crud-superuser", password="safe-password"
        )
        self.client.force_login(user)

        response = self.client.post(
            reverse("web:super_exam_category_add"),
            {"name": "TEC Basics", "slug": ""},
        )
        self.assertRedirects(response, reverse("web:super_exam_categories"), fetch_redirect_response=False)
        category = ExamCategory.objects.get(name="TEC Basics")

        response = self.client.post(
            reverse("web:super_question_add"),
            {
                "exam_category": category.pk,
                "question": "Which option is correct?",
                "slug": "",
                "options-TOTAL_FORMS": "4",
                "options-INITIAL_FORMS": "0",
                "options-MIN_NUM_FORMS": "0",
                "options-MAX_NUM_FORMS": "1000",
                "options-0-option": "Correct answer",
                "options-0-is_correct": "on",
                "options-1-option": "Incorrect answer",
            },
        )
        self.assertRedirects(response, reverse("web:super_questions"), fetch_redirect_response=False)
        question = Question.objects.get(question="Which option is correct?")
        self.assertEqual(question.options.count(), 2)


class SuperUserLoginRedirectTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user_model = get_user_model()
        self.superuser = self.user_model.objects.create_superuser(
            username="login-superuser", password="safe-password"
        )

    def _post_login(self, next_url=None, user=None):
        user = user or self.superuser
        post_data = {
            "username": user.username,
            "password": "safe-password",
            "captcha": "passed",
        }
        if next_url is not None:
            post_data["next"] = next_url

        with patch("web.views.LoginForm") as login_form_class, patch(
            "web.views.authenticate", return_value=user
        ), patch("web.views.login"):
            login_form = login_form_class.return_value
            login_form.is_valid.return_value = True
            login_form.cleaned_data = {
                "username": user.username,
                "password": "safe-password",
                "captcha": "passed",
            }
            return self.client.post(reverse("web:login_view"), post_data)

    def test_superuser_without_next_opens_new_dashboard(self):
        response = self._post_login()

        self.assertRedirects(response, reverse("web:super_dashboard"), fetch_redirect_response=False)

    def test_superuser_uses_safe_internal_next_url(self):
        response = self._post_login("/super-dashboard/")

        self.assertRedirects(response, "/super-dashboard/", fetch_redirect_response=False)

    def test_superuser_rejects_external_next_url(self):
        response = self._post_login("https://evil.example/super-dashboard/")

        self.assertRedirects(response, reverse("web:super_dashboard"), fetch_redirect_response=False)

    def test_non_superuser_keeps_existing_role_redirect(self):
        centre_user = self.user_model.objects.create_user(
            username="login-centre-user",
            password="safe-password",
            usertype="centre",
        )

        response = self._post_login("/super-dashboard/", user=centre_user)

        self.assertRedirects(
            response,
            reverse("web:centre_dashboard"),
            fetch_redirect_response=False,
        )

    def test_login_form_preserves_next_query_parameter(self):
        response = self.client.get(
            reverse("web:login_view"),
            {"next": "/super-dashboard/"},
        )

        self.assertContains(
            response,
            'name="next" value="/super-dashboard/"',
            html=False,
        )
