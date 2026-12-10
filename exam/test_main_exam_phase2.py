import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from exam.models import MainExamOption, MainExamProgress, MainExamQuestion
from exam.models.user_registration import DocumentValidation, TemporaryUser
from web.models import CentreUserAccount


class MainExamPhase2Tests(TestCase):
    def make_candidate(self, *, password="candidate-password"):
        user = get_user_model().objects.create_user(
            username="phase2-candidate",
            email="phase2@example.com",
            password=password,
        )
        temp_user = TemporaryUser.objects.create(
            user=user,
            name="Phase Two Candidate",
            mobile="9876543210",
            email=user.email,
            state="Kerala",
            district="Ernakulam",
            local_body="Panchayath",
            panchayat="Sample Panchayat",
            ward_number="1",
            gender="male",
            aadhaar_number="123456789012",
            address="Sample address",
        )
        DocumentValidation.objects.create(
            user=temp_user,
            photo="document-validation/face.jpg",
            aadhaar="document-validation/document.jpg",
            status=DocumentValidation.STATUS_VERIFIED,
        )
        question = MainExamQuestion.objects.create(question_text="Assigned question")
        correct = MainExamOption.objects.create(
            question=question, option="Correct", is_correct=True
        )
        unassigned = MainExamQuestion.objects.create(question_text="Unassigned question")
        unassigned_correct = MainExamOption.objects.create(
            question=unassigned, option="Correct", is_correct=True
        )
        return user, temp_user, question, correct, unassigned, unassigned_correct

    def start_attempt(self, user, question):
        self.client.force_login(user)
        session = self.client.session
        session["exam_questions"] = [question.pk]
        session.save()
        response = self.client.get(reverse("exam:main_exam"))
        self.assertEqual(response.status_code, 200)
        return MainExamProgress.objects.get(user=user, is_active=True)

    def warning(self, attempt, key, reasons, increment=1):
        return self.client.post(
            reverse("exam:main_exam_warning"),
            data=json.dumps(
                {
                    "attempt_id": str(attempt.attempt_id),
                    "warning_key": key,
                    "reasons": reasons,
                    "increment": increment,
                }
            ),
            content_type="application/json",
        )

    def test_warning_state_is_shared_deduplicated_and_closes_on_third_warning(self):
        user, _temp, question, _correct, _unassigned, _unassigned_correct = self.make_candidate()
        attempt = self.start_attempt(user, question)

        first = self.warning(attempt, "event-1", ["multiple_faces"])
        duplicate = self.warning(attempt, "event-1", ["multiple_faces"])
        mixed = self.warning(attempt, "event-2", ["head_or_face_obscured", "both_eyes_closed"])
        final = self.warning(attempt, "event-3", ["speech"])

        self.assertEqual(first.json()["warning_count"], 1)
        self.assertFalse(first.json()["final_warning"])
        self.assertTrue(duplicate.json()["duplicate"])
        self.assertEqual(duplicate.json()["warning_count"], 1)
        self.assertEqual(mixed.json()["warning_count"], 2)
        self.assertTrue(final.json()["final_warning"])
        attempt.refresh_from_db()
        self.assertFalse(attempt.is_active)
        self.assertEqual(attempt.status, "Failed Attempt 1")
        self.assertEqual(attempt.warning_count, 3)
        self.assertEqual(
            set(attempt.warning_reasons),
            {"multiple_faces", "head_or_face_obscured", "both_eyes_closed", "speech"},
        )

    def test_setup_message_is_persisted_without_using_a_warning(self):
        user, _temp, question, _correct, _unassigned, _unassigned_correct = self.make_candidate()
        attempt = self.start_attempt(user, question)

        response = self.warning(
            attempt, "setup-1", ["setup_low_light"], increment=0
        )

        self.assertEqual(response.status_code, 200)
        attempt.refresh_from_db()
        self.assertEqual(attempt.warning_count, 0)
        self.assertIn("setup_low_light", attempt.warning_reasons)
        self.assertIn("setup-1", attempt.warning_event_keys)
        self.assertTrue(attempt.is_active)

    def test_refresh_reuses_server_attempt_and_deadline(self):
        user, _temp, question, _correct, _unassigned, _unassigned_correct = self.make_candidate()
        attempt = self.start_attempt(user, question)
        deadline = attempt.deadline_at
        self.warning(attempt, "refresh-warning", ["multiple_faces"])

        response = self.client.get(reverse("exam:main_exam"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            MainExamProgress.objects.filter(user=user, is_active=True).count(), 1
        )
        refreshed = MainExamProgress.objects.get(pk=attempt.pk)
        self.assertEqual(refreshed.attempt_id, attempt.attempt_id)
        self.assertEqual(refreshed.deadline_at, deadline)
        self.assertEqual(refreshed.warning_count, 1)
        self.assertIn("multiple_faces", refreshed.warning_reasons)
        self.assertContains(response, f'data-attempt-id="{attempt.attempt_id}"')

    def test_submit_grades_only_assigned_questions_and_is_idempotent(self):
        user, temp_user, question, correct, unassigned, unassigned_correct = self.make_candidate()
        temp_user.certificate_paid = True
        temp_user.save(update_fields=["certificate_paid"])
        password_hash = user.password
        attempt = self.start_attempt(user, question)

        with patch("exam.views.main_email_send"), patch(
            "exam.views.sync_qualified_user",
            return_value=SimpleNamespace(success=True),
        ) as sync:
            response = self.client.post(
                reverse("exam:submit_exam"),
                {
                    "attempt_id": str(attempt.attempt_id),
                    f"question_{question.pk}": str(correct.pk),
                    f"question_{unassigned.pk}": str(unassigned_correct.pk),
                },
            )
            repeated = self.client.post(
                reverse("exam:submit_exam"),
                {
                    "attempt_id": str(attempt.attempt_id),
                    f"question_{question.pk}": str(correct.pk),
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["pass_exam"])
        self.assertTrue(repeated.json()["already_finalized"])
        self.assertEqual(MainExamProgress.objects.filter(user=user).count(), 1)
        saved = MainExamProgress.objects.get(user=user)
        self.assertEqual(saved.total_questions, 1)
        self.assertEqual(saved.correct_answers, 1)
        self.assertEqual(saved.status, "Passed")
        temp_user.refresh_from_db()
        self.assertTrue(temp_user.main_exam_passed)
        self.assertTrue(temp_user.certificate_paid)
        self.assertTrue(CentreUserAccount.objects.filter(user=user).exists())
        self.assertEqual(get_user_model().objects.get(pk=user.pk).password, password_hash)
        sync.assert_called_once_with(temp_user)

    def test_three_completed_attempts_refuse_a_fourth(self):
        user, _temp, question, _correct, _unassigned, _unassigned_correct = self.make_candidate()
        for attempt_number in range(1, 4):
            MainExamProgress.objects.create(
                user=user,
                attempt_number=attempt_number,
                total_questions=1,
                correct_answers=0,
                status=f"Failed Attempt {attempt_number}",
            )
        self.client.force_login(user)

        response = self.client.get(reverse("exam:main_exam"))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("exam:dashboard"))
        self.assertEqual(MainExamProgress.objects.filter(user=user).count(), 3)
