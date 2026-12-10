from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import IntegrityError
from django.test import RequestFactory, TestCase
from django.utils import timezone

from web.models import CentreUserAccount
from web.super_dashboard_pages import _centre_queryset
from web.views import AdminCentreUserListView

from .local_accounts import (
    LocalCentreUserAccountError,
    ensure_centre_user_account_for_pass,
)
from .models.user_registration import DocumentValidation, TemporaryUser
from .models import MainExamOption, MainExamProgress, MainExamQuestion


class LocalCentreUserAccountTests(TestCase):
    def setUp(self):
        self.user_model = get_user_model()

    def make_candidate(self, **overrides):
        user = self.user_model.objects.create_user(
            username=overrides.pop("username", "source-user"),
            email=overrides.pop("user_email", "source@example.com"),
            password="safe-password",
        )
        values = {
            "user": user,
            "name": "Exam Candidate",
            "mobile": "9876543210",
            "email": "candidate@example.com",
            "state": "Kerala",
            "district": "KOLLAM",
            "panchayat": "Centre One",
            "ward_number": "7",
            "gender": "female",
            "aadhaar_number": "123456789012",
            "address": "Candidate address",
            "local_body": "Panchayath",
        }
        values.update(overrides)
        candidate = TemporaryUser.objects.create(**values)
        DocumentValidation.objects.create(
            user=candidate,
            photo="document-validation/face.jpg",
            aadhaar="document-validation/document.jpg",
            status=DocumentValidation.STATUS_VERIFIED,
        )
        return user, candidate

    def test_passed_exam_creates_local_account_with_source_and_required_values(self):
        user, candidate = self.make_candidate()

        account = ensure_centre_user_account_for_pass(
            candidate, user, username="main-reference"
        )

        self.assertEqual(CentreUserAccount.objects.count(), 1)
        self.assertEqual(account.user_id, user.pk)
        self.assertEqual(account.source_system, "sscentrepreneur")
        self.assertEqual(account.source_candidate_id, candidate.pk)
        self.assertEqual(account.mobile, 9876543210)
        self.assertEqual(account.centre_phone_number, 9876543210)
        self.assertEqual(account.state, "kerala")
        self.assertEqual(account.rural_areas, "panchayat")
        self.assertEqual(account.exam_status, "Passed")

    def test_repeated_pass_callback_is_idempotent_and_preserves_valid_data(self):
        user, candidate = self.make_candidate()
        first = ensure_centre_user_account_for_pass(candidate, user, username="first-ref")
        first.email = "existing@example.com"
        first.save(update_fields=["email"])

        second = ensure_centre_user_account_for_pass(candidate, user, username="second-ref")

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(CentreUserAccount.objects.count(), 1)
        self.assertEqual(second.email, "existing@example.com")
        self.assertEqual(second.username, "first-ref")

    def test_missing_optional_fields_do_not_block_valid_creation(self):
        user, candidate = self.make_candidate(
            another_name="",
            panchayat="",
            ward_number="",
            local_body="",
            address="Address fallback",
        )

        account = ensure_centre_user_account_for_pass(candidate, user)

        self.assertIsNotNone(account.pk)
        self.assertEqual(account.location, "Address fallback")

    def test_invalid_required_data_returns_safe_error_without_a_partial_row(self):
        user, candidate = self.make_candidate(mobile="not-a-mobile")

        with self.assertRaises(LocalCentreUserAccountError):
            ensure_centre_user_account_for_pass(candidate, user)

        self.assertFalse(CentreUserAccount.objects.exists())

    def test_integrity_error_is_not_swallowed_or_left_as_a_partial_account(self):
        user, candidate = self.make_candidate()

        with patch.object(CentreUserAccount, "save", side_effect=IntegrityError):
            with self.assertRaises(LocalCentreUserAccountError):
                ensure_centre_user_account_for_pass(candidate, user)

        self.assertFalse(CentreUserAccount.objects.exists())

    def test_duplicate_source_candidate_does_not_create_a_second_account(self):
        user, candidate = self.make_candidate()
        first = ensure_centre_user_account_for_pass(candidate, user)

        second = ensure_centre_user_account_for_pass(candidate, user)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(CentreUserAccount.objects.filter(source_candidate_id=candidate.pk).count(), 1)

    def test_repeated_pass_post_repairs_a_missing_local_account(self):
        user, candidate = self.make_candidate()
        MainExamProgress.objects.create(
            user=user,
            status="Passed",
            total_questions=50,
            correct_answers=40,
            attempt_number=1,
            completed_at=timezone.now(),
        )
        request = RequestFactory().post("/exam/main-exam/")
        request.user = user
        SessionMiddleware(lambda current_request: None).process_request(request)
        request._messages = FallbackStorage(request)

        from . import views

        response = views.main_exam(request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(CentreUserAccount.objects.filter(user=user).count(), 1)
        self.assertEqual(
            CentreUserAccount.objects.get(user=user).source_candidate_id,
            candidate.pk,
        )

    def test_pass_creates_local_account_even_without_main_exam_registration(self):
        user, candidate = self.make_candidate()
        question = MainExamQuestion.objects.create(question_text="Question")
        option = MainExamOption.objects.create(
            question=question, option="Correct", is_correct=True
        )
        request = RequestFactory().post(
            "/exam/main-exam/", {f"question_{question.pk}": str(option.pk)}
        )
        request.user = user
        SessionMiddleware(lambda current_request: None).process_request(request)
        request.session["exam_questions"] = [question.pk]
        request._messages = FallbackStorage(request)

        from . import views

        with patch.object(views, "main_email_send"), patch.object(
            views,
            "sync_qualified_user",
            return_value=SimpleNamespace(success=True),
        ):
            response = views.main_exam(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(CentreUserAccount.objects.filter(user=user).count(), 1)
        self.assertTrue(TemporaryUser.objects.get(pk=candidate.pk).main_exam_passed)

    def test_new_account_is_visible_in_list_with_existing_filters_intact(self):
        user, candidate = self.make_candidate()
        account = ensure_centre_user_account_for_pass(candidate, user)

        list_view = AdminCentreUserListView()
        list_view.request = RequestFactory().get("/head-office/franchise/list/")
        self.assertIn(account.pk, list_view.get_queryset().values_list("pk", flat=True))

        scoped_request = RequestFactory().get(
            "/super-dashboard/centres/", {"state": "kerala", "status": "pending"}
        )
        self.assertIn(account.pk, _centre_queryset(scoped_request).values_list("pk", flat=True))
