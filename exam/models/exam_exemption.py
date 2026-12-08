from django.conf import settings
from django.db import models
from django.utils import timezone

from .user_registration import TemporaryUser


class MainExamExemption(models.Model):
    """An audited administrative approval that is separate from exam results."""

    STATUS_APPROVED = "approved"
    STATUS_CHOICES = ((STATUS_APPROVED, "Approved"),)

    CENTRE_PENDING = "pending"
    CENTRE_READY = "ready"
    CENTRE_FAILED = "failed"
    CENTRE_STATUS_CHOICES = (
        (CENTRE_PENDING, "Pending"),
        (CENTRE_READY, "Ready"),
        (CENTRE_FAILED, "Failed"),
    )

    SYNC_PENDING = "pending"
    SYNC_SUCCEEDED = "succeeded"
    SYNC_FAILED = "failed"
    SYNC_AMBIGUOUS = "ambiguous"
    SYNC_REJECTED = "rejected"
    SYNC_STATUS_CHOICES = (
        (SYNC_PENDING, "Pending"),
        (SYNC_SUCCEEDED, "Succeeded"),
        (SYNC_FAILED, "Failed"),
        (SYNC_AMBIGUOUS, "Needs reconciliation"),
        (SYNC_REJECTED, "Rejected"),
    )

    EMAIL_PENDING = "pending"
    EMAIL_SENDING = "sending"
    EMAIL_SENT = "sent"
    EMAIL_FAILED = "failed"
    EMAIL_AMBIGUOUS = "ambiguous"
    EMAIL_STATUS_CHOICES = (
        (EMAIL_PENDING, "Pending"),
        (EMAIL_SENDING, "Sending"),
        (EMAIL_SENT, "Email sent"),
        (EMAIL_FAILED, "Failed"),
        (EMAIL_AMBIGUOUS, "Needs reconciliation"),
    )

    candidate = models.OneToOneField(
        TemporaryUser,
        on_delete=models.PROTECT,
        related_name="main_exam_exemption",
    )
    tec_number = models.CharField(max_length=255, blank=True, db_index=True)
    status = models.CharField(
        max_length=24, choices=STATUS_CHOICES, default=STATUS_APPROVED
    )
    details_verified = models.BooleanField(default=False)
    eligibility_confirmed = models.BooleanField(default=False)
    approved_by_name = models.CharField(max_length=255)
    exemption_reason = models.TextField()
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="submitted_main_exam_exemptions",
    )
    approved_at = models.DateTimeField(default=timezone.now, editable=False)

    centre_account_status = models.CharField(
        max_length=24,
        choices=CENTRE_STATUS_CHOICES,
        default=CENTRE_PENDING,
    )
    centre_account_id = models.PositiveBigIntegerField(null=True, blank=True)
    centre_account_message = models.TextField(blank=True, default="")

    sync_status = models.CharField(
        max_length=24,
        choices=SYNC_STATUS_CHOICES,
        default=SYNC_PENDING,
    )
    sync_message = models.TextField(blank=True, default="")
    sync_attempted_at = models.DateTimeField(null=True, blank=True)

    email_status = models.CharField(
        max_length=24,
        choices=EMAIL_STATUS_CHOICES,
        default=EMAIL_PENDING,
    )
    email_message = models.TextField(blank=True, default="")
    email_sent_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-approved_at", "-id")

    def __str__(self):
        return f"{self.tec_number or self.candidate_id} - Main Exam Exemption"
