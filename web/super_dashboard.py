"""Protected, read-only business dashboard for SS Centrepreneur superusers."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.auth.views import PasswordChangeView
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.urls import NoReverseMatch, reverse, reverse_lazy
from django.utils import timezone
from django.views.generic import TemplateView

from exam.constants import PaymentStatus
from exam.models import (
    DocumentValidation,
    ExamCategory,
    MainExamProgress,
    MainExamQuestion,
    Payment,
    Question,
    TecExamProgress,
)
from exam.models.user_registration import Certificate, ExamValidation, Resources, TemporaryUser, UserRegistration

from .forms import CustomPasswordChangeForm
from .models import CentreUserAccount, MainCertificatePayment


INDIA_TZ = ZoneInfo("Asia/Kolkata")
DEFAULT_RANGE = "30d"
TREND_OPTIONS = (7, 30, 90)


def _local_now():
    return timezone.now().astimezone(INDIA_TZ)


def _local_date_start(value):
    return timezone.make_aware(datetime.combine(value, time.min), INDIA_TZ)


def _local_date_end(value):
    return _local_date_start(value + timedelta(days=1))


def _safe_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _format_number(value):
    return f"{int(value or 0):,}"


def _format_amount(value):
    if value is None:
        return "—"
    return f"₹{value:,.2f}"


def _admin_url(name, query=""):
    try:
        return f"{reverse(name)}{query}"
    except NoReverseMatch:
        return reverse("admin:index")


def _admin_object_url(name, pk):
    try:
        return reverse(name, args=[pk])
    except NoReverseMatch:
        return reverse("admin:index")


def _human_datetime(value):
    if not value:
        return "Date unavailable"
    if isinstance(value, datetime):
        if timezone.is_naive(value):
            value = timezone.make_aware(value, INDIA_TZ)
        return timezone.localtime(value, INDIA_TZ).strftime("%d %b %Y, %I:%M %p")
    return value.strftime("%d %b %Y")


def _sort_datetime(value):
    if not value:
        return datetime.min.replace(tzinfo=INDIA_TZ)
    if isinstance(value, datetime):
        return value if timezone.is_aware(value) else timezone.make_aware(value, INDIA_TZ)
    return timezone.make_aware(datetime.combine(value, time.min), INDIA_TZ)


def _date_filter(request):
    today = _local_now().date()
    selected = request.GET.get("range", DEFAULT_RANGE)
    error = ""

    if selected == "today":
        start_date = end_date = today
        label = "Today"
    elif selected == "7d":
        start_date, end_date = today - timedelta(days=6), today
        label = "Last 7 days"
    elif selected == "90d":
        start_date, end_date = today - timedelta(days=89), today
        label = "Last 90 days"
    elif selected == "month":
        start_date, end_date = today.replace(day=1), today
        label = "This month"
    elif selected == "custom":
        from_value = request.GET.get("from", "")
        to_value = request.GET.get("to", "")
        start_date = _safe_date(from_value)
        end_date = _safe_date(to_value)
        if not start_date or not end_date or start_date > end_date:
            selected = DEFAULT_RANGE
            start_date, end_date = today - timedelta(days=29), today
            label = "Last 30 days"
            error = "Enter a valid custom date range to apply it."
        else:
            label = "Custom range"
    else:
        selected = DEFAULT_RANGE
        start_date, end_date = today - timedelta(days=29), today
        label = "Last 30 days"

    return {
        "key": selected,
        "label": label,
        "start": start_date,
        "end": end_date,
        "start_value": start_date.isoformat(),
        "end_value": end_date.isoformat(),
        "error": error,
    }


def _chart_range(date_filter, requested_days):
    if requested_days not in TREND_OPTIONS:
        requested_days = 30
    start = max(date_filter["start"], date_filter["end"] - timedelta(days=requested_days - 1))
    return start, date_filter["end"], requested_days


def _registration_chart(date_filter, requested_days):
    start_date, end_date, requested_days = _chart_range(date_filter, requested_days)
    rows = (
        UserRegistration.objects.filter(
            registration_date__gte=_local_date_start(start_date),
            registration_date__lt=_local_date_end(end_date),
        )
        .annotate(day=TruncDate("registration_date", tzinfo=INDIA_TZ))
        .values("day")
        .annotate(count=Count("id"))
        .order_by("day")
    )
    counts = {row["day"].isoformat(): row["count"] for row in rows if row["day"]}
    categories = []
    values = []
    cursor = start_date
    while cursor <= end_date:
        key = cursor.isoformat()
        categories.append(cursor.strftime("%d %b"))
        values.append(counts.get(key, 0))
        cursor += timedelta(days=1)
    return {
        "categories": categories,
        "series": [{"name": "Registrations", "data": values}],
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
        "days": requested_days,
    }


def _state_chart(date_filter):
    scoped = CentreUserAccount.objects.all()
    scoped = scoped.filter(
        user__date_joined__gte=_local_date_start(date_filter["start"]),
        user__date_joined__lt=_local_date_end(date_filter["end"]),
    )
    rows = (
        scoped.values("state")
        .annotate(count=Count("id"))
        .order_by("-count", "state")[:8]
    )
    choice_labels = dict(CentreUserAccount._meta.get_field("state").choices)
    return {
        "categories": [choice_labels.get(row["state"], row["state"] or "Unknown") for row in rows],
        "series": [{"name": "Centres", "data": [row["count"] for row in rows]}],
    }


def _centre_status_chart():
    active = CentreUserAccount.objects.filter(
        is_approved=True, is_active=True, user__is_active=True
    ).count()
    pending = CentreUserAccount.objects.filter(is_approved=False).count()
    inactive = CentreUserAccount.objects.filter(is_approved=True).filter(
        Q(is_active=False) | Q(user__is_active=False) | Q(user__isnull=True)
    ).distinct().count()
    return {
        "categories": ["Active", "Pending", "Inactive"],
        "series": [{"name": "Centres", "data": [active, pending, inactive]}],
    }


def _recent_centres(date_filter):
    centres = (
        CentreUserAccount.objects.select_related("user")
        .filter(
            user__date_joined__gte=_local_date_start(date_filter["start"]),
            user__date_joined__lt=_local_date_end(date_filter["end"]),
        )
        .order_by("-user__date_joined", "-id")[:8]
    )
    result = []
    for centre in centres:
        user = centre.user
        is_active = bool(centre.is_active and user and user.is_active)
        if not centre.is_approved:
            status, status_tone = "Pending", "warning"
        elif is_active:
            status, status_tone = "Active", "success"
        else:
            status, status_tone = "Inactive", "danger"
        synced = bool(centre.source_system and centre.source_candidate_id)
        result.append(
            {
                "id": centre.formatted_id,
                "name": centre.owner_centre or centre.name or "Unnamed centre",
                "username": centre.username or (user.username if user else "—"),
                "mobile": centre.mobile or "—",
                "state": dict(CentreUserAccount._meta.get_field("state").choices).get(
                    centre.state, centre.state or "—"
                ),
                "district": centre.district or "—",
                "registered_at": _human_datetime(user.date_joined if user else None),
                "status": status,
                "status_tone": status_tone,
                "sync_status": "Synced" if synced else "Not synced",
                "sync_tone": "success" if synced else "muted",
                "url": reverse("web:super_centre_detail", kwargs={"pk": centre.pk}),
            }
        )
    return result


def _recent_activity(date_filter):
    start = _local_date_start(date_filter["start"])
    end = _local_date_end(date_filter["end"])
    items = []

    centres = (
        CentreUserAccount.objects.select_related("user")
        .filter(user__date_joined__gte=start, user__date_joined__lt=end)
        .order_by("-user__date_joined", "-id")[:4]
    )
    for centre in centres:
        timestamp = centre.user.date_joined if centre.user else None
        items.append(
            {
                "kind": "centre",
                "icon": "building-2",
                "tone": "blue",
                "title": "New centre registered",
                "subject": centre.owner_centre or centre.name or "Unnamed centre",
                "timestamp": timestamp,
                "time_label": _human_datetime(timestamp),
                "url": reverse("web:super_centre_detail", kwargs={"pk": centre.pk}),
            }
        )

    # The production database contains a legacy UserRegistration schema where
    # district is stored as ``district`` rather than the current model's
    # ``district_id`` mapping. Select only the columns this activity feed uses
    # so the dashboard remains compatible without changing the exam schema.
    registrations = (
        UserRegistration.objects.filter(
            registration_date__gte=start, registration_date__lt=end
        )
        .values("id", "name", "registration_date")
        .order_by("-registration_date")[:4]
    )
    for registration in registrations:
        items.append(
            {
                "kind": "registration",
                "icon": "clipboard-pen-line",
                "tone": "purple",
                "title": "Exam registration received",
                "subject": registration["name"] or "Candidate registration",
                "timestamp": registration["registration_date"],
                "time_label": _human_datetime(registration["registration_date"]),
                "url": reverse("web:super_exam_candidates"),
            }
        )

    payments = MainCertificatePayment.objects.select_related("user").filter(
        is_paid=True,
        time__gte=date_filter["start"],
        time__lte=date_filter["end"],
    ).order_by("-time", "-id")[:4]
    for payment in payments:
        items.append(
            {
                "kind": "payment",
                "icon": "credit-card",
                "tone": "green",
                "title": "Certificate payment recorded",
                "subject": payment.user.owner_centre if payment.user else "Centre payment",
                "timestamp": payment.time,
                "time_label": _human_datetime(payment.time),
                "url": reverse("web:super_certificate_payments"),
            }
        )

    certificates = Certificate.objects.select_related("user").filter(
        is_paid=True,
        time__gte=start,
        time__lt=end,
    ).order_by("-time", "-id")[:4]
    for certificate in certificates:
        items.append(
            {
                "kind": "certificate",
                "icon": "badge-check",
                "tone": "amber",
                "title": "Certificate issued",
                "subject": certificate.user.name if certificate.user else "Candidate certificate",
                "timestamp": certificate.time,
                "time_label": _human_datetime(certificate.time),
                "url": reverse("web:super_exam_certificates"),
            }
        )

    synced = CentreUserAccount.objects.select_related("user").filter(
        source_system="sscentrepreneur",
        exam_completed_at__gte=start,
        exam_completed_at__lt=end,
    ).order_by("-exam_completed_at", "-id")[:4]
    for centre in synced:
        items.append(
            {
                "kind": "sync",
                "icon": "refresh-cw",
                "tone": "teal",
                "title": "Centre sync completed",
                "subject": centre.owner_centre or centre.name or "Centre sync",
                "timestamp": centre.exam_completed_at,
                "time_label": _human_datetime(centre.exam_completed_at),
                "url": reverse("web:super_integrations"),
            }
        )

    items.sort(key=lambda item: _sort_datetime(item["timestamp"]), reverse=True)
    return items[:8]


class SuperUserRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Require an authenticated Django superuser at the view boundary."""

    login_url = reverse_lazy("web:login_view")
    raise_exception = False

    def test_func(self):
        return bool(
            self.request.user.is_authenticated
            and self.request.user.is_active
            and self.request.user.is_superuser
        )

    def handle_no_permission(self):
        if not self.request.user.is_authenticated:
            return super().handle_no_permission()
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied


class SuperUserDashboardView(SuperUserRequiredMixin, TemplateView):
    template_name = "web/super_dashboard/overview.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        request = self.request
        now = _local_now()
        today = now.date()
        selected_range = _date_filter(request)
        try:
            trend_days = int(request.GET.get("trend", "30"))
        except (TypeError, ValueError):
            trend_days = 30
        if trend_days not in TREND_OPTIONS:
            trend_days = 30

        total_centres = CentreUserAccount.objects.count()
        active_centres = CentreUserAccount.objects.filter(
            is_approved=True, is_active=True, user__is_active=True
        ).count()
        inactive_centres = CentreUserAccount.objects.filter(
            is_approved=True
        ).filter(
            Q(is_active=False) | Q(user__is_active=False) | Q(user__isnull=True)
        ).distinct().count()
        new_centres_today = CentreUserAccount.objects.filter(
            user__date_joined__gte=_local_date_start(today),
            user__date_joined__lt=_local_date_end(today),
        ).count()

        total_exam_registrations = UserRegistration.objects.count()
        total_temporary_candidates = TemporaryUser.objects.count()
        main_exam_passed = TemporaryUser.objects.filter(main_exam_passed=True).count()
        main_progress_records = MainExamProgress.objects.count()
        tec_progress_records = TecExamProgress.objects.count()
        exam_validation_records = ExamValidation.objects.count()
        question_bank_count = Question.objects.count() + MainExamQuestion.objects.count()
        resource_count = Resources.objects.count()
        category_count = ExamCategory.objects.count()
        validated_candidate_ids = DocumentValidation.objects.filter(
            user_id__isnull=False
        ).values("user_id")
        pending_document_validation = TemporaryUser.objects.filter(
            payment=True
        ).exclude(id__in=validated_candidate_ids).count()
        certificates_issued = Certificate.objects.filter(is_paid=True).count()

        payment_date_note = "No dated amount field is available in the payment schema"
        payment_cards = [
            {
                "title": "Today’s payment collection",
                "value": "—",
                "note": payment_date_note,
                "icon": "wallet-cards",
                "tone": "green",
                "url": reverse("web:super_payment_report"),
            },
            {
                "title": "This month’s payment collection",
                "value": "—",
                "note": payment_date_note,
                "icon": "banknote",
                "tone": "purple",
                "url": reverse("web:super_payment_report"),
            },
        ]

        kpi_cards = [
            {"title": "Total centres", "value": _format_number(total_centres), "note": "All registered centres", "icon": "building-2", "tone": "blue", "url": reverse("web:super_centres")},
            {"title": "Active centres", "value": _format_number(active_centres), "note": "Approved and active", "icon": "circle-check", "tone": "green", "url": reverse("web:super_centres_active")},
            {"title": "Inactive centres", "value": _format_number(inactive_centres), "note": "Needs review", "icon": "circle-x", "tone": "red", "url": reverse("web:super_centres_inactive")},
            {"title": "New centres today", "value": _format_number(new_centres_today), "note": now.strftime("%d %b %Y"), "icon": "sparkles", "tone": "amber", "url": reverse("web:super_centres_pending")},
            {"title": "Registered candidates", "value": _format_number(total_exam_registrations), "note": "UserRegistration records", "icon": "clipboard-list", "tone": "purple", "url": reverse("web:super_exam_candidates")},
            {"title": "Temporary candidates", "value": _format_number(total_temporary_candidates), "note": "TemporaryUser records", "icon": "users", "tone": "blue", "url": reverse("web:super_temporary_candidates")},
            {"title": "Main exam passed", "value": _format_number(main_exam_passed), "note": "Recorded candidate flag", "icon": "graduation-cap", "tone": "teal", "url": reverse("web:super_main_progress")},
            {"title": "Pending document validation", "value": _format_number(pending_document_validation), "note": "Paid candidates without a validation record", "icon": "file-check-2", "tone": "amber", "url": reverse("web:super_document_validations")},
            {"title": "Exam validation records", "value": _format_number(exam_validation_records), "note": "No pending status field exists", "icon": "scan-face", "tone": "blue", "url": reverse("web:super_exam_validations")},
            {"title": "Main exam progress", "value": _format_number(main_progress_records), "note": "Recorded attempts", "icon": "timer", "tone": "purple", "url": reverse("web:super_main_progress")},
            {"title": "TEC exam progress", "value": _format_number(tec_progress_records), "note": "Recorded category attempts", "icon": "activity", "tone": "teal", "url": reverse("web:super_tec_progress")},
            {"title": "Certificates issued", "value": _format_number(certificates_issued), "note": "Paid certificate records", "icon": "badge-check", "tone": "green", "url": reverse("web:super_exam_certificates")},
            {"title": "Question bank", "value": _format_number(question_bank_count), "note": f"{category_count:,} TEC categories", "icon": "help-circle", "tone": "purple", "url": reverse("web:super_questions")},
            {"title": "Learning resources", "value": _format_number(resource_count), "note": "Resources records", "icon": "book-open", "tone": "blue", "url": reverse("web:super_exam_resources")},
        ] + payment_cards

        synced_candidate_ids = CentreUserAccount.objects.filter(
            source_system="sscentrepreneur", source_candidate_id__isnull=False
        ).values("source_candidate_id")
        unsynced_passed = TemporaryUser.objects.filter(
            main_exam_passed=True
        ).exclude(id__in=synced_candidate_ids).count()
        pending_certificate_issuance = TemporaryUser.objects.filter(
            certificate_paid=True, certificate_downloaded=False
        ).count()
        pending_new_centres = CentreUserAccount.objects.filter(is_approved=False).count()
        failed_payments = Payment.objects.filter(status=PaymentStatus.FAILURE).count()

        attention_items = []

        def add_attention(count, tone, title, description, url, icon):
            if count:
                attention_items.append(
                    {
                        "count": _format_number(count),
                        "tone": tone,
                        "title": title,
                        "description": description,
                        "url": url,
                        "icon": icon,
                    }
                )

        add_attention(
            pending_document_validation,
            "urgent",
            "Pending document validations",
            "Paid candidates are waiting for a document review record.",
            reverse("web:super_document_validations"),
            "file-warning",
        )
        add_attention(
            pending_certificate_issuance,
            "action",
            "Certificates awaiting download",
            "Certificate payment is recorded but the certificate is not marked downloaded.",
            reverse("web:super_exam_certificates"),
            "award",
        )
        add_attention(
            unsynced_passed,
            "urgent",
            "Passed candidates not synced",
            "A passed candidate has no linked SSCEGOV sync record.",
            reverse("web:super_main_progress"),
            "refresh-cw",
        )
        add_attention(
            pending_new_centres,
            "action",
            "Centres awaiting approval",
            "New centre records are not yet marked approved.",
            reverse("web:super_centres_pending"),
            "building",
        )
        add_attention(
            inactive_centres,
            "review",
            "Inactive centres",
            "Review centre access and operating status.",
            reverse("web:super_centres_inactive"),
            "pause-circle",
        )
        add_attention(
            failed_payments,
            "review",
            "Failed payment records",
            "Payment records are marked as failed and may need reconciliation.",
            reverse("web:super_exam_payments"),
            "circle-alert",
        )

        context.update(
            {
                "page_title": "Super User Dashboard",
                "page_description": "Daily platform operations across centres, candidates, payments, and content.",
                "page_kicker": "Daily control panel",
                "active_nav": "overview",
                "date_filter": selected_range,
                "trend_days": trend_days,
                "trend_options": TREND_OPTIONS,
                "date_filter_error": selected_range["error"],
                "generated_at": now,
                "kpi_cards": kpi_cards,
                "registration_chart": _registration_chart(selected_range, trend_days),
                "payment_chart": {"categories": [], "series": []},
                "state_chart": _state_chart(selected_range),
                "centre_status_chart": _centre_status_chart(),
                "attention_items": attention_items,
                "attention_count": _format_number(len(attention_items)),
                "recent_activity": _recent_activity(selected_range),
                "recent_centres": _recent_centres(selected_range),
                "exam_operations": {
                    "new_today": _format_number(
                        UserRegistration.objects.filter(
                            registration_date__gte=_local_date_start(today),
                            registration_date__lt=_local_date_end(today),
                        ).count()
                    ),
                    "pending_documents": _format_number(pending_document_validation),
                    "passed": _format_number(main_exam_passed),
                    "certificates": _format_number(certificates_issued),
                    "temporary_candidates": _format_number(total_temporary_candidates),
                    "exam_validations": _format_number(exam_validation_records),
                    "main_progress": _format_number(main_progress_records),
                    "tec_progress": _format_number(tec_progress_records),
                    "question_bank": _format_number(question_bank_count),
                    "resources": _format_number(resource_count),
                },
                "admin_index_url": reverse("admin:index"),
                "profile_url": reverse("web:super_profile"),
                "change_password_url": reverse("web:super_change_password"),
                "payment_data_note": payment_date_note,
            }
        )
        return context


class SuperUserProfileView(SuperUserRequiredMixin, TemplateView):
    template_name = "web/super_dashboard/profile.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "page_title": "My Profile",
                "page_description": "Review the safe account details for the signed-in superuser.",
                "page_kicker": "Account",
                "active_nav": "settings",
                "breadcrumbs": [
                    {"label": "Overview", "url": reverse("web:super_dashboard")},
                    {"label": "My Profile", "url": ""},
                ],
            }
        )
        return context


class SuperUserPasswordChangeView(SuperUserRequiredMixin, PasswordChangeView):
    form_class = CustomPasswordChangeForm
    template_name = "web/super_dashboard/change_password.html"
    success_url = reverse_lazy("web:super_dashboard")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            {
                "page_title": "Change Password",
                "page_description": "Update the signed-in superuser password securely.",
                "page_kicker": "Security",
                "active_nav": "settings",
                "breadcrumbs": [
                    {"label": "Overview", "url": reverse("web:super_dashboard")},
                    {"label": "Change Password", "url": ""},
                ],
            }
        )
        return context
