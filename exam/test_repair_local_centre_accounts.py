from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from exam.models import MainExamProgress
from exam.models.user_registration import MainExamRegistration, TemporaryUser
from web.models import CentreUserAccount


class RepairLocalCentreAccountsCommandTests(TestCase):
    def make_candidate(self, *, username, email, passed=True):
        sequence = TemporaryUser.objects.count() + 1
        user = get_user_model().objects.create_user(
            username=username,
            email=email,
            password="current-login-password",
        )
        candidate = TemporaryUser.objects.create(
            user=user,
            name="Exam Candidate",
            mobile=f"987654{sequence:04d}",
            email=email,
            state="Kerala",
            district="Ernakulam",
            local_body="Panchayath",
            panchayat="Sample Panchayat",
            ward_number="1",
            gender="male",
            aadhaar_number=f"1234567890{sequence:02d}",
            address="Sample address",
            payment=True,
            certificate_paid=True,
            certificate_downloaded=True,
        )
        if passed:
            MainExamProgress.objects.create(
                user=user,
                attempt_number=1,
                correct_answers=8,
                total_questions=10,
                status="Passed",
            )
        MainExamRegistration.objects.create(
            user=user,
            username=f"registration-{username}",
            password="registration-password",
            mobile=candidate.mobile,
        )
        return user, candidate

    def test_repeated_pairs_default_to_read_only_dry_run(self):
        first_user, first_candidate = self.make_candidate(
            username="candidate-one", email="one@example.com"
        )
        second_user, second_candidate = self.make_candidate(
            username="candidate-two", email="two@example.com"
        )
        first_progress = list(
            MainExamProgress.objects.filter(user=first_user).values_list(
                "id",
                "attempt_number",
                "correct_answers",
                "total_questions",
                "status",
                "completed_at",
            )
        )
        output = StringIO()

        call_command(
            "repair_local_centre_accounts",
            "--pair",
            f"{first_candidate.pk}:{first_user.pk}",
            "--pair",
            f"{second_candidate.pk}:{second_user.pk}",
            stdout=output,
        )

        self.assertIn("DRY RUN: no writes will be made.", output.getvalue())
        self.assertEqual(CentreUserAccount.objects.count(), 0)
        first_candidate.refresh_from_db()
        self.assertFalse(first_candidate.main_exam_passed)
        self.assertEqual(
            list(
                MainExamProgress.objects.filter(user=first_user).values_list(
                    "id",
                    "attempt_number",
                    "correct_answers",
                    "total_questions",
                    "status",
                    "completed_at",
                )
            ),
            first_progress,
        )

    def test_wrong_user_pair_is_rejected_before_writes(self):
        user, candidate = self.make_candidate(
            username="candidate-one", email="one@example.com"
        )
        other_user = get_user_model().objects.create_user(
            username="other-user",
            email="other@example.com",
            password="other-password",
        )

        with self.assertRaises(CommandError):
            call_command(
                "repair_local_centre_accounts",
                "--pair",
                f"{candidate.pk}:{other_user.pk}",
            )

        self.assertFalse(CentreUserAccount.objects.filter(user=user).exists())

    def test_apply_preserves_credentials_results_payments_and_pan(self):
        user, candidate = self.make_candidate(
            username="candidate-one", email="one@example.com"
        )
        registration = MainExamRegistration.objects.get(user=user)
        user_password = user.password
        registration_credentials = (registration.username, registration.password)
        progress_before = list(
            MainExamProgress.objects.filter(user=user).values_list(
                "id",
                "attempt_number",
                "correct_answers",
                "total_questions",
                "status",
                "completed_at",
            )
        )
        payment_before = (
            candidate.payment,
            candidate.certificate_paid,
            candidate.certificate_downloaded,
        )
        pair = f"{candidate.pk}:{user.pk}"

        call_command("repair_local_centre_accounts", "--pair", pair, "--apply")

        account = CentreUserAccount.objects.get(user=user)
        self.assertEqual(account.pan_card_number, "")
        candidate.refresh_from_db()
        user.refresh_from_db()
        registration.refresh_from_db()
        self.assertTrue(candidate.main_exam_passed)
        self.assertEqual(user.password, user_password)
        self.assertEqual(
            (registration.username, registration.password), registration_credentials
        )
        self.assertTrue(registration.is_passed)
        self.assertFalse(registration.is_mail_send)
        self.assertEqual(
            list(
                MainExamProgress.objects.filter(user=user).values_list(
                    "id",
                    "attempt_number",
                    "correct_answers",
                    "total_questions",
                    "status",
                    "completed_at",
                )
            ),
            progress_before,
        )
        self.assertEqual(
            (
                candidate.payment,
                candidate.certificate_paid,
                candidate.certificate_downloaded,
            ),
            payment_before,
        )

        account.pan_card_number = "ABCDE1234F"
        account.save(update_fields=["pan_card_number"])
        call_command("repair_local_centre_accounts", "--pair", pair, "--apply")

        account.refresh_from_db()
        self.assertEqual(CentreUserAccount.objects.filter(user=user).count(), 1)
        self.assertEqual(account.pan_card_number, "ABCDE1234F")

    def test_apply_requires_saved_passed_result(self):
        user, candidate = self.make_candidate(
            username="candidate-one", email="one@example.com", passed=False
        )

        with self.assertRaises(CommandError):
            call_command(
                "repair_local_centre_accounts",
                "--pair",
                f"{candidate.pk}:{user.pk}",
                "--apply",
            )

        self.assertFalse(CentreUserAccount.objects.filter(user=user).exists())
