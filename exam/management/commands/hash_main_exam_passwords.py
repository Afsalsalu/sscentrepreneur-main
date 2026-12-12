"""Convert legacy plaintext MainExamRegistration.password values to hashes.

Dry-run by default; --apply writes. Idempotent: already-hashed rows are skipped.
Login (exam.main_exam_passwords) accepts both forms, so this can run any time.
Never prints password values.
"""

from django.core.management.base import BaseCommand

from exam.main_exam_passwords import hash_main_exam_password, is_hashed
from exam.models.user_registration import MainExamRegistration


class Command(BaseCommand):
    help = "Hash plaintext MainExamRegistration passwords. Dry-run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        legacy = hashed = 0
        for pk, stored in MainExamRegistration.objects.values_list("pk", "password").iterator():
            if is_hashed(stored):
                hashed += 1
                continue
            legacy += 1
            if options["apply"]:
                MainExamRegistration.objects.filter(pk=pk, password=stored).update(
                    password=hash_main_exam_password(stored))
        mode = "APPLIED" if options["apply"] else "DRY RUN (no changes written)"
        self.stdout.write(f"{mode}: plaintext_rows={legacy} already_hashed={hashed}")
