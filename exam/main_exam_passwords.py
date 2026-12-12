"""Hashing helpers for MainExamRegistration.password.

Legacy rows hold the plaintext password; new rows hold a Django hash. Login
accepts both and upgrades a legacy row to a hash on the first successful login.
"""

from django.contrib.auth.hashers import (
    check_password,
    identify_hasher,
    make_password,
)
from django.utils.crypto import constant_time_compare


def is_hashed(stored):
    try:
        identify_hasher(stored or "")
    except ValueError:
        return False
    return True


def hash_main_exam_password(raw):
    return make_password(str(raw))


def verify_main_exam_password(registration, raw):
    """Return True if `raw` matches. Upgrades legacy plaintext rows in place."""
    stored = registration.password or ""
    if is_hashed(stored):
        return check_password(raw, stored)
    if constant_time_compare(stored, raw):
        registration.password = hash_main_exam_password(raw)
        registration.save(update_fields=["password"])
        return True
    return False
