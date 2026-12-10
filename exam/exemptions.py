"""Administrative Main Exam exemptions and their idempotent fulfilment steps."""

from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from integrations.services import sync_exempted_user
from web.models import CentreUserAccount

from .local_accounts import (
    LocalCentreUserAccountError,
    ensure_centre_user_account_for_exemption,
)
from .models import (
    DocumentValidation,
    MainExamExemption,
    MainExamProgress,
    TecExamProgress,
)
from .models.user_registration import MainExamRegistration, TemporaryUser


APPROVER_USERTYPES = {"Administrator", "HeadOffice", "Employee"}


class ExemptionApprovalError(ValueError):
    """A safe validation error for a staff approval request."""


@dataclass
class ApprovalOutcome:
    exemption: MainExamExemption
    result: str
    reason: str = ""


def can_approve_exemptions(user):
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and (user.is_superuser or user.is_staff or user.usertype in APPROVER_USERTYPES)
    )


def tec_registration_for(candidate):
    if not candidate.user_id:
        return None
    return (
        MainExamRegistration.objects.filter(user_id=candidate.user_id)
        .order_by("-id")
        .first()
    )


def exemption_ineligibility_reasons(candidate):
    """Reuse the current TEC/document gates without treating valid details as approval."""
    reasons = []
    if not candidate.user_id:
        reasons.append("Candidate has no authenticated account.")
    if not candidate.payment:
        reasons.append("Registration payment is not complete.")

    passed_tec_count = TecExamProgress.objects.filter(
        user=candidate, status="Passed"
    ).count()
    if passed_tec_count < 5:
        reasons.append("All five TEC assessments must be passed.")

    if not DocumentValidation.objects.filter(
        user=candidate, status__in=DocumentValidation.VERIFIED_STATUSES
    ).exists():
        reasons.append("Document verification is not complete.")

    if tec_registration_for(candidate) is None:
        reasons.append("The candidate has no TEC Number registration.")

    if candidate.main_exam_passed or MainExamProgress.objects.filter(
        user_id=candidate.user_id, status="Passed"
    ).exists():
        reasons.append("The candidate already has a recorded Main Exam pass.")
    return reasons


def _clean_required(value, label):
    value = str(value or "").strip()
    if not value:
        raise ExemptionApprovalError(f"{label} is required.")
    return value


def approve_main_exam_exemption(
    candidate_id,
    *,
    approved_by_name,
    exemption_reason,
    details_verified,
    eligibility_confirmed,
    submitted_by,
    schedule_processing=True,
):
    """Create one audited approval, then fulfil it only after that commit."""
    if not can_approve_exemptions(submitted_by):
        raise ExemptionApprovalError("You are not authorized to approve exemptions.")
    approved_by_name = _clean_required(approved_by_name, "Approved By (Staff Name)")
    exemption_reason = _clean_required(exemption_reason, "Exemption Reason")
    if not details_verified:
        raise ExemptionApprovalError("Confirm that the candidate details were verified.")
    if not eligibility_confirmed:
        raise ExemptionApprovalError("Confirm that the candidate is eligible for exemption.")

    with transaction.atomic():
        candidate = (
            TemporaryUser.objects.select_for_update()
            .select_related("user")
            .get(pk=candidate_id)
        )
        existing = (
            MainExamExemption.objects.select_for_update()
            .filter(candidate_id=candidate.pk)
            .first()
        )
        if existing:
            outcome = ApprovalOutcome(existing, "already_approved")
        else:
            reasons = exemption_ineligibility_reasons(candidate)
            if reasons:
                raise ExemptionApprovalError(" ".join(reasons))
            registration = tec_registration_for(candidate)
            try:
                # Keep the uniqueness race inside a savepoint so the outer
                # approval transaction remains queryable after IntegrityError.
                with transaction.atomic():
                    exemption = MainExamExemption.objects.create(
                        candidate=candidate,
                        tec_number=registration.username if registration else "",
                        status=MainExamExemption.STATUS_APPROVED,
                        details_verified=True,
                        eligibility_confirmed=True,
                        approved_by_name=approved_by_name,
                        exemption_reason=exemption_reason,
                        submitted_by=submitted_by,
                    )
            except IntegrityError as exc:
                try:
                    exemption = MainExamExemption.objects.select_for_update().get(
                        candidate_id=candidate.pk
                    )
                except MainExamExemption.DoesNotExist as lookup_exc:
                    raise ExemptionApprovalError(
                        "The approval could not be saved because the candidate changed concurrently."
                    ) from lookup_exc
                outcome = ApprovalOutcome(exemption, "already_approved")
            else:
                outcome = ApprovalOutcome(exemption, "approved")

        if schedule_processing and outcome.exemption.centre_account_status == MainExamExemption.CENTRE_PENDING:
            exemption_id = outcome.exemption.pk
            transaction.on_commit(lambda: process_exemption(exemption_id))
    return outcome


def _save_exemption(exemption_id, **values):
    with transaction.atomic():
        exemption = MainExamExemption.objects.select_for_update().get(pk=exemption_id)
        for field, value in values.items():
            setattr(exemption, field, value)
        exemption.save(update_fields=[*values.keys(), "updated_at"])
        return exemption


def _ensure_local_account(exemption_id):
    with transaction.atomic():
        exemption = (
            MainExamExemption.objects.select_for_update()
            .select_related("candidate__user")
            .get(pk=exemption_id)
        )
        candidate = exemption.candidate
        source_user = candidate.user
        if source_user is None:
            raise LocalCentreUserAccountError("candidate has no authenticated source user")

        account = CentreUserAccount.objects.filter(
            Q(user_id=source_user.pk)
            | Q(source_system="sscentrepreneur", source_candidate_id=candidate.pk)
        ).first()
        if account and account.username:
            username = account.username
        else:
            from exam.views import generate_main_username

            username = generate_main_username()

        # The existing normal flow uses the generated centre username as the
        # candidate's login. Exemption uses the same convention, without
        # changing any exam-result field.
        if source_user.username != username:
            source_user.username = username
            source_user.save(update_fields=["username"])

        account = ensure_centre_user_account_for_exemption(
            candidate,
            source_user,
            username=username,
            completed_at=None,
        )
        exemption.centre_account_status = MainExamExemption.CENTRE_READY
        exemption.centre_account_id = account.pk
        exemption.centre_account_message = "Local CentreUserAccount is ready."
        exemption.save(
            update_fields=[
                "centre_account_status",
                "centre_account_id",
                "centre_account_message",
                "updated_at",
            ]
        )
        return exemption, account


def _sync_account(exemption_id, *, retry=False):
    with transaction.atomic():
        exemption = (
            MainExamExemption.objects.select_for_update()
            .select_related("candidate__user")
            .get(pk=exemption_id)
        )
        if exemption.sync_status == MainExamExemption.SYNC_SUCCEEDED:
            return exemption
        if not retry and exemption.sync_status != MainExamExemption.SYNC_PENDING:
            return exemption
        exemption.sync_attempted_at = timezone.now()
        exemption.save(update_fields=["sync_attempted_at", "updated_at"])
        candidate = exemption.candidate

    result = sync_exempted_user(candidate, exemption)
    with transaction.atomic():
        exemption = MainExamExemption.objects.select_for_update().get(pk=exemption_id)
        if result.success:
            exemption.sync_status = MainExamExemption.SYNC_SUCCEEDED
        elif result.status == MainExamExemption.SYNC_AMBIGUOUS:
            exemption.sync_status = MainExamExemption.SYNC_AMBIGUOUS
        elif result.status == MainExamExemption.SYNC_REJECTED:
            exemption.sync_status = MainExamExemption.SYNC_REJECTED
        else:
            exemption.sync_status = MainExamExemption.SYNC_FAILED
        exemption.sync_message = result.message
        exemption.save(update_fields=["sync_status", "sync_message", "updated_at"])
        return exemption


def _send_account_email(exemption_id, *, retry=False):
    with transaction.atomic():
        exemption = (
            MainExamExemption.objects.select_for_update()
            .select_related("candidate__user")
            .get(pk=exemption_id)
        )
        if exemption.sync_status != MainExamExemption.SYNC_SUCCEEDED:
            return exemption
        if exemption.email_status == MainExamExemption.EMAIL_SENT:
            return exemption
        if exemption.email_status == MainExamExemption.EMAIL_SENDING:
            return exemption
        if not retry and exemption.email_status != MainExamExemption.EMAIL_PENDING:
            return exemption
        account = CentreUserAccount.objects.filter(pk=exemption.centre_account_id).first()
        if not account:
            return _save_exemption(
                exemption_id,
                email_status=MainExamExemption.EMAIL_FAILED,
                email_message="Local CentreUserAccount is not available.",
            )
        existing_registration = MainExamRegistration.objects.filter(
            user_id=account.user_id, is_mail_send=True
        ).first()
        if existing_registration:
            return _save_exemption(
                exemption_id,
                email_status=MainExamExemption.EMAIL_SENT,
                email_message="Email sent (existing credentials-email record).",
                email_sent_at=exemption.email_sent_at or timezone.now(),
            )
        exemption.email_status = MainExamExemption.EMAIL_SENDING
        exemption.email_message = ""
        exemption.save(update_fields=["email_status", "email_message", "updated_at"])

    try:
        from exam.views import main_email_send

        sent = bool(main_email_send(account))
        error = "Email sent" if sent else "Credential email was not accepted by the email provider."
        status = MainExamExemption.EMAIL_SENT if sent else MainExamExemption.EMAIL_FAILED
        sent_at = timezone.now() if sent else None
    except Exception as exc:  # Provider failures must not roll back approval.
        sent = False
        status = MainExamExemption.EMAIL_AMBIGUOUS
        sent_at = None
        error = f"Credential email result could not be confirmed: {exc.__class__.__name__}"

    saved = _save_exemption(
        exemption_id,
        email_status=status,
        email_message=error,
        email_sent_at=sent_at,
    )
    if sent:
        MainExamRegistration.objects.filter(user_id=account.user_id).update(
            is_mail_send=True
        )
    return saved


def process_exemption(exemption_id, stage=None):
    """Run local provisioning, sync, and email as independently retryable stages."""
    try:
        exemption, _account = _ensure_local_account(exemption_id)
    except (MainExamExemption.DoesNotExist, LocalCentreUserAccountError, ValidationError) as exc:
        return _save_exemption(
            exemption_id,
            centre_account_status=MainExamExemption.CENTRE_FAILED,
            centre_account_message=str(exc),
        )

    retry_sync = stage == "sync"
    exemption = _sync_account(exemption_id, retry=retry_sync)
    if exemption.sync_status != MainExamExemption.SYNC_SUCCEEDED:
        return exemption

    retry_email = stage == "email"
    return _send_account_email(exemption_id, retry=retry_email)


def retry_exemption_stage(exemption_id, stage):
    if stage not in {"centre", "sync", "email"}:
        raise ExemptionApprovalError("Unknown exemption retry stage.")
    return process_exemption(exemption_id, stage=stage)
