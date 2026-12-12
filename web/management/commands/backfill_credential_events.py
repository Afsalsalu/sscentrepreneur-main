"""Create credential tracking rows for existing linked candidates.

* Dry-run by default: strictly read-only, nothing is written.
* ``--apply`` only inserts UserCredentialEvent rows (email status Unknown).
  It never changes users, passwords or sends email. Idempotent: the unique
  (candidate, event type) constraint plus get_or_create means a re-run creates
  nothing new; each row is its own transaction, so interruption is safe.
"""

import logging

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from exam.models import MainExamProgress
from exam.models.user_registration import MainExamRegistration, TemporaryUser, UserRegistration
from web.credential_tracking import record_event
from web.models import CentreUserAccount, UserCredentialEvent

logger = logging.getLogger(__name__)
E = UserCredentialEvent


class Command(BaseCommand):
    help = "Backfill UserCredentialEvent rows (email status Unknown). Dry-run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Write rows (default is a read-only dry run).")

    def handle(self, *args, **options):
        apply = options["apply"]
        candidates = TemporaryUser.objects.filter(user__isnull=False).select_related("user").order_by("pk")
        total = candidates.count()
        processed = created = skipped_existing = skipped_unresolved = failed = 0

        for temp in candidates.iterator():
            processed += 1
            try:
                specs = self._specs(temp)
            except Exception as exc:
                failed += 1
                logger.error("backfill_credential_events spec failed candidate=%s error_type=%s",
                             temp.pk, type(exc).__name__)
                continue
            for spec in specs:
                event_type = spec["event_type"]
                try:
                    if E.objects.filter(temp_user=temp, event_type=event_type).exists():
                        skipped_existing += 1
                        continue
                    if not spec["username"]:
                        skipped_unresolved += 1
                        continue
                    if not apply:
                        created += 1  # would be created
                        continue
                    event, was_created = record_event(
                        event_type, temp_user=temp, user=temp.user, username=spec["username"],
                        source="backfill", generated_at=spec["generated_at"],
                        tec_registration=spec.get("tec_registration"),
                        email_status=E.EMAIL_UNKNOWN,
                    )
                    if event is None:
                        failed += 1  # record_event already logged the error type
                    elif was_created:
                        created += 1
                    else:
                        skipped_existing += 1  # lost a race to a concurrent writer
                except Exception as exc:
                    failed += 1
                    logger.error("backfill_credential_events failed candidate=%s type=%s error_type=%s",
                                 temp.pk, event_type, type(exc).__name__)

        mode = "APPLIED" if apply else "DRY RUN (read-only, nothing written)"
        label = "records updated (created)" if apply else "records to create (dry run)"
        self.stdout.write(
            f"backfill_credential_events {mode}\n"
            f"  total records found:        {total} linked candidates\n"
            f"  records processed:          {processed}\n"
            f"  {label}: {created}\n"
            f"  records skipped:            {skipped_existing + skipped_unresolved} "
            f"(already tracked: {skipped_existing}, username unresolved: {skipped_unresolved})\n"
            f"  records failed:             {failed}\n"
            f"  remaining plaintext count:  n/a"
        )
        logger.info("backfill_credential_events apply=%s total=%s created=%s skipped_existing=%s "
                    "skipped_unresolved=%s failed=%s", apply, total, created, skipped_existing,
                    skipped_unresolved, failed)
        if failed:
            raise CommandError(f"{failed} record(s) failed; re-run after checking the application log.")

    def _specs(self, temp):
        user = temp.user
        now = timezone.now()
        account = CentreUserAccount.objects.filter(user=user).first()
        main_passed = bool(temp.main_exam_passed or (account and account.exam_status == "Passed"))
        specs = []
        # Registration username: the account username at payment time. After the
        # main exam the login username was replaced, so recover it from the
        # UserRegistration row, which stored the issued username as `name`.
        if temp.payment or UserRegistration.objects.filter(user=user).exists():
            if main_passed:
                reg = UserRegistration.objects.filter(user=user).first()
                reg_username = reg.name if reg else ""
            else:
                reg_username = user.username
            specs.append({"event_type": E.EVENT_REGISTRATION, "username": reg_username,
                          "generated_at": temp.registration_date or now})
        tec = MainExamRegistration.objects.filter(user=user).first()
        if tec is not None:
            specs.append({"event_type": E.EVENT_TEC_PASSED, "username": tec.username,
                          "generated_at": now, "tec_registration": tec})
        if main_passed:
            progress = (MainExamProgress.objects.filter(user=user, status="Passed")
                        .order_by("-completed_at").first())
            completed = (progress.completed_at if progress and progress.completed_at
                         else (account.exam_completed_at if account else None))
            specs.append({"event_type": E.EVENT_MAIN_EXAM_PASSED,
                          "username": (account.username if account and account.username else user.username),
                          "generated_at": completed or now})
        return specs
