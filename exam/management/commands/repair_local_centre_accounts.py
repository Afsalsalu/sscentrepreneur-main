from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from exam.local_accounts import (
    LocalCentreUserAccountError,
    _account_values,
    ensure_centre_user_account_for_pass,
)
from exam.models import MainExamProgress
from exam.models.user_registration import MainExamRegistration, TemporaryUser
from web.models import CentreUserAccount


User = get_user_model()


@dataclass(frozen=True)
class CandidatePair:
    candidate_id: int
    user_id: int


class Command(BaseCommand):
    help = (
        "Create or repair local CentreUserAccount rows for explicitly paired "
        "passed candidates. Defaults to a read-only dry run."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--pair",
            action="append",
            dest="pairs",
            required=True,
            metavar="CANDIDATE_ID:USER_ID",
            help="Exact TemporaryUser id and auth User id. Repeat for each target.",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Persist the verified local-account repair.",
        )

    def handle(self, *args, **options):
        pairs = [self._parse_pair(value) for value in options["pairs"]]
        candidate_ids = [pair.candidate_id for pair in pairs]
        if len(candidate_ids) != len(set(candidate_ids)):
            raise CommandError("Each candidate id may appear only once.")

        if not options["apply"]:
            self.stdout.write(self.style.WARNING("DRY RUN: no writes will be made."))
            for pair in pairs:
                record = self._verify_pair(pair)
                self._write_summary(record, action="would repair")
            return

        with transaction.atomic():
            records = [self._verify_pair(pair, for_update=True) for pair in pairs]
            for record in records:
                self._apply_pair(record)

        for record in records:
            self._write_summary(record, action="repaired")

    @staticmethod
    def _parse_pair(value):
        try:
            candidate_id_text, user_id_text = value.split(":", 1)
            candidate_id = int(candidate_id_text)
            user_id = int(user_id_text)
        except (AttributeError, TypeError, ValueError):
            raise CommandError(
                f"Invalid --pair {value!r}; expected CANDIDATE_ID:USER_ID."
            )

        if candidate_id <= 0 or user_id <= 0:
            raise CommandError("Candidate and user ids must be positive integers.")
        return CandidatePair(candidate_id, user_id)

    def _verify_pair(self, pair, *, for_update=False):
        candidate_queryset = TemporaryUser.objects
        user_queryset = User.objects
        registration_queryset = MainExamRegistration.objects
        progress_queryset = MainExamProgress.objects
        account_queryset = CentreUserAccount.objects
        if for_update:
            candidate_queryset = candidate_queryset.select_for_update()
            user_queryset = user_queryset.select_for_update()
            registration_queryset = registration_queryset.select_for_update()
            progress_queryset = progress_queryset.select_for_update()
            account_queryset = account_queryset.select_for_update()

        candidate = candidate_queryset.filter(pk=pair.candidate_id).first()
        if candidate is None:
            raise CommandError(f"Candidate {pair.candidate_id} was not found.")
        if candidate.user_id != pair.user_id:
            raise CommandError(
                f"Candidate {pair.candidate_id} links to user {candidate.user_id}, "
                f"not the supplied user {pair.user_id}."
            )

        user = user_queryset.filter(pk=pair.user_id).first()
        if user is None or user.pk != candidate.user_id:
            raise CommandError(
                f"Candidate {pair.candidate_id} has no exact auth-user link "
                f"to {pair.user_id}."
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
                "completed_at",
            )
        )
        passed_count = sum(row[4] == "Passed" for row in progress)
        if not passed_count:
            raise CommandError(
                f"Candidate {pair.candidate_id} has no saved Passed result "
                f"for user {pair.user_id}."
            )

        registration = (
            registration_queryset.filter(user_id=pair.user_id).order_by("id").first()
        )
        account = (
            account_queryset.filter(user_id=pair.user_id).order_by("id").first()
        )
        try:
            prepared_values = _account_values(user, candidate, user.username)
            prepared_values["user"] = user
            if account is None:
                CentreUserAccount(**prepared_values).full_clean()
        except (LocalCentreUserAccountError, ValidationError) as exc:
            raise CommandError(
                f"Candidate {pair.candidate_id} failed local account validation: "
                f"{exc}"
            ) from exc

        return {
            "pair": pair,
            "candidate": candidate,
            "user": user,
            "progress": progress,
            "passed_count": passed_count,
            "registration": registration,
            "account": account,
            "prepared_values": prepared_values,
            "credentials": (user.username, user.password),
            "payment_state": (
                candidate.payment,
                candidate.certificate_paid,
                candidate.certificate_downloaded,
                None if account is None else account.certificate_paid,
            ),
            "registration_state": (
                None
                if registration is None
                else (
                    registration.username,
                    registration.password,
                    registration.is_mail_send,
                )
            ),
            "existing_pan": None if account is None else account.pan_card_number,
        }

    def _apply_pair(self, record):
        pair = record["pair"]
        candidate = record["candidate"]
        user = record["user"]
        registration = record["registration"]

        try:
            created = record["account"] is None
            account = ensure_centre_user_account_for_pass(
                candidate,
                user,
                username=user.username,
            )
        except LocalCentreUserAccountError as exc:
            raise CommandError(
                f"Candidate {pair.candidate_id} local account repair failed: {exc}"
            ) from exc

        existing_pan = record["existing_pan"]
        if created and account.pan_card_number != "":
            raise CommandError(
                f"Candidate {pair.candidate_id} new account PAN was not blank."
            )
        if existing_pan not in (None, "") and account.pan_card_number != existing_pan:
            raise CommandError(
                f"Candidate {pair.candidate_id} existing PAN would be overwritten."
            )

        # These are the local pass markers set by the existing final-pass flow.
        # Do not mark mail as sent here: this command intentionally sends no email.
        if not candidate.main_exam_passed:
            candidate.main_exam_passed = True
            candidate.save(update_fields=["main_exam_passed"])
        if registration is not None and not registration.is_passed:
            registration.is_passed = True
            registration.save(update_fields=["is_passed"])

        user.refresh_from_db(fields=["username", "password"])
        candidate.refresh_from_db()
        account.refresh_from_db()
        if (user.username, user.password) != record["credentials"]:
            raise CommandError(
                f"Candidate {pair.candidate_id} auth credentials changed during repair."
            )

        progress_after = tuple(
            MainExamProgress.objects.filter(user_id=pair.user_id)
            .order_by("id")
            .values_list(
                "id",
                "attempt_number",
                "correct_answers",
                "total_questions",
                "status",
                "completed_at",
            )
        )
        if progress_after != record["progress"]:
            raise CommandError(
                f"Candidate {pair.candidate_id} exam results changed during repair."
            )
        payment_after = (
            candidate.payment,
            candidate.certificate_paid,
            candidate.certificate_downloaded,
        )
        if payment_after != record["payment_state"][:3]:
            raise CommandError(
                f"Candidate {pair.candidate_id} payment status changed during repair."
            )
        account_payment_before = record["payment_state"][3]
        if record["account"] is not None and account.certificate_paid != account_payment_before:
            raise CommandError(
                f"Candidate {pair.candidate_id} account payment status changed "
                "during repair."
            )
        if registration is not None:
            registration.refresh_from_db()
            expected_registration_state = record["registration_state"]
            if (
                registration.username,
                registration.password,
                registration.is_mail_send,
            ) != expected_registration_state:
                raise CommandError(
                    f"Candidate {pair.candidate_id} registration credentials changed."
                )

        record["account"] = account
        record["created"] = created
        record["candidate"] = candidate

    def _write_summary(self, record, *, action):
        pair = record["pair"]
        account = record["account"]
        account_id = None if account is None else account.pk
        existing_pan = record["existing_pan"]
        pan_state = "blank" if existing_pan in (None, "") else "present-preserved"
        self.stdout.write(
            f"{action}: candidate_id={pair.candidate_id} "
            f"user_id={pair.user_id} passed_results={record['passed_count']} "
            f"account_id={account_id} pan={pan_state} "
            f"main_exam_passed={record['candidate'].main_exam_passed}"
        )
