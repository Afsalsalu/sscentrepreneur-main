"""Create credential tracking rows for existing linked candidates.

Historical email delivery cannot be known, so rows are marked Unknown.
Dry-run by default; pass --apply to write. Safe to re-run (idempotent).
"""

from django.core.management.base import BaseCommand
from django.utils import timezone

from exam.models import MainExamProgress
from exam.models.user_registration import MainExamRegistration, TemporaryUser, UserRegistration
from web.credential_tracking import record_event
from web.models import CentreUserAccount, UserCredentialEvent

E = UserCredentialEvent


class Command(BaseCommand):
    help = "Backfill UserCredentialEvent rows (email status Unknown). Dry-run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Write rows (default is a dry run).")

    def handle(self, *args, **options):
        apply = options["apply"]
        counts = {"created": 0, "existing": 0, "skipped": 0}
        qs = TemporaryUser.objects.filter(user__isnull=False).select_related("user").order_by("pk")
        for temp in qs.iterator():
            for spec in self._specs(temp):
                event_type = spec["event_type"]
                if E.objects.filter(temp_user=temp, event_type=event_type).exists():
                    counts["existing"] += 1
                    continue
                if not spec["username"]:
                    counts["skipped"] += 1
                    continue
                if apply:
                    event, created = record_event(
                        event_type, temp_user=temp, user=temp.user, username=spec["username"],
                        source="backfill", generated_at=spec["generated_at"],
                        tec_registration=spec.get("tec_registration"),
                        email_status=E.EMAIL_UNKNOWN,
                    )
                    counts["created" if created else "existing"] += 1
                else:
                    counts["created"] += 1
        mode = "APPLIED" if apply else "DRY RUN (no changes written)"
        self.stdout.write(f"{mode}: to create/created={counts['created']} "
                          f"existing={counts['existing']} skipped={counts['skipped']}")

    def _specs(self, temp):
        user = temp.user
        now = timezone.now()
        account = CentreUserAccount.objects.filter(user=user).first()
        main_passed = bool(temp.main_exam_passed or (account and account.exam_status == "Passed"))
        specs = []
        # Registration username: the account username at payment time. Once the
        # main exam is passed the login username was replaced, so recover it from
        # the UserRegistration row, which stored the issued username as `name`.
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
