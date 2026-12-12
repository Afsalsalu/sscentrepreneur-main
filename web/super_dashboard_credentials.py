"""Super-user dashboard: User Credentials tracking (superusers only)."""

from django import forms
from django.contrib import messages
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.hashers import make_password
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.views import View
from django.views.generic import TemplateView

from exam.models import MainExamProgress, TecExamProgress
from exam.models.user_registration import MainExamRegistration

from .credential_tracking import (
    REASON_SUPERSEDED,
    is_superseded,
    send_event_email,
    send_reset_link,
    tec_token_generator,
)
from .models import UserCredentialEvent
from .super_dashboard import SuperUserRequiredMixin, _human_datetime
from .super_dashboard_pages import (
    SuperDashboardPageMixin,
    _apply_date_filter,
    _list_date_filter,
    _paginate,
)

LIST_URL = "web:super_credentials"


class SuperCredentialListView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/credentials/list.html"
    page_title = "User Credentials"
    page_description = "Usernames issued at registration payment, TEC pass and Main Exam pass. Passwords are never shown."
    page_kicker = "User management"
    active_nav = "credentials"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        get = self.request.GET
        qs = UserCredentialEvent.objects.select_related("temp_user", "user")
        for param, lookup in (
            ("name", "temp_user__name__icontains"),
            ("mobile", "temp_user__mobile__icontains"),
            ("email", "temp_user__email__icontains"),
            ("username", "username__icontains"),
        ):
            value = (get.get(param) or "").strip()
            if value:
                qs = qs.filter(**{lookup: value})
        event_type = (get.get("event_type") or "").strip()
        if event_type in dict(UserCredentialEvent.EVENT_CHOICES):
            qs = qs.filter(event_type=event_type)
        email_status = (get.get("email_status") or "").strip()
        if email_status in dict(UserCredentialEvent.EMAIL_CHOICES):
            qs = qs.filter(email_status=email_status)
        date_filter = _list_date_filter(self.request)
        qs = _apply_date_filter(qs, "generated_at", date_filter)
        pagination = _paginate(self.request, qs.order_by("-generated_at", "-id"))
        start = (pagination["page_obj"].number - 1) * pagination["page_obj"].paginator.per_page
        rows = []
        for index, event in enumerate(pagination["page_obj"].object_list, start=start + 1):
            candidate = event.temp_user
            rows.append({
                "index": index,
                "event": event,
                "name": candidate.name if candidate else "—",
                "mobile": candidate.mobile if candidate else "—",
                "email": (candidate.email if candidate else "") or (event.user.email if event.user else "") or "—",
                "event_date": _human_datetime(_event_date(event)),
                "generated": _human_datetime(event.generated_at),
                "sent": _human_datetime(event.email_sent_at) if event.email_sent_at else "—",
                "url": reverse("web:super_credential_detail", args=[event.pk]),
            })
        context.update({
            "rows": rows,
            "pagination": pagination,
            "list_count": pagination["count"],
            "get": {k: (get.get(k) or "") for k in ("name", "mobile", "email", "username", "event_type", "email_status", "from", "to")},
            "event_choices": UserCredentialEvent.EVENT_CHOICES,
            "email_choices": UserCredentialEvent.EMAIL_CHOICES,
            "date_error": date_filter["error"],
            "reset_url": reverse(LIST_URL),
        })
        return context


def _event_date(event):
    """Registration date for payment events; completion date for exam events."""
    candidate = event.temp_user
    if event.event_type == UserCredentialEvent.EVENT_REGISTRATION:
        return candidate.registration_date if candidate else None
    if event.event_type == UserCredentialEvent.EVENT_MAIN_EXAM_PASSED and event.user_id:
        passed = (MainExamProgress.objects.filter(user_id=event.user_id, status="Passed")
                  .order_by("-completed_at").first())
        if passed and passed.completed_at:
            return passed.completed_at
    return event.generated_at


class SuperCredentialDetailView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/credentials/detail.html"
    page_title = "Credential Details"
    page_description = "Credential event, email delivery and password-reset history."
    page_kicker = "User management"
    active_nav = "credentials"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        event = get_object_or_404(
            UserCredentialEvent.objects.select_related("temp_user", "user", "tec_registration"),
            pk=self.kwargs["pk"],
        )
        candidate = event.temp_user
        tec_passed = (TecExamProgress.objects.filter(user=candidate, status="Passed").count()
                      if candidate else 0)
        history = (UserCredentialEvent.objects.filter(temp_user=candidate).order_by("generated_at", "id")
                   if candidate else [event])
        context.update({
            "event": event,
            "candidate": candidate,
            "account_user": event.user,
            "account_type": getattr(event.user, "usertype", "") if event.user else "",
            "tec_passed_count": tec_passed,
            "main_exam_passed": bool(candidate and candidate.main_exam_passed),
            "event_date": _human_datetime(_event_date(event)),
            "generated": _human_datetime(event.generated_at),
            "sent": _human_datetime(event.email_sent_at) if event.email_sent_at else "—",
            "history": history,
            "reset_logs": event.reset_logs.select_related("requested_by")[:20],
            "superseded": is_superseded(event),
            "list_url": reverse(LIST_URL),
            "breadcrumbs": [
                {"label": "Overview", "url": reverse("web:super_dashboard")},
                {"label": "User Credentials", "url": reverse(LIST_URL)},
                {"label": event.username, "url": ""},
            ],
        })
        return context


class _PostOnlyEventView(SuperUserRequiredMixin, View):
    http_method_names = ["post"]

    def event(self):
        return get_object_or_404(
            UserCredentialEvent.objects.select_related("temp_user", "user", "tec_registration"),
            pk=self.kwargs["pk"],
        )

    def back(self, event):
        return redirect("web:super_credential_detail", pk=event.pk)


class SuperCredentialRetryEmailView(_PostOnlyEventView):
    def post(self, request, pk):
        event = self.event()
        outcome = send_event_email(event, require_current=True)
        if outcome == "sent":
            messages.success(request, "Credential email sent.")
        elif outcome == "already_sent":
            messages.info(request, "The email was already sent; nothing was re-sent.")
        elif outcome == "in_flight":
            messages.warning(request, "An email attempt is already in progress. Try again shortly.")
        elif outcome == "superseded":
            messages.warning(request, f"{REASON_SUPERSEDED}. Use Reset password instead.")
        else:
            messages.error(request, "The email could not be sent. See the failure reason below.")
        return self.back(event)


class SuperCredentialResetPasswordView(_PostOnlyEventView):
    def post(self, request, pk):
        event = self.event()
        log, error = send_reset_link(event, request, request.user)
        if log is not None and not error:
            messages.success(request, "A secure password-reset link was emailed to the user.")
        elif log is not None:
            messages.error(request, f"The reset link could not be emailed: {error}")
        else:
            messages.error(request, error)
        return self.back(event)


# ---- public, token-protected page for TEC (main-exam) password reset ----
class _TecPasswordForm(forms.Form):
    password1 = forms.CharField(label="New password", widget=forms.PasswordInput, strip=False)
    password2 = forms.CharField(label="Confirm new password", widget=forms.PasswordInput, strip=False)

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2:
            if p1 != p2:
                raise forms.ValidationError("The two passwords do not match.")
            validate_password(p1)
        return data


def tec_reset_confirm(request, uidb64, token):
    try:
        registration = MainExamRegistration.objects.get(pk=force_str(urlsafe_base64_decode(uidb64)))
    except (TypeError, ValueError, OverflowError, MainExamRegistration.DoesNotExist):
        registration = None
    valid = registration is not None and tec_token_generator.check_token(registration, token)
    form = None
    done = False
    if valid:
        form = _TecPasswordForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            registration.password = make_password(form.cleaned_data["password1"])
            registration.save(update_fields=["password"])
            done, valid = True, False
    response = render(request, "web/super_dashboard/credentials/tec_reset_confirm.html",
                      {"valid": valid, "form": form, "done": done})
    response["Referrer-Policy"] = "origin"
    return response
