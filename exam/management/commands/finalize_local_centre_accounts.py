"""Finalize explicitly paired local centre accounts after a passed exam."""

from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from exam.local_accounts import LocalCentreUserAccountError, _account_values
from exam.models import MainExamProgress
from exam.models.user_registration import MainExamRegistration, TemporaryUser
from exam.views import generate_main_username
from integrations.services import NotQualifiedError, build_qualified_user_payload
from web.models import CentreUserAccount


User = get_user_model()


@dataclass(frozen=True)
class TargetPair:
    account_id: int
    candidate_id: int
    user_id: int


class Command(BaseCommand):
    help = (
        "Finalize explicitly paired local CentreUserAccount rows. Defaults to "
        "a read-only dry run; SSCEGOV sync is intentionally not performed."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--pair",
            action="append",
            dest="pairs",
            required=True,
            metavar="ACCOUNT_ID:CANDIDATE_ID:USER_ID",
            help=(
                "Exact CentreUserAccount id, TemporaryUser id, and auth User id. "
                "Repeat for each target."
            ),
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Persist the verified username finalization.",
        )

    def handle(self, *args, **options):
        pairs = [self._parse_pair(value) for value in options["pairs"]]
        self._reject_duplicate_ids(pairs)

        if not options["apply"]:
            self.stdout.write(
                self.style.WARNING(
                    "DRY RUN: no database writes, email, or SSCEGOV requests will be made."
                )
            )
            for pair in pairs:
                record = self._verify_pair(pair)
                self._write_summary(record, action="would finalize")
            return

        with transaction.atomic():
            records = [self._verify_pair(pair, for_update=True) for pair in pairs]
            for record in records:
                self._apply_pair(record)

        for record in records:
            self._refresh_record(record)
            self._write_summary(record, action="finalized")

    @staticmethod
    def _parse_pair(value):
        try:
            account_id_text, candidate_id_text, user_id_text = value.split(":")
            account_id = int(account_id_text)
            candidate_id = int(candidate_id_text)
            user_id = int(user_id_text)
        except (AttributeError, TypeError, ValueError):
            raise CommandError(
                f"Invalid --pair {value!r}; expected ACCOUNT_ID:CANDIDATE_ID:USER_ID."
            )

        if account_id <= 0 or candidate_id <= 0 or user_id <= 0:
            raise CommandError("Account, candidate, and user ids must be positive integers.")
        return TargetPair(account_id, candidate_id, user_id)

    @staticmethod
    def _reject_duplicate_ids(pairs):
        for field_name in ("account_id", "candidate_id", "user_id"):
            values = [getattr(pair, field_name) for pair in pairs]
            if len(values) != len(set(values)):
                raise CommandError(f"Each {field_name.replace('_', ' ')} may appear only once.")

    @staticmethod
    def _is_tec_derived(username, tec_usernames):
        """Return whether a username is a verified TEC username or its suffix."""
        value = str(username or "").strip()
        if not value:
            return False
        for tec_username in tec_usernames:
            verified = str(tec_username or "").strip()
            if not verified:
                continue
            if value == verified:
                return True
            if verified.startswith("TEC") and value == verified[3:]:
                return True
        return False

    def _needs_new_username(self, record):
        user_username = (record["user"].username or "").strip()
        account_username = (record["account"].username or "").strip()
        tec_usernames = [row[1] for row in record["registrations"]]
        return (
            not user_username
            or user_username != account_username
            or self._is_tec_derived(user_username, tec_usernames)
        )

    def _verify_pair(self, pair, *, for_update=False):
        account_queryset = CentreUserAccount.objects.select_related("user")
        candidate_queryset = TemporaryUser.objects
        user_queryset = User.objects
        progress_queryset = MainExamProgress.objects
        registration_queryset = MainExamRegistration.objects
        if for_update:
            account_queryset = account_queryset.select_for_update()
            candidate_queryset = candidate_queryset.select_for_update()
            user_queryset = user_queryset.select_for_update()
            progress_queryset = progress_queryset.select_for_update()
            registration_queryset = registration_queryset.select_for_update()

        account = account_queryset.filter(pk=pair.account_id).first()
        if account is None:
            raise CommandError(f"CentreUserAccount {pair.account_id} was not found.")
        if account.user_id != pair.user_id:
            raise CommandError(
                f"CentreUserAccount {pair.account_id} links to user {account.user_id}, "
                f"not the supplied user {pair.user_id}."
            )

        account_ids = list(
            CentreUserAccount.objects.filter(user_id=pair.user_id)
            .order_by("id")
            .values_list("id", flat=True)
        )
        if account_ids != [pair.account_id]:
            raise CommandError(
                f"User {pair.user_id} must have exactly CentreUserAccount "
                f"{pair.account_id}; found {account_ids or 'none'}."
            )

        candidate = candidate_queryset.filter(pk=pair.candidate_id).first()
        if candidate is None:
            raise CommandError(f"Candidate {pair.candidate_id} was not found.")
        if candidate.user_id != pair.user_id:
            raise CommandError(
                f"Candidate {pair.candidate_id} links to user {candidate.user_id}, "
                f"not the supplied user {pair.user_id}."
            )

        user = user_queryset.filter(pk=pair.user_id).first()
        if user is None or user.pk != candidate.user_id or user.pk != account.user_id:
            raise CommandError(
                f"Target records do not share the exact auth-user link {pair.user_id}."
            )

        progress = tuple(
            progress_queryset.filter(user_id=pair.user_id)
            .order_by("id")
            .values_list(
                "id",
                "attempt_number",
                "correct_answers",
                "total_questions",
                "status",
                "started_at",
                "completed_at",
            )
        )
        passed_count = sum(row[4] == "Passed" for row in progress)
        if not passed_count:
            raise CommandError(
                f"Candidate {pair.candidate_id} has no saved Passed result "
                f"for user {pair.user_id}."
            )

        registrations = tuple(
            registration_queryset.filter(user_id=pair.user_id)
            .order_by("id")
            .values_list("id", "username", "password", "mobile", "is_passed", "is_mail_send")
        )
        try:
            prepared_values = _account_values(user, candidate, user.username)
            if prepared_values["pan_card_number"] != "":
                raise LocalCentreUserAccountError(
                    "missing PAN must be prepared as a blank string"
                )
            payload = build_qualified_user_payload(account)
        except (LocalCentreUserAccountError, NotQualifiedError, ValidationError) as exc:
            raise CommandError(
                f"Candidate {pair.candidate_id} failed local finalization validation: {exc}"
            ) from exc

        if payload["source_candidate_id"] != pair.candidate_id:
            raise CommandError(
                f"SSCEGOV source candidate mismatch: account {pair.account_id} "
                f"resolves to candidate {payload['source_candidate_id']}, "
                f"not {pair.candidate_id}."
            )
        if payload["source_user_id"] != pair.user_id:
            raise CommandError(
                f"SSCEGOV source user mismatch: account {pair.account_id} "
                f"resolves to user {payload['source_user_id']}, not {pair.user_id}."
            )

        return {
            "pair": pair,
            "account": account,
            "candidate": candidate,
            "user": user,
            "progress": progress,
            "passed_count": passed_count,
            "registrations": registrations,
            "prepared_values": prepared_values,
            "payload": payload,
            "credentials": (user.password, user.email, user.is_active),
            "payment_state": (
                candidate.payment,
                candidate.certificate_paid,
                candidate.certificate_downloaded,
                account.certificate_paid,
                account.certificate_downloaded,
            ),
            "account_state": (
                account.user_id,
                account.pan_card_number,
                account.location,
            ),
        }

    def _apply_pair(self, record):
        pair = record["pair"]
        user = record["user"]
        account = record["account"]
        candidate = record["candidate"]

        current_user_username = (user.username or "").strip()
        if not self._needs_new_username(record):
            final_username = current_user_username
            generated = False
        else:
            final_username = str(generate_main_username() or "").strip()
            generated = True
            if not final_username:
                raise CommandError(
                    f"Candidate {pair.candidate_id} received an empty generated username."
                )
            if User.objects.filter(username=final_username).exclude(pk=user.pk).exists():
                raise CommandError(
                    f"Generated username {final_username!r} already belongs to another user."
                )
            if (
                CentreUserAccount.objects.filter(username=final_username)
                .exclude(pk=account.pk)
                .exists()
            ):
                raise CommandError(
                    f"Generated username {final_username!r} already belongs to another "
                    "CentreUserAccount."
                )
            if self._is_tec_derived(
                final_username, [row[1] for row in record["registrations"]]
            ):
                raise CommandError(
                    f"Generated username {final_username!r} is derived from a verified "
                    "TEC username."
                )

        if user.username != final_username:
            user.username = final_username
            user.save(update_fields=["username"])
        if account.username != final_username:
            account.username = final_username
            account.save(update_fields=["username"])

        # Reconcile only the local pass markers.  No email is sent and no
        # registration username/password or mail flag is changed here.
        if not candidate.main_exam_passed:
            candidate.main_exam_passed = True
            candidate.save(update_fields=["main_exam_passed"])
        if record["registrations"]:
            registration = MainExamRegistration.objects.select_for_update().get(
                pk=record["registrations"][0][0]
            )
            if not registration.is_passed:
                registration.is_passed = True
                registration.save(update_fields=["is_passed"])

        record["final_username"] = final_username
        record["generated"] = generated
        self._assert_preserved(record)

    def _refresh_record(self, record):
        record["user"].refresh_from_db()
        record["candidate"].refresh_from_db()
        record["account"].refresh_from_db()
        record["payload"] = build_qualified_user_payload(record["account"])
        self._assert_preserved(record)

    def _assert_preserved(self, record):
        pair = record["pair"]
        user = record["user"]
        candidate = record["candidate"]
        account = record["account"]

        if user.password != record["credentials"][0]:
            raise CommandError(f"Candidate {pair.candidate_id} login password changed.")
        if user.email != record["credentials"][1] or user.is_active != record["credentials"][2]:
            raise CommandError(f"Candidate {pair.candidate_id} login state changed.")

        progress_after = tuple(
            MainExamProgress.objects.filter(user_id=pair.user_id)
            .order_by("id")
            .values_list(
                "id",
                "attempt_number",
                "correct_answers",
                "total_questions",
                "status",
                "started_at",
                "completed_at",
            )
        )
        if progress_after != record["progress"]:
            raise CommandError(f"Candidate {pair.candidate_id} exam results changed.")

        payment_after = (
            candidate.payment,
            candidate.certificate_paid,
            candidate.certificate_downloaded,
            account.certificate_paid,
            account.certificate_downloaded,
        )
        if payment_after != record["payment_state"]:
            raise CommandError(f"Candidate {pair.candidate_id} payment status changed.")

        if (account.user_id, account.pan_card_number, account.location) != record["account_state"]:
            raise CommandError(
                f"Candidate {pair.candidate_id} PAN or account linkage changed."
            )

        registration_after = tuple(
            MainExamRegistration.objects.filter(user_id=pair.user_id)
            .order_by("id")
            .values_list("id", "username", "password", "mobile", "is_passed", "is_mail_send")
        )
        expected_registration = list(record["registrations"])
        if expected_registration:
            first = list(expected_registration[0])
            first[4] = True
            expected_registration[0] = tuple(first)
        if registration_after != tuple(expected_registration):
            raise CommandError(
                f"Candidate {pair.candidate_id} TEC credentials or mail state changed."
            )

        if CentreUserAccount.objects.filter(user_id=pair.user_id).count() != 1:
            raise CommandError(
                f"Candidate {pair.candidate_id} has a duplicate or missing local account."
            )

        final_username = record.get("final_username")
        if final_username is not None and (
            user.username != final_username or account.username != final_username
        ):
            raise CommandError(
                f"Candidate {pair.candidate_id} user/account usernames did not converge."
            )

    def _write_summary(self, record, *, action):
        pair = record["pair"]
        user = record["user"]
        account = record["account"]
        tec_usernames = [row[1] for row in record["registrations"]]
        payload = record["payload"]
        final_username = record.get("final_username")
        planned_username = final_username or (
            user.username
            if not self._needs_new_username(record)
            else "<generate_main_username on --apply>"
        )
        tec_derived = self._is_tec_derived(
            user.username, [row[1] for row in record["registrations"]]
        )
        self.stdout.write(
            f"{action}: account_id={pair.account_id} candidate_id={pair.candidate_id} "
            f"user_id={pair.user_id} links=verified passed_results={record['passed_count']} "
            f"current_login_username={user.username!r} "
            f"current_tec_usernames={tec_usernames!r} "
            f"current_username_tec_derived={tec_derived} "
            f"final_username={planned_username!r} "
            f"sscegov_source_candidate_id={payload['source_candidate_id']} "
            f"sscegov_source_user_id={payload['source_user_id']} "
            f"sscegov_username={payload['username']!r} "
            f"sscegov_idempotency_key='sscentrepreneur:final-exam:{pair.candidate_id}'"
        )
