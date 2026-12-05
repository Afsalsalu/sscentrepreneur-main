from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from exam.local_accounts import ensure_centre_user_account_for_pass
from exam.models import MainExamProgress
from exam.models.user_registration import MainExamRegistration, TemporaryUser
from integrations.services import SyncResult, build_qualified_user_payload
from web.models import CentreUserAccount


class FinalizeLocalCentreAccountsCommandTests(TestCase):
    def make_target(
        self,
        *,
        passed=True,
        account_username="old-account",
        login_username=None,
        tec_username=None,
    ):
        sequence = TemporaryUser.objects.count() + 1
        user = get_user_model().objects.create_user(
            username=login_username or f"login-{sequence}",
            email=f"candidate-{sequence}@example.com",
            password="current-login-password",
        )
        candidate = TemporaryUser.objects.create(
            user=user,
            name="Exam Candidate",
            mobile=f"987654{sequence:04d}",
            email=user.email,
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
        registration = MainExamRegistration.objects.create(
            user=user,
            username=tec_username or f"TEC-{sequence}",
            password="tec-password",
            mobile=candidate.mobile,
        )
        account, _ = ensure_centre_user_account_for_pass(
            user=user,
            temp_user=candidate,
            username=account_username,
        )
        account.pan_card_number = "ABCDE1234F"
        account.certificate_paid = True
        account.certificate_downloaded = True
        account.save(
            update_fields=[
                "pan_card_number",
                "certificate_paid",
                "certificate_downloaded",
            ]
        )
        return user, candidate, registration, account

    @staticmethod
    def pair(account, candidate, user):
        return f"{account.pk}:{candidate.pk}:{user.pk}"

    def test_default_dry_run_verifies_links_pass_result_tec_and_sscegov_keys(self):
        user, candidate, registration, account = self.make_target()
        output = StringIO()

        call_command(
            "finalize_local_centre_accounts",
            "--pair",
            self.pair(account, candidate, user),
            stdout=output,
        )

        text = output.getvalue()
        self.assertIn("DRY RUN: no database writes", text)
        self.assertIn(f"account_id={account.pk}", text)
        self.assertIn(f"candidate_id={candidate.pk}", text)
        self.assertIn(f"user_id={user.pk}", text)
        self.assertIn("links=verified passed_results=1", text)
        self.assertIn(f"current_tec_usernames=['{registration.username}']", text)
        self.assertIn(f"sscegov_source_candidate_id={candidate.pk}", text)
        self.assertIn(f"sscegov_source_user_id={user.pk}", text)
        self.assertIn(
            f"sscegov_idempotency_key='sscentrepreneur:final-exam:{candidate.pk}'",
            text,
        )
        self.assertEqual(user.username, "login-1")
        self.assertEqual(account.username, "old-account")
        self.assertFalse(candidate.main_exam_passed)
        self.assertFalse(registration.is_passed)

    @patch(
        "exam.management.commands.finalize_local_centre_accounts.generate_main_username",
        return_value="123456789012",
    )
    def test_apply_converges_user_and_account_and_is_idempotent(
        self, generate_username
    ):
        user, candidate, registration, account = self.make_target()
        password_hash = user.password
        tec_state = (
            registration.username,
            registration.password,
            registration.mobile,
            registration.is_mail_send,
        )
        progress_before = list(
            MainExamProgress.objects.filter(user=user).values_list(
                "id",
                "attempt_number",
                "correct_answers",
                "total_questions",
                "status",
                "started_at",
                "completed_at",
            )
        )
        payment_before = (
            candidate.payment,
            candidate.certificate_paid,
            candidate.certificate_downloaded,
            account.certificate_paid,
            account.certificate_downloaded,
        )
        pan_before = account.pan_card_number

        call_command(
            "finalize_local_centre_accounts",
            "--pair",
            self.pair(account, candidate, user),
            "--apply",
        )

        user.refresh_from_db()
        candidate.refresh_from_db()
        registration.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(user.username, "123456789012")
        self.assertEqual(account.username, user.username)
        self.assertEqual(user.password, password_hash)
        self.assertEqual(account.pan_card_number, pan_before)
        self.assertTrue(candidate.main_exam_passed)
        self.assertTrue(registration.is_passed)
        self.assertEqual(
            (
                registration.username,
                registration.password,
                registration.mobile,
                registration.is_mail_send,
            ),
            tec_state,
        )
        self.assertEqual(
            list(
                MainExamProgress.objects.filter(user=user).values_list(
                    "id",
                    "attempt_number",
                    "correct_answers",
                    "total_questions",
                    "status",
                    "started_at",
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
                account.certificate_paid,
                account.certificate_downloaded,
            ),
            payment_before,
        )
        self.assertEqual(CentreUserAccount.objects.filter(user=user).count(), 1)
        self.assertEqual(
            build_qualified_user_payload(account)["username"], "123456789012"
        )
        generate_username.assert_called_once_with()

        generate_username.reset_mock()
        call_command(
            "finalize_local_centre_accounts",
            "--pair",
            self.pair(account, candidate, user),
            "--apply",
        )
        generate_username.assert_not_called()
        self.assertEqual(CentreUserAccount.objects.filter(user=user).count(), 1)
        user.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(user.username, account.username)
        self.assertEqual(user.password, password_hash)

    def test_wrong_exact_link_is_rejected_without_writes(self):
        user, candidate, _registration, account = self.make_target()
        other_user = get_user_model().objects.create_user(
            username="other-login",
            email="other@example.com",
            password="other-password",
        )

        with self.assertRaises(CommandError):
            call_command(
                "finalize_local_centre_accounts",
                "--pair",
                f"{account.pk}:{candidate.pk}:{other_user.pk}",
                "--apply",
            )

        user.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(user.username, "login-1")
        self.assertEqual(account.username, "old-account")
        self.assertFalse(candidate.main_exam_passed)

    def test_saved_passed_result_is_required(self):
        user, candidate, _registration, account = self.make_target(passed=False)

        with self.assertRaises(CommandError):
            call_command(
                "finalize_local_centre_accounts",
                "--pair",
                self.pair(account, candidate, user),
                "--apply",
            )

        self.assertTrue(CentreUserAccount.objects.filter(pk=account.pk).exists())
        user.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(user.username, "login-1")
        self.assertEqual(account.username, "old-account")

    @patch("exam.management.commands.resync_qualified_user.sync_qualified_user")
    def test_sync_retry_uses_same_existing_account_without_local_changes(
        self, sync_user
    ):
        user, candidate, _registration, account = self.make_target(
            account_username="login-1"
        )
        sync_user.return_value = SyncResult(False, "failed", "temporary outage")

        with self.assertRaises(CommandError):
            call_command(
                "resync_qualified_user",
                "--centre-account-id",
                str(account.pk),
            )

        sync_user.reset_mock()
        sync_user.return_value = SyncResult(True, "succeeded", "ok", 200)
        call_command(
            "resync_qualified_user",
            "--centre-account-id",
            str(account.pk),
        )

        sync_user.assert_called_once()
        synced_account = sync_user.call_args.args[0]
        self.assertEqual(synced_account.pk, account.pk)
        self.assertEqual(CentreUserAccount.objects.filter(user=user).count(), 1)
        user.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(user.username, "login-1")
        self.assertEqual(account.username, "login-1")
        self.assertTrue(MainExamProgress.objects.filter(user=user, status="Passed").exists())
        self.assertEqual(candidate.payment, True)

    @patch(
        "exam.management.commands.finalize_local_centre_accounts.generate_main_username",
        return_value="987654321098",
    )
    def test_matching_tec_suffix_is_not_final_and_repeat_apply_reuses_result(
        self, generate_username
    ):
        user, candidate, registration, account = self.make_target(
            login_username="0000005002198",
            account_username="0000005002198",
            tec_username="TEC0000005002198",
        )
        output = StringIO()

        call_command(
            "finalize_local_centre_accounts",
            "--pair",
            self.pair(account, candidate, user),
            stdout=output,
        )

        self.assertIn("current_username_tec_derived=True", output.getvalue())
        self.assertIn(
            "final_username='<generate_main_username on --apply>'",
            output.getvalue(),
        )
        self.assertEqual(user.username, "0000005002198")
        self.assertEqual(account.username, "0000005002198")
        self.assertEqual(registration.username, "TEC0000005002198")

        call_command(
            "finalize_local_centre_accounts",
            "--pair",
            self.pair(account, candidate, user),
            "--apply",
        )
        generate_username.assert_called_once_with()
        user.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(user.username, "987654321098")
        self.assertEqual(account.username, "987654321098")

        generate_username.reset_mock()
        call_command(
            "finalize_local_centre_accounts",
            "--pair",
            self.pair(account, candidate, user),
            "--apply",
        )
        generate_username.assert_not_called()
        user.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(user.username, "987654321098")
        self.assertEqual(account.username, "987654321098")

    @patch(
        "exam.management.commands.finalize_local_centre_accounts.generate_main_username",
        return_value="TEC0000005002198",
    )
    def test_generated_tec_derived_username_is_rejected(self, generate_username):
        user, candidate, _registration, account = self.make_target(
            login_username="0000005002198",
            account_username="0000005002198",
            tec_username="TEC0000005002198",
        )

        with self.assertRaises(CommandError):
            call_command(
                "finalize_local_centre_accounts",
                "--pair",
                self.pair(account, candidate, user),
                "--apply",
            )

        generate_username.assert_called_once_with()
        user.refresh_from_db()
        account.refresh_from_db()
        self.assertEqual(user.username, "0000005002198")
        self.assertEqual(account.username, "0000005002198")
