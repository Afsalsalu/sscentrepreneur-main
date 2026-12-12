"""Convert legacy plaintext MainExamRegistration.password values to hashes.

* Dry-run by default: strictly read-only, nothing is written.
* ``--apply`` hashes plaintext rows. It is idempotent and safe to re-run:
  already-hashed rows are skipped and each row is updated only if it still
  holds the exact value that was read (a concurrent change is never overwritten).
* Each row commits independently, so an interruption leaves a valid mix of
  hashed and plaintext rows; login (exam.main_exam_passwords) accepts both.
* ``--apply`` must be run only after the password-compatible code is live and
  the service has been restarted, hence the explicit confirmation flag.
* Password values are never printed or logged.
"""

import logging

from django.core.management.base import BaseCommand, CommandError

from exam.main_exam_passwords import hash_main_exam_password, is_hashed
from exam.models.user_registration import MainExamRegistration

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Hash plaintext MainExamRegistration passwords. Dry-run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Write changes (default is a read-only dry run).")
        parser.add_argument(
            "--confirm-new-code-live",
            action="store_true",
            help="Required with --apply: confirms the hash-compatible code is deployed AND "
                 "the service was restarted, so running workers can verify hashed passwords.",
        )

    def handle(self, *args, **options):
        apply = options["apply"]
        if apply and not options["confirm_new_code_live"]:
            raise CommandError(
                "--apply requires --confirm-new-code-live. Restart the service on the new code "
                "first: workers still running the old code cannot log in hashed TEC passwords."
            )

        rows = list(MainExamRegistration.objects.values_list("pk", "password"))
        total = len(rows)
        plaintext = [(pk, stored) for pk, stored in rows if not is_hashed(stored)]
        already_hashed = total - len(plaintext)
        updated = skipped = failed = 0

        if apply:
            for pk, stored in plaintext:
                try:
                    changed = MainExamRegistration.objects.filter(pk=pk, password=stored).update(
                        password=hash_main_exam_password(stored)
                    )
                except Exception as exc:
                    failed += 1
                    logger.error("hash_main_exam_passwords failed pk=%s error_type=%s", pk, type(exc).__name__)
                    continue
                if changed:
                    updated += 1
                else:
                    skipped += 1  # row changed since it was read; next run handles it
            remaining = sum(
                1 for _, stored in MainExamRegistration.objects.values_list("pk", "password")
                if not is_hashed(stored)
            )
        else:
            remaining = len(plaintext)

        skipped += already_hashed
        mode = "APPLIED" if apply else "DRY RUN (read-only, nothing written)"
        summary = (
            f"hash_main_exam_passwords {mode}\n"
            f"  total records found:        {total}\n"
            f"  records processed:          {total}\n"
            f"  records updated:            {updated}\n"
            f"  records skipped:            {skipped} (already hashed: {already_hashed})\n"
            f"  records failed:             {failed}\n"
            f"  remaining plaintext count:  {remaining}"
        )
        self.stdout.write(summary)
        logger.info("hash_main_exam_passwords apply=%s total=%s updated=%s skipped=%s failed=%s remaining=%s",
                    apply, total, updated, skipped, failed, remaining)
        if failed:
            raise CommandError(f"{failed} record(s) failed; re-run after checking the application log.")
