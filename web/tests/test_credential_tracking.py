import json
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from django.contrib.auth.hashers import make_password
from django.core import management
from django.core.management.base import CommandError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from sib_api_v3_sdk.rest import ApiException

from exam import views as exam_views
from exam.main_exam_passwords import is_hashed
from exam.models import ExamCategory, MainExamProgress, TecExamProgress
from exam.models.user_registration import MainExamRegistration, TemporaryUser
from web.credential_tracking import (
    record_event,
    send_event_email,
    tec_token_generator,
)
from web.models import (
    CentreUserAccount,
    UserCredentialEvent as E,
    UserCredentialResetLog,
)

User = get_user_model()
BREVO = "exam.views._get_brevo_transactional_emails_api"


def make_candidate(username=None, mobile="9876543210", email="cand@example.com", user=True, **kw):
    u = User.objects.create_user(username=username, password="x-pass", email=email) if user else None
    values = dict(
        user=u, name="Cand One", mobile=mobile, email=email, state="Kerala",
        district="KOLLAM", panchayat="Centre", ward_number="7", gender="female",
        aadhaar_number=("1" + mobile[:11]).ljust(12, "0")[:12], address="addr",
        local_body="Panchayath",
    )
    values.update(kw)
    return u, TemporaryUser.objects.create(**values)


def api_ok():
    api = MagicMock()
    api.send_transac_email.return_value = {"messageId": "m"}
    return api


class RegistrationPaymentTests(TestCase):
    def post_payment(self, email="cand@example.com", payment_id="pay_1"):
        client_mock = MagicMock()
        client_mock.payment.fetch.return_value = {"status": "captured", "email": email}
        with patch.object(exam_views.razorpay, "Client", return_value=client_mock):
            return Client().post(
                reverse("exam:payment_success"),
                data=json.dumps({"payment_id": payment_id, "razorpay_order_id": "o"}),
                content_type="application/json",
            )

    def test_new_payment_creates_user_event_and_sent_email(self):
        _, temp = make_candidate(user=False)
        with patch(BREVO, return_value=api_ok()):
            response = self.post_payment()
        self.assertTrue(response.json()["success"])
        temp.refresh_from_db()
        self.assertTrue(temp.payment)
        self.assertIsNotNone(temp.user)
        event = E.objects.get(temp_user=temp)
        self.assertEqual(event.event_type, E.EVENT_REGISTRATION)
        self.assertEqual(event.username, temp.user.username)
        self.assertEqual(event.user, temp.user)
        self.assertEqual(event.email_status, E.EMAIL_SENT)
        self.assertIsNotNone(event.email_sent_at)
        self.assertEqual(event.payment_ref, "pay_1")

    def test_replay_creates_no_duplicate_user_event_or_email(self):
        _, temp = make_candidate(user=False)
        api = api_ok()
        with patch(BREVO, return_value=api):
            self.post_payment()
            users_before = User.objects.count()
            response = self.post_payment()
        self.assertTrue(response.json()["success"])
        self.assertEqual(User.objects.count(), users_before)
        self.assertEqual(E.objects.filter(temp_user=temp).count(), 1)
        self.assertEqual(api.send_transac_email.call_count, 1)

    def test_email_failure_is_recorded_and_user_is_kept(self):
        _, temp = make_candidate(user=False)
        api = MagicMock()
        api.send_transac_email.side_effect = ApiException(status=500, reason="boom")
        with patch(BREVO, return_value=api):
            response = self.post_payment()
        self.assertTrue(response.json()["success"])
        temp.refresh_from_db()
        self.assertIsNotNone(temp.user)
        event = E.objects.get(temp_user=temp)
        self.assertEqual(event.email_status, E.EMAIL_FAILED)
        self.assertTrue(event.email_failure_reason)

    def test_retry_sends_without_creating_a_user(self):
        _, temp = make_candidate(user=False)
        api = MagicMock()
        api.send_transac_email.side_effect = ApiException(status=500, reason="boom")
        with patch(BREVO, return_value=api):
            self.post_payment()
        event = E.objects.get(temp_user=temp)
        users = User.objects.count()
        with patch(BREVO, return_value=api_ok()):
            self.assertEqual(send_event_email(event, require_current=True), "sent")
            # an already-sent event is never re-sent
            self.assertEqual(send_event_email(event, require_current=True), "already_sent")
        event.refresh_from_db()
        self.assertEqual(event.email_status, E.EMAIL_SENT)
        self.assertEqual(event.email_attempts, 2)
        self.assertEqual(User.objects.count(), users)

    def test_event_has_no_password_material(self):
        field_names = {f.name for f in E._meta.get_fields()}
        self.assertFalse({n for n in field_names if "password" in n or "hash" in n})
        self.assertFalse({f.name for f in UserCredentialResetLog._meta.get_fields() if "password" in f.name})


class TecPassTests(TestCase):
    def pass_five(self, user, temp):
        cats = [ExamCategory.objects.create(name=f"C{i}") for i in range(5)]
        for cat in cats[:4]:
            TecExamProgress.objects.create(user=temp, exam_category=cat, status="Passed", correct_answers=8)
        return cats[4]

    def test_tec_pass_records_once_and_hashes_password(self):
        user, temp = make_candidate(username="000000500x")
        cat = self.pass_five(user, temp)
        api = api_ok()
        with patch(BREVO, return_value=api):
            exam_views.update_user_progress(user, cat, 9)
            exam_views.update_user_progress(user, cat, 9)  # repeat
        registration = MainExamRegistration.objects.get(user=user)
        self.assertTrue(is_hashed(registration.password))
        self.assertTrue(check_password(temp.mobile, registration.password))
        event = E.objects.get(temp_user=temp)
        self.assertEqual(event.event_type, E.EVENT_TEC_PASSED)
        self.assertEqual(event.username, registration.username)
        self.assertEqual(event.tec_registration, registration)
        self.assertEqual(event.email_status, E.EMAIL_SENT)
        self.assertEqual(E.objects.count(), 1)
        self.assertEqual(api.send_transac_email.call_count, 1)

    def test_existing_tec_registration_gets_event_without_new_email(self):
        user, temp = make_candidate(username="000000500y")
        reg = MainExamRegistration.objects.create(
            user=user, username="TECold", password="plain", mobile=temp.mobile)
        cat = self.pass_five(user, temp)
        api = api_ok()
        with patch(BREVO, return_value=api):
            exam_views.update_user_progress(user, cat, 9)
        event = E.objects.get(temp_user=temp)
        self.assertEqual(event.username, "TECold")
        self.assertEqual(event.email_status, E.EMAIL_UNKNOWN)
        api.send_transac_email.assert_not_called()
        self.assertEqual(MainExamRegistration.objects.count(), 1)

    def test_failing_pass_does_not_create_credentials(self):
        user, temp = make_candidate(username="000000500z")
        cat = ExamCategory.objects.create(name="only")
        exam_views.update_user_progress(user, cat, 2)
        self.assertFalse(E.objects.exists())
        self.assertFalse(MainExamRegistration.objects.exists())


class MainExamPassTests(TestCase):
    def test_main_pass_records_new_username_and_keeps_registration_history(self):
        user, temp = make_candidate(username="000000500abc")
        record_event(E.EVENT_REGISTRATION, temp_user=temp, user=user, username="000000500abc")
        attempt = MainExamProgress.objects.create(
            user=user, attempt_number=1, correct_answers=9, total_questions=10, status="Passed")
        with patch(BREVO, return_value=api_ok()), \
                patch.object(exam_views, "sync_qualified_user", return_value=MagicMock(success=True)):
            result = exam_views._complete_passed_main_exam(user, attempt)
        self.assertIsNone(result["error"])
        user.refresh_from_db()
        events = {e.event_type: e for e in E.objects.filter(temp_user=temp)}
        self.assertEqual(set(events), {E.EVENT_REGISTRATION, E.EVENT_MAIN_EXAM_PASSED})
        self.assertEqual(events[E.EVENT_REGISTRATION].username, "000000500abc")
        self.assertEqual(events[E.EVENT_MAIN_EXAM_PASSED].username, user.username)
        self.assertNotEqual(user.username, "000000500abc")
        self.assertEqual(events[E.EVENT_MAIN_EXAM_PASSED].email_status, E.EMAIL_SENT)
        # old registration email can no longer be retried: username replaced
        self.assertEqual(send_event_email(events[E.EVENT_REGISTRATION], require_current=True)
                         if events[E.EVENT_REGISTRATION].email_status != E.EMAIL_SENT
                         else "superseded", "superseded")

    def test_main_pass_email_failure_keeps_account(self):
        user, temp = make_candidate(username="000000500def")
        attempt = MainExamProgress.objects.create(
            user=user, attempt_number=1, correct_answers=9, total_questions=10, status="Passed")
        with patch(BREVO, return_value=None), \
                patch.object(exam_views, "sync_qualified_user", return_value=MagicMock(success=True)):
            result = exam_views._complete_passed_main_exam(user, attempt)
        self.assertIsNone(result["error"])
        self.assertTrue(CentreUserAccount.objects.filter(user=user).exists())
        event = E.objects.get(event_type=E.EVENT_MAIN_EXAM_PASSED)
        self.assertEqual(event.email_status, E.EMAIL_FAILED)


class DashboardAccessAndActionsTests(TestCase):
    def setUp(self):
        self.user, self.temp = make_candidate(username="acct1")
        self.event, _ = record_event(
            E.EVENT_REGISTRATION, temp_user=self.temp, user=self.user, username="acct1")
        self.superuser = User.objects.create_superuser(username="root", password="pw-root-1")
        self.ordinary = User.objects.create_user(username="ord", password="pw-ord-1")
        self.urls = [
            reverse("web:super_credentials"),
            reverse("web:super_credential_detail", args=[self.event.pk]),
        ]
        self.post_urls = [
            reverse("web:super_credential_retry_email", args=[self.event.pk]),
            reverse("web:super_credential_reset_password", args=[self.event.pk]),
        ]

    def test_anonymous_and_ordinary_users_are_blocked(self):
        c = Client()
        for url in self.urls:
            self.assertEqual(c.get(url).status_code, 302)
        for url in self.post_urls:
            self.assertEqual(c.post(url).status_code, 302)
        c.force_login(self.ordinary)
        for url in self.urls:
            self.assertEqual(c.get(url).status_code, 403)
        for url in self.post_urls:
            self.assertEqual(c.post(url).status_code, 403)
        self.assertFalse(UserCredentialResetLog.objects.exists())

    def test_inactive_superuser_is_blocked(self):
        self.superuser.is_active = False
        self.superuser.save()
        c = Client()
        c.force_login(self.superuser)
        self.assertNotEqual(c.get(self.urls[0]).status_code, 200)

    def test_superuser_sees_username_and_filters(self):
        c = Client()
        c.force_login(self.superuser)
        body = c.get(self.urls[0]).content.decode()
        self.assertIn("acct1", body)
        self.assertNotIn("x-pass", body)
        for query, expected in (("?name=Cand", True), ("?name=zzz", False),
                                ("?mobile=98765", True), ("?email=cand@", True),
                                ("?username=acct", True), ("?event_type=tec_passed", False),
                                ("?email_status=pending", True), ("?email_status=sent", False)):
            self.assertEqual("acct1" in c.get(self.urls[0] + query).content.decode(), expected, query)
        detail = c.get(self.urls[1])
        self.assertEqual(detail.status_code, 200)
        self.assertNotIn("pbkdf2", detail.content.decode())

    def test_get_on_post_only_actions_not_allowed(self):
        c = Client()
        c.force_login(self.superuser)
        for url in self.post_urls:
            self.assertEqual(c.get(url).status_code, 405)

    def test_reset_sends_tokenised_link_and_never_changes_password(self):
        c = Client()
        c.force_login(self.superuser)
        old_hash = User.objects.get(pk=self.user.pk).password
        api = api_ok()
        with patch(BREVO, return_value=api):
            c.post(self.post_urls[1])
        self.assertEqual(User.objects.get(pk=self.user.pk).password, old_hash)
        html = api.send_transac_email.call_args[0][0].html_content
        self.assertIn("/reset/", html)
        self.assertNotIn("x-pass", html)
        log = UserCredentialResetLog.objects.get()
        self.assertEqual((log.email_status, log.requested_by), ("sent", self.superuser))

    def test_tec_reset_link_sets_hashed_password_once(self):
        reg = MainExamRegistration.objects.create(
            user=self.user, username="TEC1", password="legacy-plain", mobile=self.temp.mobile)
        tec_event, _ = record_event(E.EVENT_TEC_PASSED, temp_user=self.temp, user=self.user,
                                    username="TEC1", tec_registration=reg)
        c = Client()
        c.force_login(self.superuser)
        api = api_ok()
        with patch(BREVO, return_value=api):
            c.post(reverse("web:super_credential_reset_password", args=[tec_event.pk]))
        html = api.send_transac_email.call_args[0][0].html_content
        link = html.split("href='")[1].split("'")[0]
        path = link.split("//", 1)[1].split("/", 1)[1]
        anon = Client()
        self.assertEqual(anon.get("/" + path).status_code, 200)
        resp = anon.post("/" + path, {"password1": "N3w-Strong-Pass!9", "password2": "N3w-Strong-Pass!9"})
        self.assertEqual(resp.status_code, 200)
        reg.refresh_from_db()
        self.assertTrue(check_password("N3w-Strong-Pass!9", reg.password))
        self.assertIn(b"invalid or has expired", anon.get("/" + path).content)  # single use

    def test_retry_view_never_creates_user(self):
        c = Client()
        c.force_login(self.superuser)
        E.objects.filter(pk=self.event.pk).update(email_status=E.EMAIL_FAILED)
        users = User.objects.count()
        with patch(BREVO, return_value=api_ok()):
            c.post(self.post_urls[0])
        self.assertEqual(User.objects.count(), users)
        self.assertEqual(E.objects.get(pk=self.event.pk).email_status, E.EMAIL_SENT)


class MainExamPasswordCompatibilityTests(TestCase):
    def setUp(self):
        self.user, self.temp = make_candidate(username="login-user")
        self.client.force_login(self.user)

    def login(self, reg, password):
        return self.client.post(reverse("exam:main_exam_login"),
                                {"username": reg.username, "password": password})

    def test_legacy_plaintext_logs_in_and_is_upgraded(self):
        reg = MainExamRegistration.objects.create(
            user=self.user, username="T1", password="legacy-pw", mobile="9000000009")
        self.assertEqual(self.login(reg, "wrong").status_code, 200)
        reg.refresh_from_db()
        self.assertEqual(reg.password, "legacy-pw")
        self.assertEqual(self.login(reg, "legacy-pw").status_code, 302)
        reg.refresh_from_db()
        self.assertTrue(is_hashed(reg.password))
        self.assertEqual(self.login(reg, "legacy-pw").status_code, 302)
        self.assertEqual(self.login(reg, "wrong").status_code, 200)

    def run_cmd(self, *args):
        out = StringIO()
        management.call_command("hash_main_exam_passwords", *args, stdout=out)
        return out.getvalue()

    def test_hash_command_dry_run_then_apply_is_idempotent(self):
        reg = MainExamRegistration.objects.create(
            user=self.user, username="T2", password="plain-two", mobile="9000000008")
        other_user, other_temp = make_candidate(username="other-hash", mobile="9111111111", email="o@example.com")
        done = MainExamRegistration.objects.create(
            user=other_user, username="T3", password=make_password("already"), mobile="9000000007")
        done_hash = done.password

        text = self.run_cmd()  # dry run
        reg.refresh_from_db()
        self.assertEqual(reg.password, "plain-two")  # read-only
        self.assertIn("total records found:        2", text)
        self.assertIn("records updated:            0", text)
        self.assertIn("remaining plaintext count:  1", text)

        text = self.run_cmd("--apply", "--confirm-new-code-live")
        reg.refresh_from_db()
        hashed = reg.password
        self.assertTrue(check_password("plain-two", hashed))
        self.assertIn("records updated:            1", text)
        self.assertIn("records failed:             0", text)
        self.assertIn("remaining plaintext count:  0", text)
        self.assertNotIn("plain-two", text)

        text = self.run_cmd("--apply", "--confirm-new-code-live")  # re-run is a no-op
        reg.refresh_from_db(); done.refresh_from_db()
        self.assertEqual((reg.password, done.password), (hashed, done_hash))
        self.assertIn("records updated:            0", text)
        self.assertEqual(self.login(reg, "plain-two").status_code, 302)

    def test_apply_requires_confirmation_flag(self):
        MainExamRegistration.objects.create(
            user=self.user, username="T4", password="plain-four", mobile="9000000006")
        with self.assertRaises(CommandError):
            self.run_cmd("--apply")
        self.assertEqual(MainExamRegistration.objects.get().password, "plain-four")

    def test_hash_failure_is_counted_reported_and_leaves_row_untouched(self):
        MainExamRegistration.objects.create(
            user=self.user, username="T5", password="plain-five", mobile="9000000005")
        out = StringIO()
        with patch("exam.management.commands.hash_main_exam_passwords.hash_main_exam_password",
                   side_effect=RuntimeError("boom")):
            with self.assertRaises(CommandError):
                management.call_command("hash_main_exam_passwords", "--apply",
                                        "--confirm-new-code-live", stdout=out)
        self.assertIn("records failed:             1", out.getvalue())
        self.assertIn("remaining plaintext count:  1", out.getvalue())
        self.assertEqual(MainExamRegistration.objects.get().password, "plain-five")


class BackfillTests(TestCase):
    def run_cmd(self, *args):
        out = StringIO()
        try:
            management.call_command("backfill_credential_events", *args, stdout=out)
        finally:
            self.last = out.getvalue()
        return self.last

    def setUp(self):
        self.user, self.temp = make_candidate(username="bf1", payment=True)
        MainExamRegistration.objects.create(
            user=self.user, username="TECbf", password="p", mobile=self.temp.mobile)

    def test_dry_run_is_read_only_apply_is_idempotent_and_marks_unknown(self):
        text = self.run_cmd()
        self.assertFalse(E.objects.exists())
        self.assertIn("total records found:        1 linked candidates", text)
        self.assertIn("records to create (dry run): 2", text)
        text = self.run_cmd("--apply")
        self.assertEqual(E.objects.count(), 2)
        self.assertIn("records updated (created): 2", text)
        self.assertIn("records failed:             0", text)
        self.assertEqual(set(E.objects.values_list("email_status", flat=True)), {E.EMAIL_UNKNOWN})
        self.assertEqual(E.objects.get(event_type=E.EVENT_REGISTRATION).username, "bf1")
        text = self.run_cmd("--apply")  # re-run creates nothing
        self.assertEqual(E.objects.count(), 2)
        self.assertIn("records updated (created): 0", text)
        self.assertIn("already tracked: 2", text)

    def test_backfill_never_changes_users_or_passwords(self):
        before = (User.objects.get(pk=self.user.pk).password, MainExamRegistration.objects.get().password)
        self.run_cmd("--apply")
        after = (User.objects.get(pk=self.user.pk).password, MainExamRegistration.objects.get().password)
        self.assertEqual(before, after)

    def test_failed_records_are_counted_and_command_exits_nonzero(self):
        with patch("web.management.commands.backfill_credential_events.record_event",
                   return_value=(None, False)):
            with self.assertRaises(CommandError):
                self.run_cmd("--apply")
        self.assertIn("records failed:             2", self.last)
        self.assertFalse(E.objects.exists())
