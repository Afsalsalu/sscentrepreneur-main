"""Read-only Super User command-centre pages.

These views deliberately live outside the existing Head Office and Franchise
views.  They reuse the production models but keep every management screen
inside the protected ``/super-dashboard/`` route family.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.paginator import Paginator
from django.db import connection
from django.db.models import (BooleanField, CharField, Count, F, Q, Sum,
                              Value)
from django.db.models.expressions import RawSQL
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.generic import TemplateView

from exam.constants import PaymentStatus
from exam.models import DocumentValidation, Payment, TemporaryUser, UserRegistration
from exam.models.user_registration import Certificate
from exam.models.exam_progress import MainExamProgress

from .models import (AddState, CentreUserAccount, CertificatePayment,
                     DownloadForm, LatestNewsCentre, MainCertificatePayment,
                     OnlineClass, StateService, Wallet)
from .super_dashboard import (INDIA_TZ, SuperUserRequiredMixin,
                              _admin_object_url, _admin_url, _human_datetime, _local_date_end,
                              _local_date_start, _local_now, _safe_date,
                              _sort_datetime)


PAGE_SIZE = 20


def _format_number(value):
    return f"{int(value or 0):,}"


def _format_inr(value):
    if value is None:
        return "—"
    return f"₹{Decimal(str(value or 0)):,.2f}"


def _choice_label(model, field_name, value):
    try:
        choices = dict(model._meta.get_field(field_name).choices)
    except (AttributeError, TypeError):
        choices = {}
    return choices.get(value, value or "—")


def _page_links(request, page_obj):
    params = request.GET.copy()
    params.pop("page", None)
    links = []
    for number in page_obj.paginator.get_elided_page_range(
        number=page_obj.number, on_each_side=1, on_ends=1
    ):
        if number == page_obj.paginator.ELLIPSIS:
            links.append({"label": number, "url": "", "current": False})
            continue
        page_params = params.copy()
        page_params["page"] = number
        links.append(
            {
                "label": number,
                "url": f"?{page_params.urlencode()}",
                "current": number == page_obj.number,
            }
        )
    previous = None
    next_url = None
    if page_obj.has_previous():
        page_params = params.copy()
        page_params["page"] = page_obj.previous_page_number()
        previous = f"?{page_params.urlencode()}"
    if page_obj.has_next():
        page_params = params.copy()
        page_params["page"] = page_obj.next_page_number()
        next_url = f"?{page_params.urlencode()}"
    return {
        "page_obj": page_obj,
        "links": links,
        "previous_url": previous,
        "next_url": next_url,
        "count": page_obj.paginator.count,
    }


def _paginate(request, queryset, per_page=PAGE_SIZE):
    paginator = Paginator(queryset, per_page)
    page_obj = paginator.get_page(request.GET.get("page", "1"))
    return _page_links(request, page_obj)


def _list_date_filter(request):
    from_value = (request.GET.get("from") or "").strip()
    to_value = (request.GET.get("to") or "").strip()
    start = _safe_date(from_value) if from_value else None
    end = _safe_date(to_value) if to_value else None
    error = ""
    if from_value and not start or to_value and not end:
        error = "Enter valid dates to apply the range."
        start = end = None
    elif start and end and start > end:
        error = "The start date must be before the end date."
        start = end = None
    return {
        "from": start,
        "to": end,
        "from_value": from_value,
        "to_value": to_value,
        "error": error,
    }


def _apply_date_filter(queryset, field_name, date_filter):
    if date_filter["from"]:
        queryset = queryset.filter(
            **{f"{field_name}__gte": _local_date_start(date_filter["from"])}
        )
    if date_filter["to"]:
        queryset = queryset.filter(
            **{f"{field_name}__lt": _local_date_end(date_filter["to"])}
        )
    return queryset


def _table_columns():
    return [
        {"key": "name", "label": "Name"},
        {"key": "identifier", "label": "Identifier"},
        {"key": "mobile", "label": "Mobile"},
        {"key": "state", "label": "State"},
        {"key": "district", "label": "District"},
        {"key": "registered_at", "label": "Registered"},
        {"key": "status", "label": "Status"},
    ]


class SuperDashboardPageMixin(SuperUserRequiredMixin):
    page_title = "Super User Dashboard"
    page_description = "Secure platform management workspace."
    page_kicker = "Command centre"
    active_nav = ""
    breadcrumbs = []
    template_name = "web/super_dashboard/page.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        breadcrumbs = self.breadcrumbs or [
            {"label": "Overview", "url": reverse("web:super_dashboard")},
            {"label": self.page_title, "url": ""},
        ]
        context.update(
            {
                "page_title": self.page_title,
                "page_description": self.page_description,
                "page_kicker": self.page_kicker,
                "active_nav": self.active_nav,
                "breadcrumbs": breadcrumbs,
                "profile_url": reverse("web:super_profile"),
                "change_password_url": reverse("web:super_change_password"),
                "attention_count": context.get("attention_count", "0"),
            }
        )
        return context


def _centre_states():
    return [
        {"value": value, "label": label}
        for value, label in CentreUserAccount._meta.get_field("state").choices
    ]


def _centre_queryset(request, fixed_status=None):
    queryset = CentreUserAccount.objects.select_related("user")
    search = (request.GET.get("q") or "").strip()
    if search:
        search_query = (
            Q(owner_centre__icontains=search)
            | Q(name__icontains=search)
            | Q(username__icontains=search)
            | Q(email__icontains=search)
            | Q(centre_email__icontains=search)
            | Q(district__icontains=search)
            | Q(state__icontains=search)
        )
        if search.isdigit():
            search_query |= Q(mobile=int(search)) | Q(pk=int(search))
        queryset = queryset.filter(search_query)

    state = (request.GET.get("state") or "").strip()
    district = (request.GET.get("district") or "").strip()
    if state:
        queryset = queryset.filter(state=state)
    if district:
        queryset = queryset.filter(district__icontains=district)

    status = fixed_status or (request.GET.get("status") or "").strip()
    if status == "active":
        queryset = queryset.filter(
            is_approved=True, is_active=True, user__is_active=True
        )
    elif status == "inactive":
        queryset = queryset.filter(is_approved=True).filter(
            Q(is_active=False) | Q(user__is_active=False) | Q(user__isnull=True)
        )
    elif status == "pending":
        queryset = queryset.filter(is_approved=False)

    date_filter = _list_date_filter(request)
    if date_filter["from"]:
        queryset = queryset.filter(
            user__date_joined__gte=_local_date_start(date_filter["from"])
        )
    if date_filter["to"]:
        queryset = queryset.filter(
            user__date_joined__lt=_local_date_end(date_filter["to"])
        )
    return queryset.order_by("-user__date_joined", "-id")


def _centre_row(centre):
    user = centre.user
    is_active = bool(centre.is_approved and centre.is_active and user and user.is_active)
    if not centre.is_approved:
        status, tone = "Pending", "warning"
    elif is_active:
        status, tone = "Active", "success"
    else:
        status, tone = "Inactive", "danger"
    if centre.source_system and centre.source_candidate_id:
        sync_status, sync_tone = "Synced", "success"
    elif centre.source_system:
        sync_status, sync_tone = "Pending", "warning"
    else:
        sync_status, sync_tone = "Not configured", "muted"
    return {
        "name": centre.owner_centre or centre.name or "Unnamed centre",
        "identifier": f"{centre.username or (user.username if user else '—')} · {centre.formatted_id}",
        "mobile": centre.mobile or "—",
        "email": centre.email or centre.centre_email or "—",
        "state": _choice_label(CentreUserAccount, "state", centre.state),
        "district": centre.district or "—",
        "registered_at": _human_datetime(user.date_joined if user else None),
        "status": status,
        "status_tone": tone,
        "sync_status": sync_status,
        "sync_tone": sync_tone,
        "url": reverse("web:super_centre_detail", kwargs={"pk": centre.pk}),
        "pk": centre.pk,
    }


class SuperStaffReviewMixin(SuperDashboardPageMixin):
    """Document review pages are open to staff as well as superusers."""

    def test_func(self):
        user = self.request.user
        return bool(
            user.is_authenticated
            and user.is_active
            and (user.is_staff or user.is_superuser)
        )


class SuperCentreListView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/centres/list.html"
    page_title = "All Centres"
    page_description = "Search and review the centre network without leaving the Super User workspace."
    active_nav = "centres"
    fixed_status = None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pagination = _paginate(self.request, _centre_queryset(self.request, self.fixed_status))
        context.update(
            {
                "rows": [_centre_row(item) for item in pagination["page_obj"].object_list],
                "columns": _table_columns(),
                "pagination": pagination,
                "list_count": pagination["count"],
                "search": self.request.GET.get("q", ""),
                "status_filter": self.fixed_status or self.request.GET.get("status", ""),
                "status_options": [
                    {"value": "", "label": "All statuses"},
                    {"value": "active", "label": "Active"},
                    {"value": "inactive", "label": "Inactive"},
                    {"value": "pending", "label": "Pending"},
                ],
                "states": _centre_states(),
                "date_filter": _list_date_filter(self.request),
                "fixed_status": self.fixed_status,
                "table_title": "Centre directory",
                "table_description": "Centre account data is shown without passwords or identity documents.",
            }
        )
        return context


class SuperActiveCentreListView(SuperCentreListView):
    page_title = "Active Centres"
    page_description = "Approved centres with active platform access."
    fixed_status = "active"


class SuperInactiveCentreListView(SuperCentreListView):
    page_title = "Inactive Centres"
    page_description = "Approved centres that currently need an access or operating-status review."
    fixed_status = "inactive"


class SuperPendingCentreListView(SuperCentreListView):
    page_title = "Pending / Newly Registered Centres"
    page_description = "Centre accounts awaiting approval or completion of the onboarding workflow."
    fixed_status = "pending"


class SuperCentreDetailView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/centres/detail.html"
    active_nav = "centres"
    page_title = "Centre profile"
    page_description = "A safe operational view of a centre account and its platform relationships."

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        centre = get_object_or_404(
            CentreUserAccount.objects.select_related("user"), pk=self.kwargs["pk"]
        )
        row = _centre_row(centre)
        centre_user = centre.user
        certificate_payment_count = CertificatePayment.objects.filter(
            user_registration=centre
        ).count()
        certificate_payment_total = CertificatePayment.objects.filter(
            user_registration=centre, status=PaymentStatus.SUCCESS
        ).aggregate(total=Sum("amount"))["total"]
        main_certificate_count = MainCertificatePayment.objects.filter(
            user=centre
        ).count()
        context.update(
            {
                "centre": centre,
                "centre_row": row,
                "centre_user": centre_user,
                "summary_cards": [
                    {"label": "Certificate payments", "value": _format_number(certificate_payment_count), "icon": "credit-card", "tone": "blue"},
                    {"label": "Successful certificate collection", "value": _format_inr(certificate_payment_total), "icon": "badge-indian-rupee", "tone": "green"},
                    {"label": "Certificate records", "value": _format_number(main_certificate_count), "icon": "award", "tone": "purple"},
                ],
                "payment_url": f"{reverse('web:super_certificate_payments')}?centre={centre.pk}",
                "activity_url": reverse("web:super_activity"),
                "admin_url": _admin_object_url("admin:web_centreuseraccount_change", centre.pk),
            }
        )
        return context


def _registration_columns():
    return [
        {"key": "name", "label": "Candidate"},
        {"key": "identifier", "label": "Registration / username"},
        {"key": "mobile", "label": "Mobile"},
        {"key": "email", "label": "Email"},
        {"key": "state", "label": "State"},
        {"key": "district", "label": "District"},
        {"key": "panchayat", "label": "Panchayat"},
        {"key": "registered_at", "label": "Registered"},
        {"key": "status", "label": "Status"},
    ]


def _registration_columns_in_database():
    try:
        with connection.cursor() as cursor:
            return {
                column.name
                for column in connection.introspection.get_table_description(
                    cursor, UserRegistration._meta.db_table
                )
            }
    except Exception:
        return set()


def _registration_queryset(request):
    columns = _registration_columns_in_database()
    district_column = "district_id" if "district_id" in columns else "district" if "district" in columns else None
    if district_column:
        district_expression = RawSQL(
            connection.ops.quote_name(district_column), [], output_field=CharField()
        )
    else:
        district_expression = Value("", output_field=CharField())
    panchayat_expression = (
        F("panchayat") if "panchayat" in columns else Value("", output_field=CharField())
    )
    username_expression = (
        F("user__username") if "user_id" in columns else Value("", output_field=CharField())
    )

    queryset = UserRegistration.objects.annotate(
        registration_district=district_expression,
        registration_panchayat=panchayat_expression,
        registration_username=username_expression,
        registration_paid=(
            F("is_paid") if "is_paid" in columns else Value(None, output_field=BooleanField())
        ),
        registration_certificate_paid=(
            F("certificate_paid")
            if "certificate_paid" in columns
            else Value(None, output_field=BooleanField())
        ),
    )
    search = (request.GET.get("q") or "").strip()
    if search:
        search_query = (
            Q(name__icontains=search)
            | Q(mobile__icontains=search)
            | Q(email__icontains=search)
            | Q(state__icontains=search)
            | Q(registration_district__icontains=search)
            | Q(registration_panchayat__icontains=search)
            | Q(registration_username__icontains=search)
        )
        if search.isdigit():
            search_query |= Q(pk=int(search))
        queryset = queryset.filter(search_query)

    status = (request.GET.get("status") or "").strip()
    if "is_paid" in columns:
        if status == "paid":
            queryset = queryset.filter(is_paid=True)
        elif status == "pending":
            queryset = queryset.filter(is_paid=False)
    date_filter = _list_date_filter(request)
    queryset = _apply_date_filter(queryset, "registration_date", date_filter)
    return queryset.values(
        "id",
        "name",
        "mobile",
        "email",
        "state",
        "registration_date",
        "registration_district",
        "registration_panchayat",
        "registration_username",
        "registration_paid",
        "registration_certificate_paid",
    ).order_by("-registration_date", "-id"), columns, date_filter


def _registration_row(row):
    paid = row.get("registration_paid")
    if paid is True:
        status, tone = "Paid", "success"
    elif paid is False:
        status, tone = "Pending", "warning"
    else:
        status, tone = "Recorded", "muted"
    return {
        "name": row.get("name") or "Unnamed candidate",
        "identifier": row.get("registration_username") or f"Registration #{row['id']}",
        "mobile": row.get("mobile") or "—",
        "email": row.get("email") or "—",
        "state": row.get("state") or "—",
        "district": row.get("registration_district") or "—",
        "panchayat": row.get("registration_panchayat") or "—",
        "registered_at": _human_datetime(row.get("registration_date")),
        "status": status,
        "status_tone": tone,
        "url": reverse("web:super_candidate_detail", kwargs={"pk": row["id"]}),
        "pk": row["id"],
    }


class SuperExamRegistrationsView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/exams/registrations.html"
    page_title = "Exam Registrations"
    page_description = "Review real candidate registration records and their available payment state."
    active_nav = "exams"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset, columns, date_filter = _registration_queryset(self.request)
        pagination = _paginate(self.request, queryset)
        context.update(
            {
                "rows": [_registration_row(row) for row in pagination["page_obj"].object_list],
                "columns": _registration_columns(),
                "pagination": pagination,
                "list_count": pagination["count"],
                "search": self.request.GET.get("q", ""),
                "status_filter": self.request.GET.get("status", ""),
                "status_available": "is_paid" in columns,
                "date_filter": date_filter,
                "table_title": "Candidate registration directory",
                "table_description": "Sensitive identity documents and passwords are intentionally excluded.",
                "summary_cards": [
                    {"label": "Registrations in result", "value": _format_number(pagination["count"]), "icon": "clipboard-list", "tone": "blue"},
                    {"label": "Payment status field", "value": "Available" if "is_paid" in columns else "Unavailable", "icon": "badge-check", "tone": "green" if "is_paid" in columns else "muted"},
                ],
            }
        )
        return context


class SuperMainExamView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/exams/main_exam.html"
    page_title = "Main Exam Status"
    page_description = "Track main-exam progress using the recorded attempt and result fields."
    active_nav = "exams"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = MainExamProgress.objects.select_related("user")
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(user__username__icontains=search)
                | Q(user__email__icontains=search)
                | Q(status__icontains=search)
            )
        status = (self.request.GET.get("status") or "").strip()
        if status:
            queryset = queryset.filter(status=status)
        date_filter = _list_date_filter(self.request)
        queryset = _apply_date_filter(queryset, "started_at", date_filter)
        queryset = queryset.order_by("-started_at", "-id")
        pagination = _paginate(self.request, queryset)
        rows = []
        for progress in pagination["page_obj"].object_list:
            score = f"{progress.correct_answers}/{progress.total_questions}" if progress.total_questions else "—"
            rows.append(
                {
                    "name": progress.user.get_username() if progress.user else "Unknown user",
                    "identifier": f"Attempt {progress.attempt_number}",
                    "score": score,
                    "status": progress.status or "Not Attempted",
                    "status_tone": "success" if progress.status == "Passed" else "danger" if progress.status and progress.status.startswith("Failed") else "muted",
                    "started_at": _human_datetime(progress.started_at),
                    "completed_at": _human_datetime(progress.completed_at),
                    "url": reverse("web:super_candidate_detail", kwargs={"pk": progress.user_id}) + "?source=user",
                }
            )
        context.update(
            {
                "rows": rows,
                "pagination": pagination,
                "list_count": pagination["count"],
                "search": search,
                "status_filter": status,
                "status_options": ["Not Attempted", "Passed", "Failed Attempt 1", "Failed Attempt 2"],
                "date_filter": date_filter,
                "summary_cards": [
                    {"label": "Attempts in result", "value": _format_number(pagination["count"]), "icon": "graduation-cap", "tone": "purple"},
                    {"label": "Passed attempts", "value": _format_number(MainExamProgress.objects.filter(status="Passed").count()), "icon": "circle-check", "tone": "green"},
                    {"label": "Failed attempts", "value": _format_number(MainExamProgress.objects.filter(status__startswith="Failed").count()), "icon": "circle-x", "tone": "red"},
                ],
            }
        )
        return context


class SuperDocumentQueueView(SuperStaffReviewMixin, TemplateView):
    template_name = "web/super_dashboard/exams/documents.html"
    page_title = "Document Validation"
    page_description = "Review document-validation status and audited staff decisions without exposing identity documents."
    active_nav = "exams"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        validated_ids = DocumentValidation.objects.filter(
            status__in=DocumentValidation.VERIFIED_STATUSES
        ).values("user_id")
        view = (self.request.GET.get("view") or "pending").strip()
        if view == "validated":
            queryset = TemporaryUser.objects.filter(
                id__in=validated_ids
            ).select_related("documentvalidation")
        else:
            view = "pending"
            queryset = (
                TemporaryUser.objects.filter(payment=True)
                .exclude(id__in=validated_ids)
                .select_related("documentvalidation")
            )
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(Q(name__icontains=search) | Q(mobile__icontains=search))
        queryset = queryset.order_by("-registration_date", "-id")
        pagination = _paginate(self.request, queryset)
        rows = []
        for candidate in pagination["page_obj"].object_list:
            validation = getattr(candidate, "documentvalidation", None)
            status = validation.get_status_display() if validation else "Pending"
            status_tone = (
                "success"
                if validation and validation.status in DocumentValidation.VERIFIED_STATUSES
                else "warning"
                if validation and validation.status == DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED
                else "danger"
                if validation and validation.status == DocumentValidation.STATUS_RESCAN_REQUIRED
                else "muted"
            )
            rows.append(
                {
                    "name": candidate.name or "Unnamed candidate",
                    "mobile": candidate.mobile or "—",
                    "registered_at": _human_datetime(candidate.registration_date),
                    "exam_status": "Passed" if candidate.main_exam_passed else "Not passed",
                    "status": status,
                    "status_tone": status_tone,
                    "validation": validation,
                    "url": reverse("web:super_candidate_detail", kwargs={"pk": candidate.pk}) + "?source=temporary",
                }
            )
        context.update(
            {
                "rows": rows,
                "pagination": pagination,
                "list_count": pagination["count"],
                "search": search,
                "view_filter": view,
                "validated_count": DocumentValidation.objects.filter(
                    status__in=DocumentValidation.VERIFIED_STATUSES
                ).count(),
                "pending_count": TemporaryUser.objects.filter(payment=True).exclude(id__in=validated_ids).count(),
            }
        )
        return context


class SuperCertificateView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/exams/certificates.html"
    page_title = "Certificates"
    page_description = "Review certificate records and their recorded payment status."
    active_nav = "exams"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = Certificate.objects.select_related("user").only(
            "id", "time", "is_paid", "user__name", "user__mobile"
        )
        search = (self.request.GET.get("q") or "").strip()
        if search:
            query = Q(user__name__icontains=search) | Q(user__mobile__icontains=search)
            queryset = queryset.filter(query)
        status = (self.request.GET.get("status") or "").strip()
        if status == "paid":
            queryset = queryset.filter(is_paid=True)
        elif status == "pending":
            queryset = queryset.filter(is_paid=False)
        date_filter = _list_date_filter(self.request)
        queryset = _apply_date_filter(queryset, "time", date_filter)
        queryset = queryset.order_by("-time", "-id")
        pagination = _paginate(self.request, queryset)
        rows = []
        for certificate in pagination["page_obj"].object_list:
            rows.append(
                {
                    "name": certificate.user.name if certificate.user else "Unknown candidate",
                    "mobile": certificate.user.mobile if certificate.user else "—",
                    "issued_at": _human_datetime(certificate.time),
                    "status": "Paid / issued" if certificate.is_paid else "Payment pending",
                    "status_tone": "success" if certificate.is_paid else "warning",
                    "url": reverse("web:super_candidate_detail", kwargs={"pk": certificate.user_id}) + "?source=temporary",
                }
            )
        context.update(
            {
                "rows": rows,
                "pagination": pagination,
                "list_count": pagination["count"],
                "search": search,
                "status_filter": status,
                "date_filter": date_filter,
                "issued_count": Certificate.objects.filter(is_paid=True).count(),
            }
        )
        return context


def _candidate_registration(pk):
    columns = _registration_columns_in_database()
    district_column = "district_id" if "district_id" in columns else "district" if "district" in columns else None
    district_expression = (
        RawSQL(connection.ops.quote_name(district_column), [], output_field=CharField())
        if district_column
        else Value("", output_field=CharField())
    )
    return (
        UserRegistration.objects.filter(pk=pk)
        .annotate(registration_district=district_expression)
        .values(
            "id", "name", "mobile", "email", "state", "registration_date",
            "registration_district"
        )
        .first()
    )


class SuperCandidateDetailView(SuperStaffReviewMixin, TemplateView):
    template_name = "web/super_dashboard/exams/candidate_detail.html"
    page_title = "Candidate detail"
    page_description = "A safe candidate record view using only fields present in the selected source model."
    active_nav = "exams"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        source = (self.request.GET.get("source") or "registration").strip()
        pk = self.kwargs["pk"]
        candidate = None
        source_label = "Exam registration"
        if source == "temporary":
            candidate = TemporaryUser.objects.filter(pk=pk).values(
                "id", "name", "mobile", "email", "state", "district", "panchayat",
                "registration_date", "payment", "main_exam_passed", "certificate_paid",
                "certificate_downloaded"
            ).first()
            source_label = "Candidate exam record"
        elif source == "user":
            candidate = TemporaryUser.objects.filter(user_id=pk).values(
                "id", "name", "mobile", "email", "state", "district", "panchayat",
                "registration_date", "payment", "main_exam_passed", "certificate_paid",
                "certificate_downloaded"
            ).first()
            source_label = "Candidate exam record"
            if not candidate:
                candidate = _candidate_registration(UserRegistration.objects.filter(user_id=pk).values_list("id", flat=True).first())
                source_label = "Exam registration"
        else:
            candidate = _candidate_registration(pk)
        if not candidate:
            raise Http404("Candidate record not found")
        # Only candidate exam records have a document validation; a registration
        # id must never be looked up as a TemporaryUser id.
        validation = None
        if source_label == "Candidate exam record":
            validation = DocumentValidation.objects.filter(user_id=candidate["id"]).first()
        context.update(
            {
                "validation": validation,
                "candidate": candidate,
                "candidate_source": source_label,
                "source": source,
                "documents_url": reverse("web:super_document_validations"),
                "exam_url": reverse("web:super_main_progress"),
                "certificate_url": reverse("web:super_exam_certificates"),
            }
        )
        return context


def _payment_status_options():
    return [
        {"value": "", "label": "All statuses"},
        {"value": PaymentStatus.SUCCESS, "label": "Success"},
        {"value": PaymentStatus.PENDING, "label": "Pending"},
        {"value": PaymentStatus.FAILURE, "label": "Failed"},
    ]


def _payment_summary(model):
    result = {}
    for status in (PaymentStatus.SUCCESS, PaymentStatus.PENDING, PaymentStatus.FAILURE):
        aggregate = model.objects.filter(status=status).aggregate(
            count=Count("id"), amount=Sum("amount")
        )
        result[status] = {
            "count": aggregate["count"] or 0,
            "amount": aggregate["amount"] or 0,
            "display_amount": _format_inr(aggregate["amount"]),
        }
    return result


class SuperPaymentOverviewView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/payments/overview.html"
    page_title = "Payment Overview"
    page_description = "A combined read-only view of the payment records that expose amount and status."
    active_nav = "payments"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        registration = _payment_summary(Payment)
        certificate = _payment_summary(CertificatePayment)
        total_success = registration[PaymentStatus.SUCCESS]["amount"] + certificate[PaymentStatus.SUCCESS]["amount"]
        total_pending = registration[PaymentStatus.PENDING]["amount"] + certificate[PaymentStatus.PENDING]["amount"]
        total_failed = registration[PaymentStatus.FAILURE]["amount"] + certificate[PaymentStatus.FAILURE]["amount"]
        context.update(
            {
                "summary_cards": [
                    {"label": "Successful collection", "value": _format_inr(total_success), "note": "All available payment records", "icon": "badge-indian-rupee", "tone": "green"},
                    {"label": "Pending amount", "value": _format_inr(total_pending), "note": "Status is Pending", "icon": "clock-3", "tone": "amber"},
                    {"label": "Failed amount", "value": _format_inr(total_failed), "note": "Status is Failed", "icon": "circle-alert", "tone": "red"},
                    {"label": "Transaction records", "value": _format_number(sum(item["count"] for item in registration.values()) + sum(item["count"] for item in certificate.values())), "note": "Registration + certificate payments", "icon": "receipt-text", "tone": "blue"},
                ],
                "registration_summary": registration,
                "certificate_summary": certificate,
                "payment_data_note": "The existing payment models provide amount and status but no transaction date or payment-method field.",
                "admin_url": reverse("web:super_payment_report"),
            }
        )
        return context


class SuperRegistrationPaymentsView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/payments/registration.html"
    page_title = "Registration Payments"
    page_description = "Registration payment transactions with safe gateway identifiers only."
    active_nav = "payments"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = Payment.objects.annotate(
            candidate_name=F("user_registration__name"),
            candidate_mobile=F("user_registration__mobile"),
        )
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(provider_order_id__icontains=search)
                | Q(payment_id__icontains=search)
                | Q(candidate_name__icontains=search)
                | Q(candidate_mobile__icontains=search)
            )
        status = (self.request.GET.get("status") or "").strip()
        if status:
            queryset = queryset.filter(status=status)
        queryset = queryset.values(
            "id", "amount", "status", "provider_order_id", "payment_id",
            "is_certificate_payment", "candidate_name", "candidate_mobile"
        ).order_by("-id")
        pagination = _paginate(self.request, queryset)
        rows = [
            {
                "name": row.get("candidate_name") or "Candidate record",
                "identifier": row.get("provider_order_id") or "Order unavailable",
                "mobile": row.get("candidate_mobile") or "—",
                "amount": _format_inr(row.get("amount")),
                "status": row.get("status") or "Unknown",
                "status_tone": "success" if row.get("status") == PaymentStatus.SUCCESS else "warning" if row.get("status") == PaymentStatus.PENDING else "danger" if row.get("status") == PaymentStatus.FAILURE else "muted",
                "payment_id": row.get("payment_id") or "—",
            }
            for row in pagination["page_obj"].object_list
        ]
        context.update(
            {
                "rows": rows,
                "pagination": pagination,
                "list_count": pagination["count"],
                "search": search,
                "status_filter": status,
                "status_options": _payment_status_options(),
                "payment_data_note": "Payment records have no transaction date, centre relation, or payment-method field in the current schema.",
            }
        )
        return context


class SuperCertificatePaymentsView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/payments/certificates.html"
    page_title = "Certificate Payments"
    page_description = "Certificate payment records linked to centre accounts."
    active_nav = "payments"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = CertificatePayment.objects.select_related("user_registration")
        search = (self.request.GET.get("q") or "").strip()
        if search:
            query = (
                Q(user_registration__owner_centre__icontains=search)
                | Q(user_registration__username__icontains=search)
                | Q(user_registration__mobile__icontains=search)
                | Q(provider_order_id__icontains=search)
                | Q(payment_id__icontains=search)
            )
            queryset = queryset.filter(query)
        status = (self.request.GET.get("status") or "").strip()
        centre = (self.request.GET.get("centre") or "").strip()
        if status:
            queryset = queryset.filter(status=status)
        if centre.isdigit():
            queryset = queryset.filter(user_registration_id=int(centre))
        queryset = queryset.values(
            "id", "amount", "status", "provider_order_id", "payment_id",
            "user_registration__owner_centre", "user_registration__username",
            "user_registration__mobile"
        ).order_by("-id")
        pagination = _paginate(self.request, queryset)
        rows = [
            {
                "name": row.get("user_registration__owner_centre") or "Centre record",
                "identifier": row.get("user_registration__username") or "—",
                "mobile": row.get("user_registration__mobile") or "—",
                "amount": _format_inr(row.get("amount")),
                "status": row.get("status") or "Unknown",
                "status_tone": "success" if row.get("status") == PaymentStatus.SUCCESS else "warning" if row.get("status") == PaymentStatus.PENDING else "danger" if row.get("status") == PaymentStatus.FAILURE else "muted",
                "payment_id": row.get("payment_id") or "—",
            }
            for row in pagination["page_obj"].object_list
        ]
        context.update(
            {
                "rows": rows,
                "pagination": pagination,
                "list_count": pagination["count"],
                "search": search,
                "status_filter": status,
                "status_options": _payment_status_options(),
                "centre_filter": centre,
                "payment_data_note": "Certificate payments do not include a transaction date in the existing model.",
            }
        )
        return context


class SuperWalletView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/payments/wallet.html"
    page_title = "Wallet / Centre Transactions"
    page_description = "Available wallet balances from the existing wallet model."
    active_nav = "payments"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        wallets = Wallet.objects.values("id", "amount").order_by("-id")
        pagination = _paginate(self.request, wallets)
        context.update(
            {
                "rows": [
                    {"identifier": f"Wallet #{row['id']}", "amount": _format_inr(row["amount"])}
                    for row in pagination["page_obj"].object_list
                ],
                "pagination": pagination,
                "list_count": pagination["count"],
                "wallet_note": "The existing Wallet model stores only an amount and has no centre, date, or transaction-status relation.",
            }
        )
        return context


def _state_counts():
    counts = {}
    for row in CentreUserAccount.objects.values("state").annotate(count=Count("id")):
        counts[(row["state"] or "").strip().lower()] = row["count"]
    active = {}
    for row in CentreUserAccount.objects.filter(
        is_approved=True, is_active=True, user__is_active=True
    ).values("state").annotate(count=Count("id")):
        active[(row["state"] or "").strip().lower()] = row["count"]
    return counts, active


class SuperStatesView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/states/list.html"
    page_title = "States & Districts"
    page_description = "Platform geography based on configured states and centre records."
    active_nav = "states"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        search = (self.request.GET.get("q") or "").strip()
        state_options = _centre_states()
        states = AddState.objects.all().order_by("state_name")
        if search:
            states = states.filter(state_name__icontains=search)
        total_counts, active_counts = _state_counts()
        rows = []
        for state in states:
            key = state.state_name.strip().lower()
            rows.append(
                {
                    "name": state.state_name,
                    "identifier": state.slug,
                    "total": total_counts.get(key, 0),
                    "active": active_counts.get(key, 0),
                    "status": "Configured",
                    "status_tone": "success",
                }
            )
        district_queryset = CentreUserAccount.objects.values("state", "district").annotate(count=Count("id")).order_by("state", "-count", "district")
        selected_state = (self.request.GET.get("state") or "").strip()
        if selected_state:
            district_queryset = district_queryset.filter(state=selected_state)
        district_rows = [
            {
                "state": row["state"] or "—",
                "district": row["district"] or "Unknown district",
                "count": row["count"],
            }
            for row in district_queryset[:100]
        ]
        context.update(
            {
                "rows": rows,
                "search": search,
                "selected_state": selected_state,
                "states": state_options,
                "district_rows": district_rows,
                "state_count": len(rows),
            }
        )
        return context


class SuperActivityView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/activity.html"
    page_title = "Platform Activity"
    page_description = "Recent operational events assembled from existing platform timestamps and records."
    active_nav = "activity"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        date_filter = _list_date_filter(self.request)
        start = _local_date_start(date_filter["from"]) if date_filter["from"] else _local_date_start(_local_now().date() - timedelta(days=29))
        end = _local_date_end(date_filter["to"]) if date_filter["to"] else _local_date_end(_local_now().date())
        items = []
        for centre in CentreUserAccount.objects.select_related("user").filter(user__date_joined__gte=start, user__date_joined__lt=end).order_by("-user__date_joined")[:8]:
            timestamp = centre.user.date_joined if centre.user else None
            items.append({"icon": "building-2", "tone": "blue", "title": "Centre registration", "subject": centre.owner_centre or centre.name or "Unnamed centre", "time": _human_datetime(timestamp), "sort": timestamp, "url": reverse("web:super_centre_detail", kwargs={"pk": centre.pk})})
        registrations = UserRegistration.objects.filter(registration_date__gte=start, registration_date__lt=end).values("id", "name", "registration_date").order_by("-registration_date")[:8]
        for row in registrations:
            items.append({"icon": "clipboard-pen-line", "tone": "purple", "title": "Candidate registration", "subject": row["name"] or "Candidate registration", "time": _human_datetime(row["registration_date"]), "sort": row["registration_date"], "url": reverse("web:super_exam_registrations")})
        for payment in MainCertificatePayment.objects.select_related("user").filter(time__gte=start.date(), time__lt=end.date(), is_paid=True).order_by("-time")[:8]:
            items.append({"icon": "credit-card", "tone": "green", "title": "Certificate payment", "subject": payment.user.owner_centre if payment.user else "Centre payment", "time": _human_datetime(payment.time), "sort": payment.time, "url": reverse("web:super_certificate_payments")})
        for certificate in Certificate.objects.select_related("user").filter(time__gte=start, time__lt=end, is_paid=True).order_by("-time")[:8]:
            items.append({"icon": "badge-check", "tone": "amber", "title": "Certificate issued", "subject": certificate.user.name if certificate.user else "Candidate certificate", "time": _human_datetime(certificate.time), "sort": certificate.time, "url": reverse("web:super_exam_certificates")})
        items.sort(key=lambda item: _sort_datetime(item["sort"]), reverse=True)
        context.update({"items": items[:30], "date_filter": date_filter})
        return context


class SuperServicesView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/content/services.html"
    page_title = "Services"
    page_description = "Configured state services and their public availability."
    active_nav = "content"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = StateService.objects.select_related("state").all()
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(Q(service_name__icontains=search) | Q(state__state_name__icontains=search))
        status = (self.request.GET.get("status") or "").strip()
        if status == "active": queryset = queryset.filter(is_active=True)
        if status == "inactive": queryset = queryset.filter(is_active=False)
        pagination = _paginate(self.request, queryset.order_by("-updated_at", "-id"))
        context.update({"rows": [{"name": obj.service_name, "state": obj.state.state_name if obj.state else "—", "link": obj.service_link or "—", "status": "Active" if obj.is_active else "Inactive", "status_tone": "success" if obj.is_active else "muted", "updated": _human_datetime(obj.updated_at)} for obj in pagination["page_obj"].object_list], "pagination": pagination, "list_count": pagination["count"], "search": search, "status_filter": status, "admin_url": _admin_url("admin:web_stateservice_changelist")})
        return context


class SuperDownloadsView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/content/downloads.html"
    page_title = "Downloads / Forms"
    page_description = "Published download forms from the existing content model."
    active_nav = "content"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = DownloadForm.objects.all()
        search = (self.request.GET.get("q") or "").strip()
        if search: queryset = queryset.filter(title__icontains=search)
        status = (self.request.GET.get("status") or "").strip()
        if status == "active": queryset = queryset.filter(is_active=True)
        if status == "inactive": queryset = queryset.filter(is_active=False)
        pagination = _paginate(self.request, queryset.order_by("-updated_at", "-id"))
        context.update({"rows": [{"name": obj.title, "file": obj.pdf.name if obj.pdf else "No file", "status": "Active" if obj.is_active else "Inactive", "status_tone": "success" if obj.is_active else "muted", "updated": _human_datetime(obj.updated_at), "url": obj.pdf.url if obj.pdf else ""} for obj in pagination["page_obj"].object_list], "pagination": pagination, "list_count": pagination["count"], "search": search, "status_filter": status, "admin_url": _admin_url("admin:web_downloadform_changelist")})
        return context


class SuperOnlineClassesView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/content/online_classes.html"
    page_title = "Online Classes"
    page_description = "Online class records and public availability from the existing model."
    active_nav = "content"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = OnlineClass.objects.all()
        search = (self.request.GET.get("q") or "").strip()
        if search: queryset = queryset.filter(Q(title__icontains=search) | Q(description__icontains=search))
        status = (self.request.GET.get("status") or "").strip()
        if status == "active": queryset = queryset.filter(is_active=True)
        if status == "inactive": queryset = queryset.filter(is_active=False)
        pagination = _paginate(self.request, queryset.order_by("-updated_at", "-id"))
        context.update({"rows": [{"name": obj.title, "description": obj.description or "—", "status": "Active" if obj.is_active else "Inactive", "status_tone": "success" if obj.is_active else "muted", "updated": _human_datetime(obj.updated_at), "url": obj.class_video_link or ""} for obj in pagination["page_obj"].object_list], "pagination": pagination, "list_count": pagination["count"], "search": search, "status_filter": status, "admin_url": _admin_url("admin:web_onlineclass_changelist")})
        return context


class SuperAnnouncementsView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/content/announcements.html"
    page_title = "Announcements"
    page_description = "Latest news records available to the public centre experience."
    active_nav = "content"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = LatestNewsCentre.objects.all()
        search = (self.request.GET.get("q") or "").strip()
        if search: queryset = queryset.filter(Q(title__icontains=search) | Q(content__icontains=search))
        pagination = _paginate(self.request, queryset.order_by("-created_at", "-id"))
        context.update({"rows": [{"name": obj.title, "content": obj.content, "created": _human_datetime(obj.created_at), "has_image": bool(obj.image)} for obj in pagination["page_obj"].object_list], "pagination": pagination, "list_count": pagination["count"], "search": search, "admin_url": _admin_url("admin:web_latestnewscentre_changelist")})
        return context


class SuperReportsView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/reports/index.html"
    page_title = "Reports"
    page_description = "Focused operational reports using the same records shown across the command centre."
    active_nav = "reports"


class SuperCentreReportView(SuperCentreListView):
    template_name = "web/super_dashboard/reports/centres.html"
    page_title = "Centre Report"
    page_description = "Filterable centre report based on CentreUserAccount and linked user dates."
    active_nav = "reports"


class SuperExamReportView(SuperExamRegistrationsView):
    template_name = "web/super_dashboard/reports/exams.html"
    page_title = "Exam Report"
    page_description = "Filterable registration report based on the existing candidate registration model."
    active_nav = "reports"


class SuperPaymentReportView(SuperPaymentOverviewView):
    template_name = "web/super_dashboard/reports/payments.html"
    page_title = "Payment Report"
    page_description = "Payment totals grouped by the real registration and certificate payment models."
    active_nav = "reports"


class SuperIntegrationStatusView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/integrations/status.html"
    page_title = "Integration & Sync Status"
    page_description = "SSCEGOV sync metadata recorded on centre accounts."
    active_nav = "integrations"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = CentreUserAccount.objects.select_related("user")
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(Q(owner_centre__icontains=search) | Q(username__icontains=search) | Q(source_system__icontains=search))
        status = (self.request.GET.get("status") or "").strip()
        if status == "synced": queryset = queryset.filter(source_system="sscentrepreneur", source_candidate_id__isnull=False)
        if status == "partial": queryset = queryset.filter(source_system__gt="").filter(source_candidate_id__isnull=True)
        if status == "not_configured": queryset = queryset.filter(Q(source_system="") | Q(source_system__isnull=True))
        pagination = _paginate(self.request, queryset.order_by("-exam_completed_at", "-id"))
        rows = []
        for centre in pagination["page_obj"].object_list:
            row = _centre_row(centre)
            rows.append({"name": row["name"], "identifier": row["identifier"], "source": centre.source_system or "—", "candidate": centre.source_candidate_id or "—", "status": row["sync_status"], "status_tone": row["sync_tone"], "last_sync": _human_datetime(centre.exam_completed_at), "url": row["url"]})
        synced = CentreUserAccount.objects.filter(source_system="sscentrepreneur", source_candidate_id__isnull=False).count()
        partial = CentreUserAccount.objects.filter(source_system__gt="", source_candidate_id__isnull=True).count()
        not_configured = CentreUserAccount.objects.filter(Q(source_system="") | Q(source_system__isnull=True)).count()
        context.update({"rows": rows, "pagination": pagination, "list_count": pagination["count"], "search": search, "status_filter": status, "summary_cards": [{"label": "Synced", "value": _format_number(synced), "icon": "refresh-cw", "tone": "green"}, {"label": "Partial metadata", "value": _format_number(partial), "icon": "clock-3", "tone": "amber"}, {"label": "Not configured", "value": _format_number(not_configured), "icon": "circle-help", "tone": "muted"}], "sync_note": "The model exposes source system, source candidate, exam status, and completion time, but no safe error-message or resync-service field.", "admin_url": _admin_url("admin:web_centreuseraccount_changelist")})
        return context


class SuperSettingsView(SuperDashboardPageMixin, TemplateView):
    template_name = "web/super_dashboard/settings.html"
    page_title = "System Settings"
    page_description = "Safe shortcuts for platform administration. Secrets and environment values are never displayed."
    active_nav = "settings"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({"safe_settings": [{"label": "Timezone", "value": "Asia/Kolkata", "icon": "clock-3", "tone": "blue"}, {"label": "Authentication", "value": "Django superuser", "icon": "shield-check", "tone": "green"}, {"label": "Workspace", "value": "SS Centrepreneur production", "icon": "layout-dashboard", "tone": "purple"}], "admin_url": reverse("admin:index")})
        return context
