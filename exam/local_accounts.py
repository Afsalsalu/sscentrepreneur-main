"""Local CentreUserAccount lifecycle for completed main exams."""

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.utils import timezone

from web.models import CentreUserAccount


class LocalCentreUserAccountError(Exception):
    """A safe, user-facing classification for local account failures."""


_SOURCE_SYSTEM = "sscentrepreneur"


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _required_digits(value, length):
    digits = "".join(character for character in str(value or "") if character.isdigit())
    if len(digits) != length or (length > 1 and digits.startswith("0")):
        raise LocalCentreUserAccountError("required numeric candidate data is invalid")
    return int(digits)


def _state_value(value):
    token = str(value or "").strip().casefold()
    for choice_value, label in CentreUserAccount.STATE_CHOICES:
        if token in {choice_value.casefold(), label.casefold()}:
            return choice_value
    raise LocalCentreUserAccountError("required candidate state is invalid")


def _rural_area_value(value):
    token = str(value or "").strip().casefold()
    values = {
        "panchayath": "panchayat",
        "panchayat": "panchayat",
        "muncipality": "municipality",
        "municipality": "municipality",
        "corporation": "corporation",
    }
    return values.get(token)


def _candidate_values(
    candidate,
    source_user,
    username,
    completed_at=None,
    *,
    exam_status="Passed",
    populate_completion=True,
):
    owner_name = str(candidate.name or "").strip()
    if not owner_name:
        raise LocalCentreUserAccountError("required candidate name is missing")

    email = str(candidate.email or "").strip()
    try:
        validate_email(email)
    except ValidationError as exc:
        raise LocalCentreUserAccountError("required candidate email is invalid") from exc

    address = str(candidate.address or "").strip()
    if candidate.lattitude is not None and candidate.longitude is not None:
        location = f"{candidate.lattitude},{candidate.longitude}"
    elif address:
        location = address
    else:
        raise LocalCentreUserAccountError("required candidate location is missing")

    mobile = _required_digits(candidate.mobile, 10)
    aadhaar_number = _required_digits(candidate.aadhaar_number, 12)
    state = _state_value(candidate.state)

    values = {
        "username": str(username or "").strip(),
        "name": owner_name,
        "owner_centre": owner_name,
        "mobile": mobile,
        "aadhaar_number": aadhaar_number,
        # PAN is optional for exam registrations, but the production schema
        # requires a concrete value when a new centre row is inserted.
        "pan_card_number": "",
        "email": email,
        "centre_phone_number": mobile,
        "state": state,
        "location": location,
        "source_system": _SOURCE_SYSTEM,
        "source_user_id": source_user.pk,
        "source_candidate_id": candidate.pk,
        "exam_status": exam_status,
        "exam_completed_at": (
            completed_at or timezone.now()
            if exam_status == "Passed" and populate_completion
            else completed_at
        ),
        "is_approved": False,
        "is_olduser": False,
    }

    optional_values = {
        "photo": candidate.photo,
        "district": str(candidate.district or "").strip(),
        "rural_areas": _rural_area_value(candidate.local_body),
        "ward_number": str(candidate.ward_number or "").strip(),
        "centre_name": str(candidate.panchayat or "").strip(),
        "centre_email": email,
        "another_name": str(candidate.another_name or "").strip(),
        "centre_owner_address": address,
    }
    values.update({field: value for field, value in optional_values.items() if not _blank(value)})
    return values


def _account_values(user, temp_user, username):
    """Keep the historical validation helper contract for repair commands."""
    values = _candidate_values(temp_user, user, username, None)
    values["user"] = user
    return values


def _find_existing(source_user, candidate):
    by_user = CentreUserAccount.objects.select_for_update().filter(user=source_user).first()
    by_source = CentreUserAccount.objects.select_for_update().filter(
        source_system=_SOURCE_SYSTEM,
        source_candidate_id=candidate.pk,
    ).first()
    if by_user and by_source and by_user.pk != by_source.pk:
        raise LocalCentreUserAccountError("candidate maps to duplicate local accounts")
    account = by_user or by_source
    if account and account.user_id not in (None, source_user.pk):
        raise LocalCentreUserAccountError("candidate maps to another local user")
    return account


def _ensure_account(
    candidate,
    source_user,
    username,
    completed_at,
    *,
    exam_status="Passed",
    update_exam_status=True,
    populate_completion=True,
):
    values = _candidate_values(
        candidate,
        source_user,
        username,
        completed_at,
        exam_status=exam_status,
        populate_completion=populate_completion,
    )
    with transaction.atomic():
        account = _find_existing(source_user, candidate)
        if account is None:
            account = CentreUserAccount(user=source_user, **values)
            account.full_clean()
            account.save(force_insert=True)
            return account

        if account.source_candidate_id not in (None, candidate.pk):
            raise LocalCentreUserAccountError("local account belongs to another candidate")
        if account.source_user_id not in (None, source_user.pk):
            raise LocalCentreUserAccountError("local account belongs to another source user")

        changed_fields = []
        if account.user_id is None:
            account.user = source_user
            changed_fields.append("user")

        for field, value in values.items():
            current = getattr(account, field)
            should_update = (
                field == "exam_status"
                and (
                    update_exam_status
                    or (exam_status == "Passed" and current == "Exempted")
                )
                and current != value
            )
            if not should_update:
                should_update = _blank(current)
            if should_update and not _blank(value):
                setattr(account, field, value)
                changed_fields.append(field)

        if changed_fields:
            account.full_clean(exclude=["rural_areas"])
            account.save(update_fields=sorted(set(changed_fields)))
        return account


def ensure_centre_user_account_for_pass(candidate, source_user, username="", completed_at=None):
    """Create or repair the candidate's local account without overwriting valid data."""
    try:
        return _ensure_account(candidate, source_user, username, completed_at)
    except ValidationError as exc:
        raise LocalCentreUserAccountError("local CentreUserAccount validation failed") from exc
    except IntegrityError:
        # A concurrent callback may have won the unique user/source race. Retry
        # against the committed row, then surface any remaining conflict safely.
        try:
            return _ensure_account(candidate, source_user, username, completed_at)
        except (ValidationError, IntegrityError, LocalCentreUserAccountError) as exc:
            raise LocalCentreUserAccountError("local CentreUserAccount duplicate or integrity conflict") from exc


def ensure_centre_user_account_for_exemption(
    candidate, source_user, username="", completed_at=None
):
    """Create/repair a qualified account without fabricating exam completion."""
    try:
        return _ensure_account(
            candidate,
            source_user,
            username,
            completed_at,
            exam_status="Passed",
            update_exam_status=False,
            populate_completion=False,
        )
    except ValidationError as exc:
        raise LocalCentreUserAccountError("local CentreUserAccount validation failed") from exc
    except IntegrityError:
        try:
            return _ensure_account(
                candidate,
                source_user,
                username,
                completed_at,
                exam_status="Passed",
                update_exam_status=False,
                populate_completion=False,
            )
        except (ValidationError, IntegrityError, LocalCentreUserAccountError) as exc:
            raise LocalCentreUserAccountError(
                "local CentreUserAccount duplicate or integrity conflict"
            ) from exc
