"""Protected Super User pages for the production exam workspace.

This module deliberately uses the existing ``exam`` models and their current
business semantics.  It does not duplicate exam data or expose the document
and payment secrets that are needed by the public exam flows.
"""

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import CharField, Count, F, Q, Sum
from django.db.models.expressions import RawSQL
from django.forms import BaseInlineFormSet, inlineformset_factory
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views import View
from django.views.generic import TemplateView

from exam.constants import PaymentStatus
from exam.models import (
    DocumentValidation,
    ExamCategory,
    MainExamExemption,
    MainExamOption,
    MainExamProgress,
    MainExamQuestion,
    Option,
    Payment,
    Question,
    RegistrationDistrict,
    RegistrationPanchayat,
    RegistrationState,
    TecExamProgress,
    TemporaryUser,
    UserRegistration,
)
from exam.models.user_registration import ExamValidation, MainExamRegistration, Resources
from exam.exemptions import (
    ExemptionApprovalError,
    approve_main_exam_exemption,
    can_approve_exemptions,
    exemption_ineligibility_reasons,
    retry_exemption_stage,
    tec_registration_for,
)

from .super_dashboard import _human_datetime, _local_date_end, _local_date_start
from .models import CentreUserAccount
from .super_dashboard_pages import (
    SuperDashboardPageMixin,
    SuperDocumentQueueView,
    SuperExamRegistrationsView,
    SuperMainExamView,
    SuperStaffReviewMixin,
    _apply_date_filter,
    _format_inr,
    _format_number,
    _list_date_filter,
    _paginate,
    _registration_columns_in_database,
)


def _tone(value):
    value = (value or "").lower()
    if value in {"success", "passed", "paid", "approved", "active", "validated"}:
        return "success"
    if value in {"pending", "open", "locked", "warning", "recorded"}:
        return "warning"
    if value in {"failed", "failure", "rejected", "inactive", "unpaid"}:
        return "danger"
    return "muted"


def _filter_fields(request, *, search_label="Search", search_placeholder="Search records", extra=None):
    fields = [
        {
            "kind": "search",
            "name": "q",
            "label": search_label,
            "placeholder": search_placeholder,
            "value": request.GET.get("q", ""),
        }
    ]
    fields.extend(extra or [])
    return fields


def _date_fields(request, *, label_from="From date", label_to="To date"):
    date_filter = _list_date_filter(request)
    return date_filter, [
        {"kind": "date", "name": "from", "label": label_from, "value": date_filter["from_value"]},
        {"kind": "date", "name": "to", "label": label_to, "value": date_filter["to_value"]},
    ]


def _select(name, label, value, options):
    return {"kind": "select", "name": name, "label": label, "value": value, "options": options}


def _options(values, *, include_all=True):
    result = [{"value": "", "label": "All"}] if include_all else []
    result.extend({"value": value, "label": label} for value, label in values)
    return result


def _registration_has_value(field_name, value):
    """Check legacy UserRegistration text columns without assuming district_id."""
    columns = _registration_columns_in_database()
    if field_name == "district":
        column = "district_id" if "district_id" in columns else "district" if "district" in columns else None
        if not column:
            return False
        expression = RawSQL(connection.ops.quote_name(column), [], output_field=CharField())
        return UserRegistration.objects.annotate(_legacy_value=expression).filter(_legacy_value__iexact=value).exists()
    return UserRegistration.objects.filter(**{f"{field_name}__iexact": value}).exists()


def _list_context(request, pagination, rows, columns, reset_url, filters, *, empty_title="No records are available yet", empty_description="Try adjusting the filters or check back when new records are created.", page_actions=None, summary_cards=None, table_title="Records", table_description="Values come directly from the production data model."):
    return {
        "rows": rows,
        "columns": columns,
        "pagination": pagination,
        "list_count": pagination["count"],
        "filters": filters,
        "reset_url": reset_url,
        "empty_title": empty_title,
        "empty_description": empty_description,
        "page_actions": page_actions or [],
        "summary_cards": summary_cards or [],
        "table_title": table_title,
        "table_description": table_description,
    }


class SuperExamListMixin(SuperDashboardPageMixin):
    active_nav = "exam_operations"
    page_kicker = "Exam operations"


class SuperRegisteredCandidatesView(SuperExamRegistrationsView):
    template_name = "web/super_dashboard/exams/candidates.html"
    page_title = "Registered Candidates"
    page_description = "Search real UserRegistration records without exposing identity documents or credentials."
    page_kicker = "Exam operations · Candidates"
    active_nav = "exam_candidates"


class SuperTemporaryCandidatesView(SuperExamListMixin, TemplateView):
    template_name = "web/super_dashboard/exams/temporary_candidates.html"
    page_title = "Temporary Candidates"
    page_description = "Review temporary exam candidates and the recorded eligibility flags available in the model."

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = TemporaryUser.objects.all()
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(name__icontains=search)
                | Q(mobile__icontains=search)
                | Q(email__icontains=search)
                | Q(state__icontains=search)
                | Q(district__icontains=search)
                | Q(panchayat__icontains=search)
                | Q(user__username__icontains=search)
            )
        payment = (self.request.GET.get("payment") or "").strip()
        if payment in {"paid", "unpaid"}:
            queryset = queryset.filter(payment=payment == "paid")
        exam = (self.request.GET.get("exam") or "").strip()
        if exam in {"passed", "not_passed"}:
            queryset = queryset.filter(main_exam_passed=exam == "passed")
        date_filter, date_fields = _date_fields(self.request)
        queryset = _apply_date_filter(queryset, "registration_date", date_filter)
        queryset = queryset.select_related("user").order_by("-registration_date", "-id")
        pagination = _paginate(self.request, queryset)
        rows = []
        for candidate in pagination["page_obj"].object_list:
            rows.append(
                {
                    "name": candidate.name or "Unnamed candidate",
                    "identifier": candidate.user.get_username() if candidate.user else f"Temporary #{candidate.pk}",
                    "mobile": candidate.mobile or "—",
                    "email": candidate.email or "—",
                    "state": candidate.state or "—",
                    "district": candidate.district or "—",
                    "panchayat": candidate.panchayat or "—",
                    "registered_at": _human_datetime(candidate.registration_date),
                    "status": "Paid" if candidate.payment else "Unpaid",
                    "status_tone": _tone("paid" if candidate.payment else "unpaid"),
                    "exam_status": "Passed" if candidate.main_exam_passed else "Not passed",
                    "exam_tone": _tone("passed" if candidate.main_exam_passed else "not passed"),
                    "url": reverse("web:super_candidate_detail", kwargs={"pk": candidate.pk}) + "?source=temporary",
                }
            )
        filters = _filter_fields(
            self.request,
            search_label="Search candidates",
            search_placeholder="Name, username, mobile, email or location",
            extra=[
                _select("payment", "Payment", payment, _options([("paid", "Paid"), ("unpaid", "Unpaid")])),
                _select("exam", "Main exam", exam, _options([("passed", "Passed"), ("not_passed", "Not passed")])),
                *date_fields,
            ],
        )
        summary_cards = [
            {"label": "Candidates in result", "value": _format_number(pagination["count"]), "icon": "users", "tone": "blue"},
            {"label": "Paid candidates", "value": _format_number(TemporaryUser.objects.filter(payment=True).count()), "icon": "badge-check", "tone": "green"},
            {"label": "Main exam passed", "value": _format_number(TemporaryUser.objects.filter(main_exam_passed=True).count()), "icon": "graduation-cap", "tone": "purple"},
        ]
        context.update(_list_context(
            self.request,
            pagination,
            rows,
            [
                {"key": "name", "label": "Candidate"},
                {"key": "identifier", "label": "Username / ID"},
                {"key": "mobile", "label": "Mobile"},
                {"key": "state", "label": "State"},
                {"key": "district", "label": "District"},
                {"key": "panchayat", "label": "Panchayat"},
                {"key": "registered_at", "label": "Registered"},
                {"key": "status", "label": "Payment"},
                {"key": "exam_status", "label": "Main exam"},
            ],
            reverse("web:super_temporary_candidates"),
            filters,
            empty_title="No temporary candidates found",
            empty_description="TemporaryUser records will appear here when the public exam workflow creates them.",
            summary_cards=summary_cards,
            table_title="Temporary candidate directory",
            table_description="A safe operational view; Aadhaar numbers, photos and uploaded documents are excluded.",
        ))
        context["date_filter"] = date_filter
        return context


class SuperDocumentValidationsView(SuperDocumentQueueView):
    template_name = "web/super_dashboard/exams/document_validations.html"
    page_title = "Document Validations"
    page_description = "Review document-validation records using the existing submission workflow."
    page_kicker = "Exam operations · Validation centre"
    active_nav = "validation"


class SuperDocumentValidationDecisionView(SuperStaffReviewMixin, View):
    """Record an audited staff decision without exposing identity data."""

    active_nav = "validation"
    page_kicker = "Exam operations · Validation centre"

    def post(self, request, pk, *args, **kwargs):
        decision = (request.POST.get("decision") or "").strip().lower()
        if decision != "manual_approve" and not request.user.is_superuser:
            raise PermissionDenied
        if decision not in {"verify", "rescan", "manual_approve"}:
            messages.error(request, "Choose a valid document-validation decision.")
            return redirect("web:super_document_validations")

        candidate = get_object_or_404(TemporaryUser, pk=pk)
        with transaction.atomic():
            validation = get_object_or_404(
                DocumentValidation.objects.select_for_update(), user=candidate
            )
            if validation.status != DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED:
                messages.error(
                    request,
                    "Only records awaiting staff review can receive this decision.",
                )
                return redirect("web:super_document_validations")

            if decision == "manual_approve":
                if request.POST.get("confirm_checks") != "on":
                    messages.error(
                        request,
                        "Confirm the document checks before approving manually.",
                    )
                    return redirect("web:super_document_validations")
                validation.status = DocumentValidation.STATUS_MANUAL_VERIFIED
                validation.status_reason = "manual_staff_verified"
                messages.success(request, "Document validation approved manually.")
            elif decision == "verify":
                if not validation.signature_verified_at:
                    messages.error(
                        request,
                        "This record has no verified Secure QR signature and cannot be approved.",
                    )
                    return redirect("web:super_document_validations")
                validation.status = DocumentValidation.STATUS_VERIFIED
                validation.status_reason = "staff_verified"
                messages.success(request, "Document validation marked as verified.")
            else:
                validation.status = DocumentValidation.STATUS_RESCAN_REQUIRED
                validation.status_reason = "staff_rescan_required"
                messages.success(request, "A new document scan is required.")

            validation.reviewed_by = request.user
            validation.reviewed_at = timezone.now()
            validation.save(
                update_fields=[
                    "status",
                    "status_reason",
                    "reviewed_by",
                    "reviewed_at",
                ]
            )
        return redirect("web:super_document_validations")


class SuperExamValidationsView(SuperExamListMixin, TemplateView):
    template_name = "web/super_dashboard/exams/exam_validations.html"
    page_title = "Exam Validations"
    page_description = "Review captured exam-validation records separately from document submissions."
    page_kicker = "Exam operations · Validation centre"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = ExamValidation.objects.select_related("user", "user__user")
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(user__user__name__icontains=search)
                | Q(user__user__mobile__icontains=search)
                | Q(user__user__email__icontains=search)
                | Q(user__user__user__username__icontains=search)
            )
        pagination = _paginate(self.request, queryset.order_by("-id"))
        rows = []
        for item in pagination["page_obj"].object_list:
            candidate = item.user.user if item.user else None
            rows.append(
                {
                    "name": candidate.name if candidate else "Unknown candidate",
                    "identifier": candidate.user.get_username() if candidate and candidate.user else f"Validation #{item.pk}",
                    "mobile": candidate.mobile if candidate else "—",
                    "record": f"Exam validation #{item.pk}",
                    "status": "Recorded",
                    "status_tone": "warning",
                    "date": "Date unavailable",
                    "url": reverse("web:super_candidate_detail", kwargs={"pk": candidate.pk}) + "?source=temporary" if candidate else reverse("web:super_exam_validations"),
                }
            )
        filters = _filter_fields(self.request, search_label="Search validations", search_placeholder="Candidate name, mobile or username")
        context.update(_list_context(
            self.request,
            pagination,
            rows,
            [
                {"key": "name", "label": "Candidate"},
                {"key": "identifier", "label": "Username / ID"},
                {"key": "mobile", "label": "Mobile"},
                {"key": "record", "label": "Record"},
                {"key": "date", "label": "Recorded"},
                {"key": "status", "label": "Status"},
            ],
            reverse("web:super_exam_validations"),
            filters,
            empty_title="No exam validation records found",
            empty_description="The current model stores validation images but does not expose a separate approval status or timestamp.",
            summary_cards=[{"label": "Validation records", "value": _format_number(pagination["count"]), "icon": "scan-face", "tone": "blue"}],
            table_title="Exam validation records",
            table_description="Image fields are intentionally not rendered in the dashboard.",
        ))
        return context


class SuperMainProgressView(SuperMainExamView):
    template_name = "web/super_dashboard/exams/main_progress.html"
    page_title = "Main Exam Progress"
    page_description = "Monitor MainExamProgress records, attempts and recorded result statuses."
    page_kicker = "Exam operations · Exam progress"
    active_nav = "progress"


class SuperExemptionPageMixin(SuperDashboardPageMixin):
    """Use the existing Super Dashboard shell for authorized staff approvals."""

    def test_func(self):
        return can_approve_exemptions(self.request.user)


def _exemption_candidate_queryset(request):
    queryset = TemporaryUser.objects.filter(
        user_id__in=MainExamRegistration.objects.values("user_id")
    ).select_related("user")
    search = (request.GET.get("q") or "").strip()
    if search:
        registration_user_ids = MainExamRegistration.objects.filter(
            username__icontains=search
        ).values("user_id")
        queryset = queryset.filter(
            Q(name__icontains=search)
            | Q(mobile__icontains=search)
            | Q(email__icontains=search)
            | Q(user__username__icontains=search)
            | Q(user_id__in=registration_user_ids)
        )
    return queryset.order_by("name", "id")


def _exemption_row(candidate):
    registration = tec_registration_for(candidate)
    exemption = MainExamExemption.objects.filter(candidate=candidate).first()
    document_validation = DocumentValidation.objects.filter(user=candidate).first()
    centre_account = CentreUserAccount.objects.filter(
        Q(user_id=candidate.user_id)
        | Q(source_system="sscentrepreneur", source_candidate_id=candidate.pk)
    ).first()
    document_verified = bool(
        document_validation
        and document_validation.status in DocumentValidation.VERIFIED_STATUSES
    )
    reasons = exemption_ineligibility_reasons(candidate) if not exemption else []
    return {
        "candidate": candidate,
        "registration": registration,
        "exemption": exemption,
        "centre_account": centre_account,
        "document_verified": document_verified,
        "document_status": (
            document_validation.get_status_display()
            if document_validation
            else "Pending"
        ),
        "tec_passed_count": TecExamProgress.objects.filter(
            user=candidate, status="Passed"
        ).count(),
        "eligibility_reasons": reasons,
        "detail_url": reverse(
            "web:super_exam_exemption_detail", kwargs={"pk": candidate.pk}
        ),
    }


class SuperExamExemptionsView(SuperExemptionPageMixin, TemplateView):
    template_name = "web/super_dashboard/exams/exemptions.html"
    page_title = "Main Exam Exemptions"
    page_description = "Review registered candidate details and record explicit, audited Main Exam exemptions."
    page_kicker = "Exam operations · Exemptions"
    active_nav = "progress"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = [_exemption_row(candidate) for candidate in _exemption_candidate_queryset(self.request)[:100]]
        context.update(
            {
                "rows": rows,
                "pending_rows": [row for row in rows if not row["exemption"]],
                "search": self.request.GET.get("q", ""),
            }
        )
        return context


class SuperExamExemptionDetailView(SuperExemptionPageMixin, TemplateView):
    template_name = "web/super_dashboard/exams/exemption_detail.html"
    page_title = "Review Main Exam Exemption"
    page_description = "Verify the candidate record and eligibility before recording an administrative approval."
    page_kicker = "Exam operations · Exemptions"
    active_nav = "progress"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        candidate = get_object_or_404(
            TemporaryUser.objects.select_related("user"), pk=self.kwargs["pk"]
        )
        registration = tec_registration_for(candidate)
        exemption = MainExamExemption.objects.filter(candidate=candidate).first()
        document_validation = DocumentValidation.objects.filter(user=candidate).first()
        context.update(
            {
                "candidate": candidate,
                "registration": registration,
                "exemption": exemption,
                "document_verified": bool(
                    document_validation
                    and document_validation.status in DocumentValidation.VERIFIED_STATUSES
                ),
                "document_status": (
                    document_validation.get_status_display()
                    if document_validation
                    else "Pending"
                ),
                "tec_passed_count": TecExamProgress.objects.filter(
                    user=candidate, status="Passed"
                ).count(),
                "eligibility_reasons": exemption_ineligibility_reasons(candidate)
                if not exemption
                else [],
                "main_progress": MainExamProgress.objects.filter(
                    user_id=candidate.user_id
                ).order_by("attempt_number", "id"),
                "centre_account": CentreUserAccount.objects.filter(
                    Q(user_id=candidate.user_id)
                    | Q(source_system="sscentrepreneur", source_candidate_id=candidate.pk)
                ).first(),
            }
        )
        return context


class SuperExamExemptionApproveView(SuperExemptionPageMixin, TemplateView):
    def post(self, request, pk, *args, **kwargs):
        try:
            outcome = approve_main_exam_exemption(
                pk,
                approved_by_name=request.POST.get("approved_by_name"),
                exemption_reason=request.POST.get("exemption_reason"),
                details_verified=request.POST.get("details_verified") == "on",
                eligibility_confirmed=request.POST.get("eligibility_confirmed") == "on",
                submitted_by=request.user,
            )
        except (ExemptionApprovalError, TemporaryUser.DoesNotExist) as exc:
            messages.error(request, str(exc))
        else:
            if outcome.result == "already_approved":
                messages.info(request, "This candidate is already approved; no duplicate approval was created.")
            else:
                messages.success(request, "Main Exam exemption approved. Centre provisioning is processing separately.")
        return redirect("web:super_exam_exemption_detail", pk=pk)


class SuperExamExemptionBulkApproveView(SuperExemptionPageMixin, TemplateView):
    def post(self, request, *args, **kwargs):
        candidate_ids = list(dict.fromkeys(request.POST.getlist("candidate_ids")))
        if not candidate_ids:
            messages.warning(request, "Select at least one candidate for bulk review.")
            return redirect("web:super_exam_exemptions")

        for candidate_id in candidate_ids:
            details_verified = request.POST.get(f"details_verified_{candidate_id}") == "on"
            eligibility_confirmed = request.POST.get(f"eligibility_confirmed_{candidate_id}") == "on"
            if not details_verified or not eligibility_confirmed:
                messages.warning(request, f"Candidate {candidate_id}: skipped because both individual review confirmations were not supplied.")
                continue
            try:
                outcome = approve_main_exam_exemption(
                    candidate_id,
                    approved_by_name=request.POST.get(f"approved_by_name_{candidate_id}"),
                    exemption_reason=request.POST.get(f"exemption_reason_{candidate_id}"),
                    details_verified=details_verified,
                    eligibility_confirmed=eligibility_confirmed,
                    submitted_by=request.user,
                )
            except (ExemptionApprovalError, TemporaryUser.DoesNotExist) as exc:
                messages.warning(request, f"Candidate {candidate_id}: skipped — {exc}")
            else:
                label = "approved" if outcome.result == "approved" else "already approved"
                messages.success(request, f"Candidate {candidate_id}: {label}.")
        return redirect("web:super_exam_exemptions")


class SuperExamExemptionRetryView(SuperExemptionPageMixin, TemplateView):
    def post(self, request, pk, *args, **kwargs):
        stage = (request.POST.get("stage") or "").strip()
        exemption = MainExamExemption.objects.filter(pk=pk).first()
        if exemption is None:
            messages.error(request, "The exemption record was not found.")
            return redirect("web:super_exam_exemptions")
        try:
            exemption = retry_exemption_stage(pk, stage)
        except ExemptionApprovalError as exc:
            messages.error(request, str(exc))
        else:
            messages.info(
                request,
                f"Retry completed. Centre: {exemption.get_centre_account_status_display()}; "
                f"SSCEGOV: {exemption.get_sync_status_display()}; "
                f"Email: {exemption.get_email_status_display()}.",
            )
        return redirect(
            "web:super_exam_exemption_detail", pk=exemption.candidate_id
        )


class SuperTecProgressView(SuperExamListMixin, TemplateView):
    template_name = "web/super_dashboard/exams/tec_progress.html"
    page_title = "TEC Exam Progress"
    page_description = "Monitor TEC exam progress using the recorded category, score and status fields."
    page_kicker = "Exam operations · Exam progress"
    active_nav = "progress"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = TecExamProgress.objects.select_related("user", "exam_category")
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(user__name__icontains=search)
                | Q(user__mobile__icontains=search)
                | Q(user__email__icontains=search)
                | Q(user__user__username__icontains=search)
                | Q(exam_category__name__icontains=search)
                | Q(status__icontains=search)
            )
        status = (self.request.GET.get("status") or "").strip()
        if status:
            queryset = queryset.filter(status=status)
        date_filter, date_fields = _date_fields(self.request, label_from="Started from", label_to="Started to")
        queryset = _apply_date_filter(queryset, "started_at", date_filter)
        pagination = _paginate(self.request, queryset.order_by("-started_at", "-id"))
        rows = []
        for progress in pagination["page_obj"].object_list:
            rows.append(
                {
                    "name": progress.user.name if progress.user else "Unknown candidate",
                    "identifier": progress.user.user.get_username() if progress.user and progress.user.user else f"Candidate #{progress.user_id}",
                    "category": progress.exam_category.name if progress.exam_category else "—",
                    "score": f"{progress.correct_answers}/{progress.total_questions}" if progress.total_questions else "—",
                    "status": progress.status or "Open",
                    "status_tone": _tone(progress.status),
                    "started_at": _human_datetime(progress.started_at),
                    "completed_at": _human_datetime(progress.completed_at),
                    "url": reverse("web:super_candidate_detail", kwargs={"pk": progress.user_id}) + "?source=temporary",
                }
            )
        filters = _filter_fields(
            self.request,
            search_label="Search progress",
            search_placeholder="Candidate, category or status",
            extra=[
                _select("status", "Status", status, _options([(value, label) for value, label in TecExamProgress.STATUS_CHOICES])),
                *date_fields,
            ],
        )
        context.update(_list_context(
            self.request,
            pagination,
            rows,
            [
                {"key": "name", "label": "Candidate"},
                {"key": "identifier", "label": "Username / ID"},
                {"key": "category", "label": "Category"},
                {"key": "score", "label": "Score"},
                {"key": "status", "label": "Status"},
                {"key": "started_at", "label": "Started"},
                {"key": "completed_at", "label": "Completed"},
            ],
            reverse("web:super_tec_progress"),
            filters,
            empty_title="No TEC progress records found",
            empty_description="TEC progress will appear here when candidates begin a category exam.",
            summary_cards=[
                {"label": "Attempts in result", "value": _format_number(pagination["count"]), "icon": "timer", "tone": "blue"},
                {"label": "Passed", "value": _format_number(TecExamProgress.objects.filter(status="Passed").count()), "icon": "circle-check", "tone": "green"},
                {"label": "Open / locked", "value": _format_number(TecExamProgress.objects.filter(status__in=["Open", "Locked"]).count()), "icon": "clock-3", "tone": "amber"},
            ],
            table_title="TEC progress records",
            table_description="Score and status are shown exactly as stored by the TEC exam workflow.",
        ))
        return context


class _OneCorrectOptionFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        correct_count = sum(
            1
            for form in self.forms
            if form.cleaned_data and not form.cleaned_data.get("DELETE") and form.cleaned_data.get("is_correct")
        )
        if correct_count > 1:
            raise ValidationError("Only one option can be marked as correct.")


class ExamCategoryForm(forms.ModelForm):
    slug = forms.CharField(required=False, label="Slug")

    class Meta:
        model = ExamCategory
        fields = ["name", "slug"]
        widgets = {"name": forms.TextInput(attrs={"placeholder": "Category name"}), "slug": forms.TextInput(attrs={"placeholder": "Optional URL slug"})}

    def clean_slug(self):
        slug = (self.cleaned_data.get("slug") or "").strip()
        if not slug:
            slug = slugify(self.cleaned_data.get("name") or "")
        return slug


class QuestionForm(forms.ModelForm):
    class Meta:
        model = Question
        fields = ["exam_category", "question", "slug"]
        widgets = {"question": forms.Textarea(attrs={"rows": 4, "placeholder": "Enter the TEC question"}), "slug": forms.TextInput(attrs={"placeholder": "Optional slug; generated when empty"})}


class MainExamQuestionForm(forms.ModelForm):
    class Meta:
        model = MainExamQuestion
        fields = ["question_text"]
        widgets = {"question_text": forms.Textarea(attrs={"rows": 4, "placeholder": "Enter the main exam question"})}


class ResourceForm(forms.ModelForm):
    class Meta:
        model = Resources
        fields = ["description", "file"]
        widgets = {"description": forms.TextInput(attrs={"placeholder": "Resource title or description"})}


class RegistrationStateForm(forms.ModelForm):
    class Meta:
        model = RegistrationState
        fields = ["name"]


class RegistrationDistrictForm(forms.ModelForm):
    class Meta:
        model = RegistrationDistrict
        fields = ["state", "district_name"]


class RegistrationPanchayatForm(forms.ModelForm):
    class Meta:
        model = RegistrationPanchayat
        fields = ["state", "district", "local_body", "name"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        state_id = self.data.get("state") or getattr(self.instance, "state_id", None)
        if state_id:
            self.fields["district"].queryset = RegistrationDistrict.objects.filter(state_id=state_id).order_by("district_name")
        else:
            self.fields["district"].queryset = RegistrationDistrict.objects.select_related("state").order_by("state__name", "district_name")

    def clean(self):
        cleaned = super().clean()
        state = cleaned.get("state")
        district = cleaned.get("district")
        if state and district and district.state_id != state.state_id:
            raise ValidationError("Choose a district belonging to the selected state.")
        return cleaned


QuestionOptionFormSet = inlineformset_factory(
    Question,
    Option,
    fields=["option", "is_correct"],
    extra=4,
    can_delete=True,
    formset=_OneCorrectOptionFormSet,
)
MainQuestionOptionFormSet = inlineformset_factory(
    MainExamQuestion,
    MainExamOption,
    fields=["option", "is_correct"],
    extra=4,
    can_delete=True,
    formset=_OneCorrectOptionFormSet,
)


class _ModelFormPage(SuperExamListMixin, TemplateView):
    form_class = None
    model = None
    form_title = "Edit record"
    list_url_name = ""
    object_url_kwarg = "pk"

    def get_object(self):
        pk = self.kwargs.get(self.object_url_kwarg)
        return get_object_or_404(self.model, pk=pk) if pk else None

    def get_form(self, *, data=None, files=None):
        return self.form_class(data=data, files=files, instance=self.get_object())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({"form": kwargs.get("form") or self.get_form(), "form_title": self.form_title, "cancel_url": reverse(self.list_url_name)})
        return context

    def post(self, request, *args, **kwargs):
        form = self.get_form(data=request.POST, files=request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, "The record was saved successfully.")
            return redirect(self.list_url_name)
        return self.render_to_response(self.get_context_data(form=form))


class SuperExamCategoryFormView(_ModelFormPage):
    template_name = "web/super_dashboard/forms/category.html"
    model = ExamCategory
    form_class = ExamCategoryForm
    list_url_name = "web:super_exam_categories"
    page_title = "Exam category"
    page_description = "Maintain the existing TEC exam categories used by the question bank."
    form_title = "Exam category"
    active_nav = "question_bank"


class SuperExamCategoryDeleteView(SuperExamListMixin, TemplateView):
    def post(self, request, pk, *args, **kwargs):
        category = get_object_or_404(ExamCategory, pk=pk)
        if category.questions.exists():
            messages.error(request, "This category still has questions. Remove or reassign those questions before deleting it.")
        else:
            category.delete()
            messages.success(request, "The exam category was deleted.")
        return redirect("web:super_exam_categories")


class SuperQuestionFormView(SuperExamListMixin, TemplateView):
    template_name = "web/super_dashboard/forms/question.html"
    page_title = "TEC question"
    page_description = "Create or edit a TEC question while preserving the existing option and scoring model."
    active_nav = "question_bank"

    def get_object(self):
        pk = self.kwargs.get("pk")
        return Question.objects.filter(pk=pk).first() if pk else None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        question = self.get_object()
        context.update({
            "form": kwargs.get("form") or QuestionForm(instance=question),
            "option_formset": kwargs.get("option_formset") or QuestionOptionFormSet(instance=question),
            "form_title": "Edit TEC question" if question else "Add TEC question",
            "cancel_url": reverse("web:super_questions"),
        })
        return context

    def post(self, request, *args, **kwargs):
        question = self.get_object()
        form = QuestionForm(request.POST, instance=question)
        if form.is_valid():
            with transaction.atomic():
                question = form.save()
                option_formset = QuestionOptionFormSet(request.POST, instance=question)
                if not option_formset.is_valid():
                    transaction.set_rollback(True)
                    return self.render_to_response(self.get_context_data(form=form, option_formset=option_formset))
                option_formset.instance = question
                option_formset.save()
            messages.success(request, "The TEC question and options were saved.")
            return redirect("web:super_questions")
        option_formset = QuestionOptionFormSet(request.POST, instance=question)
        return self.render_to_response(self.get_context_data(form=form, option_formset=option_formset))


class SuperQuestionDeleteView(SuperExamListMixin, TemplateView):
    def post(self, request, pk, *args, **kwargs):
        question = get_object_or_404(Question, pk=pk)
        question.delete()
        messages.success(request, "The TEC question was deleted.")
        return redirect("web:super_questions")


class SuperMainQuestionFormView(SuperExamListMixin, TemplateView):
    template_name = "web/super_dashboard/forms/main_question.html"
    page_title = "Main exam question"
    page_description = "Create or edit a main-exam question and its existing option records."
    active_nav = "question_bank"

    def get_object(self):
        pk = self.kwargs.get("pk")
        return MainExamQuestion.objects.filter(pk=pk).first() if pk else None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        question = self.get_object()
        context.update({
            "form": kwargs.get("form") or MainExamQuestionForm(instance=question),
            "option_formset": kwargs.get("option_formset") or MainQuestionOptionFormSet(instance=question),
            "form_title": "Edit main exam question" if question else "Add main exam question",
            "cancel_url": reverse("web:super_main_questions"),
        })
        return context

    def post(self, request, *args, **kwargs):
        question = self.get_object()
        form = MainExamQuestionForm(request.POST, instance=question)
        if form.is_valid():
            with transaction.atomic():
                question = form.save()
                option_formset = MainQuestionOptionFormSet(request.POST, instance=question)
                if not option_formset.is_valid():
                    transaction.set_rollback(True)
                    return self.render_to_response(self.get_context_data(form=form, option_formset=option_formset))
                option_formset.instance = question
                option_formset.save()
            messages.success(request, "The main exam question and options were saved.")
            return redirect("web:super_main_questions")
        option_formset = MainQuestionOptionFormSet(request.POST, instance=question)
        return self.render_to_response(self.get_context_data(form=form, option_formset=option_formset))


class SuperMainQuestionDeleteView(SuperExamListMixin, TemplateView):
    def post(self, request, pk, *args, **kwargs):
        question = get_object_or_404(MainExamQuestion, pk=pk)
        question.delete()
        messages.success(request, "The main exam question was deleted.")
        return redirect("web:super_main_questions")


class SuperExamCategoriesView(SuperExamListMixin, TemplateView):
    template_name = "web/super_dashboard/exams/categories.html"
    page_title = "Exam Categories"
    page_description = "Manage the existing TEC exam categories and see their question counts."
    active_nav = "question_bank"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        search = (self.request.GET.get("q") or "").strip()
        queryset = ExamCategory.objects.annotate(question_count=Count("questions"))
        if search:
            queryset = queryset.filter(Q(name__icontains=search) | Q(slug__icontains=search))
        pagination = _paginate(self.request, queryset.order_by("name", "id"))
        rows = [{
            "name": item.name,
            "slug": item.slug,
            "questions": _format_number(item.question_count),
            "url": reverse("web:super_exam_category_edit", kwargs={"pk": item.pk}),
            "edit_url": reverse("web:super_exam_category_edit", kwargs={"pk": item.pk}),
            "delete_url": reverse("web:super_exam_category_delete", kwargs={"pk": item.pk}),
        } for item in pagination["page_obj"].object_list]
        context.update(_list_context(
            self.request, pagination, rows,
            [{"key": "name", "label": "Category"}, {"key": "slug", "label": "Slug"}, {"key": "questions", "label": "Questions"}],
            reverse("web:super_exam_categories"),
            _filter_fields(self.request, search_label="Search categories", search_placeholder="Category name or slug"),
            page_actions=[{"label": "Add category", "url": reverse("web:super_exam_category_add"), "icon": "plus", "tone": "primary"}],
            empty_title="No exam categories found", empty_description="Add the first category to begin managing the existing question bank.",
            summary_cards=[{"label": "Categories", "value": _format_number(pagination["count"]), "icon": "folders", "tone": "purple"}, {"label": "Questions", "value": _format_number(Question.objects.count()), "icon": "help-circle", "tone": "blue"}],
            table_title="TEC exam categories", table_description="Category records are used by the existing TEC exam workflow.",
        ))
        return context


class SuperQuestionsView(SuperExamListMixin, TemplateView):
    template_name = "web/super_dashboard/exams/questions.html"
    page_title = "TEC Questions"
    page_description = "Manage TEC questions and their real Option records without changing scoring behavior."
    active_nav = "question_bank"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        queryset = Question.objects.select_related("exam_category").annotate(option_count=Count("options"))
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(Q(question__icontains=search) | Q(exam_category__name__icontains=search))
        category = (self.request.GET.get("category") or "").strip()
        if category:
            queryset = queryset.filter(exam_category_id=category)
        pagination = _paginate(self.request, queryset.order_by("-id"))
        rows = [{
            "name": item.question,
            "category": item.exam_category.name if item.exam_category else "—",
            "slug": item.slug,
            "options": _format_number(item.option_count),
            "url": reverse("web:super_question_edit", kwargs={"pk": item.pk}),
            "edit_url": reverse("web:super_question_edit", kwargs={"pk": item.pk}),
            "delete_url": reverse("web:super_question_delete", kwargs={"pk": item.pk}),
        } for item in pagination["page_obj"].object_list]
        categories = [(str(item.pk), item.name) for item in ExamCategory.objects.order_by("name")]
        filters = _filter_fields(self.request, search_label="Search questions", search_placeholder="Question text or category", extra=[_select("category", "Category", category, _options(categories))])
        context.update(_list_context(
            self.request, pagination, rows,
            [{"key": "name", "label": "Question"}, {"key": "category", "label": "Category"}, {"key": "slug", "label": "Slug"}, {"key": "options", "label": "Options"}],
            reverse("web:super_questions"), filters,
            page_actions=[{"label": "Add question", "url": reverse("web:super_question_add"), "icon": "plus", "tone": "primary"}],
            empty_title="No TEC questions found", empty_description="Add a question or adjust the category search.",
            summary_cards=[{"label": "Questions", "value": _format_number(pagination["count"]), "icon": "help-circle", "tone": "blue"}, {"label": "Categories", "value": _format_number(ExamCategory.objects.count()), "icon": "folders", "tone": "purple"}],
            table_title="TEC question bank", table_description="Options are managed through the existing one-correct-answer model constraint.",
        ))
        return context


class SuperMainQuestionsView(SuperExamListMixin, TemplateView):
    template_name = "web/super_dashboard/exams/main_questions.html"
    page_title = "Main Exam Questions"
    page_description = "Manage the separate MainExamQuestion bank and its real MainExamOption records."
    active_nav = "question_bank"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        search = (self.request.GET.get("q") or "").strip()
        queryset = MainExamQuestion.objects.annotate(option_count=Count("options"))
        if search:
            queryset = queryset.filter(question_text__icontains=search)
        pagination = _paginate(self.request, queryset.order_by("-created_at", "-id"))
        rows = [{
            "name": item.question_text,
            "created_at": _human_datetime(item.created_at),
            "options": _format_number(item.option_count),
            "url": reverse("web:super_main_question_edit", kwargs={"pk": item.pk}),
            "edit_url": reverse("web:super_main_question_edit", kwargs={"pk": item.pk}),
            "delete_url": reverse("web:super_main_question_delete", kwargs={"pk": item.pk}),
        } for item in pagination["page_obj"].object_list]
        context.update(_list_context(
            self.request, pagination, rows,
            [{"key": "name", "label": "Question"}, {"key": "created_at", "label": "Created"}, {"key": "options", "label": "Options"}],
            reverse("web:super_main_questions"),
            _filter_fields(self.request, search_label="Search main questions", search_placeholder="Question text"),
            page_actions=[{"label": "Add question", "url": reverse("web:super_main_question_add"), "icon": "plus", "tone": "primary"}],
            empty_title="No main exam questions found", empty_description="The main exam question bank is empty or does not match the search.",
            summary_cards=[{"label": "Main questions", "value": _format_number(pagination["count"]), "icon": "list-checks", "tone": "purple"}],
            table_title="Main exam question bank", table_description="This list is intentionally separate from TEC questions.",
        ))
        return context


class SuperExamResourcesView(SuperExamListMixin, TemplateView):
    template_name = "web/super_dashboard/exams/resources.html"
    page_title = "Learning Resources"
    page_description = "Manage the existing Resources records used by the exam resource library."
    active_nav = "resources"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        search = (self.request.GET.get("q") or "").strip()
        queryset = Resources.objects.all()
        if search:
            queryset = queryset.filter(description__icontains=search)
        pagination = _paginate(self.request, queryset.order_by("-id"))
        rows = [{
            "name": resource.description,
            "file": resource.file.name if resource.file else "No file",
            "file_url": resource.file.url if resource.file else "",
            "url": reverse("web:super_resource_edit", kwargs={"pk": resource.pk}),
            "edit_url": reverse("web:super_resource_edit", kwargs={"pk": resource.pk}),
            "delete_url": reverse("web:super_resource_delete", kwargs={"pk": resource.pk}),
        } for resource in pagination["page_obj"].object_list]
        context.update(_list_context(
            self.request, pagination, rows,
            [{"key": "name", "label": "Description"}, {"key": "file", "label": "File"}],
            reverse("web:super_exam_resources"),
            _filter_fields(self.request, search_label="Search resources", search_placeholder="Title or description"),
            page_actions=[{"label": "Add resource", "url": reverse("web:super_resource_add"), "icon": "plus", "tone": "primary"}],
            empty_title="No learning resources found", empty_description="Add a resource when the exam resource library is ready for new content.",
            summary_cards=[{"label": "Resources", "value": _format_number(pagination["count"]), "icon": "book-open", "tone": "blue"}],
            table_title="Learning resources", table_description="File links use the existing Resources.file field.",
        ))
        return context


class SuperExamResourceFormView(_ModelFormPage):
    template_name = "web/super_dashboard/forms/resource.html"
    model = Resources
    form_class = ResourceForm
    list_url_name = "web:super_exam_resources"
    page_title = "Learning resource"
    page_description = "Add or edit an existing exam resource record."
    form_title = "Learning resource"
    active_nav = "resources"


class SuperExamResourceDeleteView(SuperExamListMixin, TemplateView):
    def post(self, request, pk, *args, **kwargs):
        resource = get_object_or_404(Resources, pk=pk)
        resource.delete()
        messages.success(request, "The learning resource was deleted.")
        return redirect("web:super_exam_resources")


class SuperExamPaymentsView(SuperExamListMixin, TemplateView):
    template_name = "web/super_dashboard/exams/payments.html"
    page_title = "Exam Payments"
    page_description = "Review exam.Payment records with safe payment references, status and amount fields."
    active_nav = "exam_payments"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        registration_columns = _registration_columns_in_database()
        district_column = "district_id" if "district_id" in registration_columns else "district" if "district" in registration_columns else None
        district_expression = (
            RawSQL(connection.ops.quote_name(district_column), [], output_field=CharField())
            if district_column else RawSQL("''", [], output_field=CharField())
        )
        queryset = Payment.objects.annotate(
            candidate_name=F("user_registration__name"),
            candidate_mobile=F("user_registration__mobile"),
            candidate_state=F("user_registration__state"),
            candidate_district=district_expression,
        )
        search = (self.request.GET.get("q") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(provider_order_id__icontains=search)
                | Q(payment_id__icontains=search)
                | Q(candidate_name__icontains=search)
                | Q(candidate_mobile__icontains=search)
                | Q(candidate_state__icontains=search)
                | Q(candidate_district__icontains=search)
            )
        status = (self.request.GET.get("status") or "").strip()
        if status:
            queryset = queryset.filter(status=status)
        kind = (self.request.GET.get("kind") or "").strip()
        if kind in {"registration", "certificate"}:
            queryset = queryset.filter(is_certificate_payment=kind == "certificate")
        summary = queryset.aggregate(total=Sum("amount"), count=Count("id"))
        pagination = _paginate(self.request, queryset.order_by("-id"))
        rows = []
        for payment in pagination["page_obj"].object_list:
            rows.append({
                "name": payment.candidate_name or "Unknown candidate",
                "mobile": payment.candidate_mobile or "—",
                "order": payment.provider_order_id or "—",
                "payment_id": payment.payment_id or "—",
                "amount": _format_inr(payment.amount),
                "type": "Certificate" if payment.is_certificate_payment else "Registration",
                "status": payment.status or "—",
                "status_tone": _tone(payment.status),
                "url": reverse("web:super_candidate_detail", kwargs={"pk": payment.user_registration_id}) if payment.user_registration_id else reverse("web:super_exam_payments"),
            })
        filters = _filter_fields(
            self.request,
            search_label="Search payments",
            search_placeholder="Order ID, payment ID, candidate or mobile",
            extra=[
                _select("status", "Status", status, _options([(value, label) for value, label in PaymentStatus.CHOICES])),
                _select("kind", "Payment type", kind, _options([("registration", "Registration"), ("certificate", "Certificate")])),
            ],
        )
        context.update(_list_context(
            self.request, pagination, rows,
            [{"key": "name", "label": "Candidate"}, {"key": "mobile", "label": "Mobile"}, {"key": "order", "label": "Order ID"}, {"key": "payment_id", "label": "Payment ID"}, {"key": "amount", "label": "Amount"}, {"key": "type", "label": "Type"}, {"key": "status", "label": "Status"}],
            reverse("web:super_exam_payments"), filters,
            empty_title="No exam payments found", empty_description="The Payment model has no records matching the selected filters.",
            summary_cards=[
                {"label": "Transactions", "value": _format_number(summary["count"]), "icon": "receipt-text", "tone": "blue"},
                {"label": "Filtered amount", "value": _format_inr(summary["total"]), "icon": "badge-indian-rupee", "tone": "green"},
            ],
            table_title="Exam payment records", table_description="The Payment model has no transaction date or payment-method field; signatures and raw gateway callback data are never rendered.",
        ))
        return context


class _LocationListMixin(SuperExamListMixin):
    active_nav = "locations"


class SuperRegistrationStatesView(_LocationListMixin, TemplateView):
    template_name = "web/super_dashboard/locations/states.html"
    page_title = "Registration States"
    page_description = "Manage the state master used by the existing State → District → Panchayat registration flow."

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        search = (self.request.GET.get("q") or "").strip()
        queryset = RegistrationState.objects.annotate(district_count=Count("registrationdistrict"))
        if search:
            queryset = queryset.filter(name__icontains=search)
        pagination = _paginate(self.request, queryset.order_by("name", "state_id"))
        rows = [{
            "name": item.name,
            "districts": _format_number(item.district_count),
            "url": reverse("web:super_registration_state_edit", kwargs={"pk": item.pk}),
            "edit_url": reverse("web:super_registration_state_edit", kwargs={"pk": item.pk}),
            "delete_url": reverse("web:super_registration_state_delete", kwargs={"pk": item.pk}),
        } for item in pagination["page_obj"].object_list]
        context.update(_list_context(
            self.request, pagination, rows,
            [{"key": "name", "label": "State"}, {"key": "districts", "label": "Districts"}],
            reverse("web:super_registration_states"), _filter_fields(self.request, search_label="Search states", search_placeholder="State name"),
            page_actions=[{"label": "Add state", "url": reverse("web:super_registration_state_add"), "icon": "plus", "tone": "primary"}],
            empty_title="No registration states found", empty_description="This master is empty; public registration location AJAX is unchanged.",
            summary_cards=[{"label": "States", "value": _format_number(pagination["count"]), "icon": "map", "tone": "blue"}],
            table_title="Registration state master", table_description="Counts are based on the existing RegistrationDistrict relationship.",
        ))
        return context


class SuperRegistrationDistrictsView(_LocationListMixin, TemplateView):
    template_name = "web/super_dashboard/locations/districts.html"
    page_title = "Registration Districts"
    page_description = "Review districts and their linked panchayat records without changing public location behavior."

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        search = (self.request.GET.get("q") or "").strip()
        state = (self.request.GET.get("state") or "").strip()
        queryset = RegistrationDistrict.objects.select_related("state").annotate(panchayat_count=Count("registrationpanchayat"))
        if search:
            queryset = queryset.filter(Q(district_name__icontains=search) | Q(state__name__icontains=search))
        if state:
            queryset = queryset.filter(state_id=state)
        pagination = _paginate(self.request, queryset.order_by("state__name", "district_name", "district_id"))
        rows = [{
            "name": item.district_name,
            "state": item.state.name if item.state else "—",
            "panchayats": _format_number(item.panchayat_count),
            "url": reverse("web:super_registration_district_edit", kwargs={"pk": item.pk}),
            "edit_url": reverse("web:super_registration_district_edit", kwargs={"pk": item.pk}),
            "delete_url": reverse("web:super_registration_district_delete", kwargs={"pk": item.pk}),
        } for item in pagination["page_obj"].object_list]
        states = [(str(item.pk), item.name) for item in RegistrationState.objects.order_by("name")]
        context.update(_list_context(
            self.request, pagination, rows,
            [{"key": "name", "label": "District"}, {"key": "state", "label": "State"}, {"key": "panchayats", "label": "Panchayats"}],
            reverse("web:super_registration_districts"), _filter_fields(self.request, search_label="Search districts", search_placeholder="District or state", extra=[_select("state", "State", state, _options(states))]),
            page_actions=[{"label": "Add district", "url": reverse("web:super_registration_district_add"), "icon": "plus", "tone": "primary"}],
            empty_title="No registration districts found", empty_description="Add a district or select another state.",
            summary_cards=[{"label": "Districts", "value": _format_number(pagination["count"]), "icon": "map-pin", "tone": "blue"}],
            table_title="Registration district master", table_description="Each district remains linked to its existing registration state.",
        ))
        return context


class SuperRegistrationPanchayatsView(_LocationListMixin, TemplateView):
    template_name = "web/super_dashboard/locations/panchayats.html"
    page_title = "Registration Panchayats"
    page_description = "Manage panchayat, municipality and corporation names used by the registration wizard."

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        search = (self.request.GET.get("q") or "").strip()
        state = (self.request.GET.get("state") or "").strip()
        district = (self.request.GET.get("district") or "").strip()
        queryset = RegistrationPanchayat.objects.select_related("state", "district")
        if search:
            queryset = queryset.filter(Q(name__icontains=search) | Q(district__district_name__icontains=search) | Q(state__name__icontains=search))
        if state:
            queryset = queryset.filter(state_id=state)
        if district:
            queryset = queryset.filter(district_id=district)
        pagination = _paginate(self.request, queryset.order_by("state__name", "district__district_name", "name", "panchayat_id"))
        rows = [{
            "name": item.name,
            "local_body": item.get_local_body_display(),
            "state": item.state.name if item.state else "—",
            "district": item.district.district_name if item.district else "—",
            "url": reverse("web:super_registration_panchayat_edit", kwargs={"pk": item.pk}),
            "edit_url": reverse("web:super_registration_panchayat_edit", kwargs={"pk": item.pk}),
            "delete_url": reverse("web:super_registration_panchayat_delete", kwargs={"pk": item.pk}),
        } for item in pagination["page_obj"].object_list]
        states = [(str(item.pk), item.name) for item in RegistrationState.objects.order_by("name")]
        districts = [(str(item.pk), f"{item.state.name} · {item.district_name}") for item in RegistrationDistrict.objects.select_related("state").order_by("state__name", "district_name")]
        context.update(_list_context(
            self.request, pagination, rows,
            [{"key": "name", "label": "Panchayat / local body"}, {"key": "local_body", "label": "Type"}, {"key": "state", "label": "State"}, {"key": "district", "label": "District"}],
            reverse("web:super_registration_panchayats"), _filter_fields(self.request, search_label="Search panchayats", search_placeholder="Name, district or state", extra=[_select("state", "State", state, _options(states)), _select("district", "District", district, _options(districts))]),
            page_actions=[{"label": "Add panchayat", "url": reverse("web:super_registration_panchayat_add"), "icon": "plus", "tone": "primary"}],
            empty_title="No registration panchayats found", empty_description="Add a panchayat or change the state/district filters.",
            summary_cards=[{"label": "Panchayats", "value": _format_number(pagination["count"]), "icon": "map-pinned", "tone": "blue"}],
            table_title="Registration panchayat master", table_description="The existing public State → District → Panchayat AJAX flow remains untouched.",
        ))
        return context


class SuperRegistrationStateFormView(_ModelFormPage):
    template_name = "web/super_dashboard/forms/registration_state.html"
    model = RegistrationState
    form_class = RegistrationStateForm
    list_url_name = "web:super_registration_states"
    page_title = "Registration state"
    page_description = "Add or edit a state in the existing registration location master."
    form_title = "Registration state"
    active_nav = "locations"


class SuperRegistrationStateDeleteView(_LocationListMixin, TemplateView):
    def post(self, request, pk, *args, **kwargs):
        state = get_object_or_404(RegistrationState, pk=pk)
        has_children = RegistrationDistrict.objects.filter(state=state).exists() or RegistrationPanchayat.objects.filter(state=state).exists()
        has_candidates = _registration_has_value("state", state.name) or TemporaryUser.objects.filter(state__iexact=state.name).exists()
        if has_children or has_candidates:
            messages.error(request, "This state has linked districts, panchayats or candidate references and cannot be deleted.")
        else:
            state.delete()
            messages.success(request, "The registration state was deleted.")
        return redirect("web:super_registration_states")


class SuperRegistrationDistrictFormView(_ModelFormPage):
    template_name = "web/super_dashboard/forms/registration_district.html"
    model = RegistrationDistrict
    form_class = RegistrationDistrictForm
    list_url_name = "web:super_registration_districts"
    page_title = "Registration district"
    page_description = "Add or edit a district while preserving the existing state relationship."
    form_title = "Registration district"
    active_nav = "locations"


class SuperRegistrationDistrictDeleteView(_LocationListMixin, TemplateView):
    def post(self, request, pk, *args, **kwargs):
        district = get_object_or_404(RegistrationDistrict, pk=pk)
        has_children = RegistrationPanchayat.objects.filter(district=district).exists()
        has_candidates = _registration_has_value("district", district.district_name) or TemporaryUser.objects.filter(district__iexact=district.district_name).exists()
        if has_children or has_candidates:
            messages.error(request, "This district has linked panchayats or candidate references and cannot be deleted.")
        else:
            district.delete()
            messages.success(request, "The registration district was deleted.")
        return redirect("web:super_registration_districts")


class SuperRegistrationPanchayatFormView(_ModelFormPage):
    template_name = "web/super_dashboard/forms/registration_panchayat.html"
    model = RegistrationPanchayat
    form_class = RegistrationPanchayatForm
    list_url_name = "web:super_registration_panchayats"
    page_title = "Registration panchayat"
    page_description = "Add or edit a panchayat, municipality or corporation master record."
    form_title = "Registration panchayat"
    active_nav = "locations"


class SuperRegistrationPanchayatDeleteView(_LocationListMixin, TemplateView):
    def post(self, request, pk, *args, **kwargs):
        panchayat = get_object_or_404(RegistrationPanchayat, pk=pk)
        has_candidates = UserRegistration.objects.filter(panchayat__iexact=panchayat.name).exists() or TemporaryUser.objects.filter(panchayat__iexact=panchayat.name).exists()
        if has_candidates:
            messages.error(request, "This panchayat has candidate references and cannot be deleted.")
        else:
            panchayat.delete()
            messages.success(request, "The registration panchayat was deleted.")
        return redirect("web:super_registration_panchayats")
