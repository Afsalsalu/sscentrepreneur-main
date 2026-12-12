"""User credential tracking: events, email status, retry and reset links.

Rules enforced here:
* no password or password hash is ever stored in the tracking tables;
* every operation is idempotent (one event per candidate and event type);
* tracking failures never raise into the calling registration/exam flow;
* email retry never creates or modifies a user.
"""

import logging
from datetime import timedelta

from django.contrib.auth.tokens import PasswordResetTokenGenerator, default_token_generator
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from sib_api_v3_sdk.models import SendSmtpEmail
from sib_api_v3_sdk.rest import ApiException

from .models import UserCredentialEvent, UserCredentialResetLog

logger = logging.getLogger(__name__)

STALE_PENDING = timedelta(minutes=10)
REASON_NOT_ACCEPTED = "Email provider did not accept the message"
REASON_NOT_CONFIGURED = "Email provider is not configured"
REASON_SUPERSEDED = "Username was replaced by a later event"


class MainExamTokenGenerator(PasswordResetTokenGenerator):
    """Reset tokens for MainExamRegistration; invalid once its password changes."""

    key_salt = "web.credential_tracking.MainExamTokenGenerator"

    def _make_hash_value(self, registration, timestamp):
        return f"{registration.pk}{registration.password}{timestamp}"


tec_token_generator = MainExamTokenGenerator()


# ---------------------------------------------------------------- recording
def record_event(event_type, *, temp_user, user, username, source="",
                 payment_ref="", tec_registration=None, generated_at=None,
                 email_status=UserCredentialEvent.EMAIL_PENDING):
    """Create the event once. Returns (event, created); (None, False) on error."""
    try:
        with transaction.atomic():
            event, created = UserCredentialEvent.objects.get_or_create(
                temp_user=temp_user,
                event_type=event_type,
                defaults={
                    "user": user,
                    "username": username or "",
                    "source": source,
                    "payment_ref": payment_ref or "",
                    "tec_registration": tec_registration,
                    "generated_at": generated_at or timezone.now(),
                    "email_status": email_status,
                },
            )
        return event, created
    except IntegrityError:
        # Lost a concurrent race: the committed row is the single event.
        event = UserCredentialEvent.objects.filter(
            temp_user=temp_user, event_type=event_type
        ).first()
        return event, False
    except Exception as exc:
        logger.error("Credential event record failed type=%s error_type=%s",
                     event_type, type(exc).__name__)
        return None, False


def track_and_send(event_type, *, temp_user, user, username, source="",
                   payment_ref="", tec_registration=None):
    """Record the event and send its email only when the event is new."""
    try:
        event, created = record_event(
            event_type, temp_user=temp_user, user=user, username=username,
            source=source, payment_ref=payment_ref, tec_registration=tec_registration,
        )
        if event is not None and created:
            send_event_email(event)
        return event
    except Exception as exc:  # never break the calling flow
        logger.error("Credential tracking failed type=%s error_type=%s",
                     event_type, type(exc).__name__)
        return None


# -------------------------------------------------------------------- email
def _dispatch(event):
    """Call the existing sender for this event. Returns (ok, reason)."""
    from exam import views as exam_views  # late import: exam.views imports web

    if event.event_type == UserCredentialEvent.EVENT_REGISTRATION:
        if event.temp_user is None or event.temp_user.user_id is None:
            return False, "Candidate has no linked user"
        ok = exam_views.tec_email_send(event.temp_user)
    elif event.event_type == UserCredentialEvent.EVENT_TEC_PASSED:
        if event.tec_registration is None:
            return False, "TEC registration record is missing"
        ok = exam_views.tec_passed_email_send(event.tec_registration)
    elif event.event_type == UserCredentialEvent.EVENT_MAIN_EXAM_PASSED:
        from .models import CentreUserAccount

        account = CentreUserAccount.objects.filter(user_id=event.user_id).first()
        if account is None:
            return False, "Centre account is missing"
        ok = exam_views.main_email_send(account)
    else:
        return False, "Unknown event type"
    return (True, "") if ok else (False, REASON_NOT_ACCEPTED)


def is_superseded(event):
    """True when the username issued by this event no longer logs in."""
    if event.event_type == UserCredentialEvent.EVENT_TEC_PASSED:
        return event.tec_registration is None or event.tec_registration.username != event.username
    return event.user is None or event.user.username != event.username


def _claim(event_id, *, require_current=False):
    now = timezone.now()
    with transaction.atomic():
        locked = (UserCredentialEvent.objects.select_for_update()
                  .select_related("user", "temp_user", "tec_registration").get(pk=event_id))
        if locked.email_status == UserCredentialEvent.EMAIL_SENT:
            return None, "already_sent"
        if require_current and is_superseded(locked):
            return None, "superseded"
        in_flight = (
            locked.email_status == UserCredentialEvent.EMAIL_PENDING
            and locked.email_attempts > 0
            and locked.email_last_attempt_at
            and now - locked.email_last_attempt_at < STALE_PENDING
        )
        if in_flight:
            return None, "in_flight"
        locked.email_status = UserCredentialEvent.EMAIL_PENDING
        locked.email_attempts += 1
        locked.email_last_attempt_at = now
        locked.save(update_fields=["email_status", "email_attempts", "email_last_attempt_at"])
        return locked, "claimed"


def send_event_email(event, *, require_current=False):
    """Send (or retry) the credential email. Returns a short outcome string.

    Never creates or alters a user. A SENT event is never re-sent.
    """
    locked, outcome = _claim(event.pk, require_current=require_current)
    if locked is None:
        return outcome
    try:
        ok, reason = _dispatch(locked)
    except Exception as exc:
        logger.error("Credential email dispatch failed event=%s error_type=%s",
                     locked.pk, type(exc).__name__)
        ok, reason = False, f"Unexpected error: {type(exc).__name__}"
    if ok:
        UserCredentialEvent.objects.filter(pk=locked.pk).update(
            email_status=UserCredentialEvent.EMAIL_SENT,
            email_sent_at=timezone.now(),
            email_failure_reason="",
        )
        return "sent"
    UserCredentialEvent.objects.filter(pk=locked.pk).update(
        email_status=UserCredentialEvent.EMAIL_FAILED,
        email_failure_reason=reason[:160],
    )
    return "failed"


# ------------------------------------------------------------ reset links
def _send_html_email(to_email, subject, html):
    from exam import views as exam_views

    api = exam_views._get_brevo_transactional_emails_api()
    if api is None:
        return False, REASON_NOT_CONFIGURED
    message = SendSmtpEmail(
        to=[{"email": to_email}],
        subject=subject,
        html_content=html,
        sender={"name": "Samatwa Service Centre",
                "email": "samatwaservicecenter.gov.in@gmail.com"},
    )
    try:
        api.send_transac_email(message)
        return True, ""
    except ApiException as exc:
        status = getattr(exc, "status", None)
        logger.warning("Reset email failed http_status=%s", status if isinstance(status, int) else "n/a")
        return False, REASON_NOT_ACCEPTED
    except Exception as exc:
        logger.warning("Reset email failed error_type=%s", type(exc).__name__)
        return False, f"Unexpected error: {type(exc).__name__}"


def send_reset_link(event, request, requested_by):
    """Email a tokenised password-set link. No password is generated or sent.

    TEC events reset the TEC (main-exam) password; others reset the account
    password through the existing Django reset confirmation page.
    """
    if event.event_type == UserCredentialEvent.EVENT_TEC_PASSED:
        reg = event.tec_registration
        if reg is None or event.temp_user is None:
            return None, "TEC registration record is missing"
        target, username, to_email = "tec", reg.username, event.temp_user.email
        path = reverse("web:credential_tec_reset_confirm", kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(reg.pk)),
            "token": tec_token_generator.make_token(reg),
        })
    else:
        user = event.user
        if user is None:
            return None, "Linked user is missing"
        target, username, to_email = "account", user.get_username(), user.email or (
            event.temp_user.email if event.temp_user else "")
        path = reverse("web:password_reset_confirm", kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
            "token": default_token_generator.make_token(user),
        })
    if not to_email:
        return None, "No email address on record"

    log = UserCredentialResetLog.objects.create(
        event=event, requested_by=requested_by, target=target)
    link = request.build_absolute_uri(path)
    html = (
        "<p>A password reset was requested for your Samatwa Service Centre account.</p>"
        f"<p><strong>Username:</strong> {username}</p>"
        f"<p>Set a new password using this secure, time-limited link:</p>"
        f"<p><a href='{link}'>{link}</a></p>"
        "<p>If you did not expect this, ignore this email.</p>"
        "<p>Best regards,<br>The SSC Team</p>"
    )
    ok, reason = _send_html_email(to_email, "Set your new password", html)
    log.email_status = "sent" if ok else "failed"
    log.failure_reason = reason[:160]
    log.save(update_fields=["email_status", "failure_reason"])
    return log, ("" if ok else reason)
