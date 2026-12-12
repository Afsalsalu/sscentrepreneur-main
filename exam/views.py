# Django imports for views, request handling, and authentication
import json
import logging
import math
import re
import random
import string
import uuid
from datetime import date, timedelta

import pdfkit
# Third-party imports for payment integration and email handling
import razorpay
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
# from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, OperationalError, transaction
# from easy_pdf.views import PDFView
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from sib_api_v3_sdk import ApiClient, Configuration
from sib_api_v3_sdk.api import transactional_emails_api
from sib_api_v3_sdk.models import SendSmtpEmail
from sib_api_v3_sdk.rest import ApiException


from .models.user_registration import MainExamRegistration
from .main_exam_passwords import hash_main_exam_password, verify_main_exam_password
from web.credential_tracking import record_event, track_and_send
from web.models import UserCredentialEvent
from .local_accounts import (
    LocalCentreUserAccountError,
    ensure_centre_user_account_for_pass,
)

# Custom imports for user forms and email utilities
from web.forms import CentreUserForm
from web.models import CentreUserAccount
from integrations.services import sync_qualified_user

from .constants import PaymentStatus
# Django imports for models, forms, and utility functions
from .forms import UserRegistrationForm
from .models import (ExamCategory, MainExamExemption, MainExamOption, MainExamProgress,
                     MainExamQuestion, Option, Payment, Question,
                     TecExamProgress, UserRegistration,RegistrationState,RegistrationDistrict,RegistrationPanchayat)





logger = logging.getLogger(__name__)


def _get_brevo_transactional_emails_api():
    """Build a Brevo client from settings without breaking application flows."""
    api_key = settings.BREVO_API_KEY.strip()
    if not api_key:
        logger.warning("Brevo email skipped: BREVO_API_KEY is not configured.")
        return None

    configuration = Configuration()
    configuration.api_key.update({"api-key": api_key})
    return transactional_emails_api.TransactionalEmailsApi(ApiClient(configuration))


def _brevo_error_code_from_exception(exc):
    """Return a bounded, log-safe Brevo error code without exposing response data."""
    response_body = getattr(exc, "body", None)
    if not response_body:
        return "unavailable"

    try:
        if isinstance(response_body, (bytes, bytearray)):
            response_body = response_body.decode("utf-8")
        payload = (
            json.loads(response_body)
            if isinstance(response_body, str)
            else response_body
        )
    except (TypeError, UnicodeDecodeError, ValueError):
        return "unavailable"

    if not isinstance(payload, dict):
        return "unavailable"

    raw_code = payload.get("code")
    if not isinstance(raw_code, str) or not raw_code:
        return "unavailable"

    safe_code = re.sub(r"[^A-Za-z0-9_.-]", "_", raw_code).strip("_.-")
    return safe_code[:64] or "unavailable"


class UserRegistrationMixin:
    """
    A mixin to handle user registration-specific data in class-based views.

    This mixin provides utility methods to retrieve the `UserRegistration`
    instance associated with the currently logged-in user and to filter querysets
    based on the user's registration details.
    """

    def get_user_registration(self):
        """
        Retrieve the `UserRegistration` instance for the currently logged-in user.

        Returns:
            UserRegistration: The `UserRegistration` instance associated with the current user.

        Raises:
            Http404: If the `UserRegistration` instance does not exist for the current user.
        """
        return get_object_or_404(TemporaryUser, user=self.request.user)

    def get_queryset(self):
        """
        Filter the queryset to include only objects related to the current user's registration.

        This method overrides the base `get_queryset` method to filter the queryset
        based on the current user's registration details. It ensures that only data
        pertinent to the user's registration is included in the queryset.

        Returns:
            QuerySet: A filtered queryset containing only objects related to the current user's registration.
        """
        qs = super().get_queryset()  # Call the parent class's get_queryset method.
        return qs.filter(
            user_registration=self.get_user_registration()
        )  # Filter the queryset.


# View to handle user registration
from django.shortcuts import render
from django.views import View
from .forms import UserRegistrationForm

from django.shortcuts import render
from .models import RegistrationState

from django.http import JsonResponse

import random
import string
from datetime import date
from django.shortcuts import render, redirect
from django.views import View
from django.http import JsonResponse
from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from razorpay import Client as RazorpayClient
from django.conf import settings


from .models.user_registration import TemporaryUser


from .models import UserRegistration, Payment, RegistrationState, RegistrationDistrict
from .forms import UserRegistrationForm
# from .utils import PaymentStatus  # Assuming PaymentStatus is defined elsewhere
# from sib_api_v3_sdk import ApiClient, Configuration, transactional_emails_api
from sib_api_v3_sdk.models import SendSmtpEmail
from sib_api_v3_sdk.rest import ApiException


from django.shortcuts import render
from django.views import View
from .models import RegistrationState, RegistrationDistrict
from .forms import UserRegistrationForm

from django.http import JsonResponse
from django.shortcuts import render
from django.views import View
from .models import RegistrationState, RegistrationDistrict
from .forms import UserRegistrationForm
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from datetime import date
from razorpay import Client
from django.conf import settings

from django.http import JsonResponse
from django.shortcuts import render
from django.views import View
from .models import RegistrationState, RegistrationDistrict
from .forms import UserRegistrationForm
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from datetime import date
from razorpay import Client
from django.conf import settings
from datetime import datetime


_REGISTRATION_VALUE_FIELDS = (
    "name",
    "email",
    "mobile",
    "another_name",
    "state",
    "district",
    "district_selected",
    "local_body",
    "panchayat",
    "ward_number",
    "gender",
    "aadhaar_number",
    "date_of_birth",
    "address",
    "latitude",
)


def _registration_template_context(
    request,
    *,
    form=None,
    error=None,
    states=None,
    districts=None,
    panchayats=None,
    selected_state=None,
):
    """Build the registration page context without exposing settings wholesale."""
    if states is None:
        states = RegistrationState.objects.all()
    if selected_state is None and request.method == "POST":
        selected_state = request.POST.get("state")
    if districts is None:
        districts = (
            RegistrationDistrict.objects.filter(state=selected_state)
            if selected_state
            else RegistrationDistrict.objects.all()
        )
    if panchayats is None:
        selected_district = request.POST.get("district") if request.method == "POST" else None
        panchayats = (
            RegistrationPanchayat.objects.filter(district=selected_district)
            if selected_district
            else RegistrationPanchayat.objects.all()
        )

    context = {
        "states": states,
        "districts": districts,
        "panchayats": panchayats,
        "selected_state": selected_state,
        "mapbox_access_token": settings.MAPBOX_ACCESS_TOKEN,
    }
    if form is not None:
        context["form"] = form
    if error is not None:
        context["error"] = error
    context["registration_values"] = {field: "" for field in _REGISTRATION_VALUE_FIELDS}
    if request.method == "POST":
        context["registration_values"] = {
            field: request.POST.get(field, "") for field in _REGISTRATION_VALUE_FIELDS
        }
    return context


class UserRegistrationView(View):
    def get(self, request):
        states = RegistrationState.objects.all()
        districts = RegistrationDistrict.objects.all()
        panchayats = RegistrationPanchayat.objects.all()
        form = UserRegistrationForm()
        selected_state = None  # Initially, no state is selected

        return render(
            request,
            "web/exam/register.html",
            _registration_template_context(
                request,
                form=form,
                states=states,
                districts=districts,
                panchayats=panchayats,
                selected_state=selected_state,
            ),
        )

    def post(self, request):
        states = RegistrationState.objects.all()
        selected_state = request.POST.get('state')
        districts = RegistrationDistrict.objects.filter(state=selected_state) if selected_state else []
        form = UserRegistrationForm(request.POST, request.FILES)





        # new commmented.....///////

        # if form.is_valid():
        #     form_data = form.cleaned_data
        #     mobile = form_data.get("mobile")
        #     photo = request.FILES.get("photo")
        #     if photo:
        #         photo_path = default_storage.save(
        #             f"photos/{photo.name}", ContentFile(photo.read())
        #         )
        #         form_data["photo"] = photo_path

        #     for key, value in form_data.items():
        #         if isinstance(value, (datetime, date)):
        #             form_data[key] = value.strftime('%Y-%m-%d')

        #     request.session['user_data'] = form_data





            # never commented //////

            # client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
            # amount = 100

            # try:
            #     # Create the Razorpay order
            #     order = client.order.create({
            #         'amount': amount,
            #         'currency': 'INR',
            #         'payment_capture': 1  # 1 means automatic capture
            #     })

            #     # Extract the Razorpay order ID
            #     razorpay_order_id = order['id']

            #     # Save the order ID to session for later verification
            #     request.session['razorpay_order_id'] = razorpay_order_id


            # here.............//////









            # new commented.../////


        #     return render(
        #     request,
        #     "web/exam/cnfm_pymt-btn.html",  # Render confirmation page with payment details
        #     {
        #         "mobile": mobile,
        #         "razorpay_key_id": settings.RAZORPAY_KEY_ID,
        #         "amount": 100,  # Amount can be dynamic if needed
        #     }
        # )
        # else:
        return render(
            request,
            "web/exam/register.html",
            _registration_template_context(
                request,
                form=form,
                states=states,
                districts=districts,
                selected_state=selected_state,
            ),
        )



        # here ......///////////


def get_districts(request):
        state_id = request.GET.get('state_id') 
        print(state_id)
        if state_id:
            # Ensure the state_id exists in the database and fetch related districts
            districts = RegistrationDistrict.objects.filter(state=state_id)
            district_list = [
                {"id": district.district_id, "district_name": district.district_name}  # Use correct field names
                for district in districts
            ]
            return JsonResponse(district_list, safe=False)
        return JsonResponse([], safe=False)



def get_panchayats(request):
    district_id = request.GET.get('district_id')  
    local_body = request.GET.get('local_body')

    if district_id and district_id != "undefined":
        try:
            district_id = int(district_id)
            # Update the filter to also consider local_body if it exists
            panchayats = RegistrationPanchayat.objects.filter(district=district_id)

            if local_body:  # Filter based on local_body if it is provided
                panchayats = panchayats.filter(local_body=local_body)

            # Prepare the response data
            panchayat_data = [{
                'id': panchayat.panchayat_id,
                'name': panchayat.name
            } for panchayat in panchayats]

            return JsonResponse(panchayat_data, safe=False)
        except ValueError:
            return JsonResponse({'error': 'Invalid district ID'}, status=400)
    return JsonResponse({'error': 'District ID not provided'}, status=400)
        
    


# class PaymentCallbackView(View):
@csrf_exempt
def payment_callback(request, user_id):
    if request.method == "POST":
        data = json.loads(request.body)
        client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_SECRET_KEY))
        
        try:
            # Verify Razorpay payment signature
            client.utility.verify_payment_signature({
                'razorpay_order_id': data['razorpay_order_id'],
                'razorpay_payment_id': data['razorpay_payment_id'],
                'razorpay_signature': data['razorpay_signature']
            })
            
            # Payment is verified successfully
            razorpay_order_id = data['razorpay_order_id']
            payment_id = data['razorpay_payment_id']
            signature = data['razorpay_signature']

            # Get form data from session
            form_data = request.session.get("form_data")
            if not form_data:
                print("Session data not found.")
                return JsonResponse({"success": False, "message": "Session expired. Please try again."})

            # Prepare user registration data
            user_registration = get_object_or_404(TemporaryUser, id=user_id)
            username = generate_unique_username(user_registration.id)
            password = user_registration.mobile

            try:
                # Create user and save registration details
                User = get_user_model()
                user = User.objects.create_user(username=username, password=password, email=user_registration.email)

                # Record successful payment
                # Payment.objects.create(
                #     user_registration=user_registration,
                #     amount=100,
                #     provider_order_id=razorpay_order_id,
                #     status=PaymentStatus.SUCCESS,
                #     payment_id=payment_id,
                #     signature_id=signature,
                # )

                # Clear session data
                request.session.pop("form_data", None)
                request.session.pop("razorpay_order_id", None)

                # Send welcome email
                send_welcome_email(user_registration)
                return JsonResponse({"success": True})

            except IntegrityError as e:
                print("Integrity error:", e)
                return JsonResponse({"success": False, "message": "Registration failed. Please try again."})

        except razorpay.errors.SignatureVerificationError as e:
            print("Signature verification failed:", e)
            return JsonResponse({"success": False, "message": "Payment verification failed."})
        
        except Exception as e:
            print("Unexpected error:", e)
            # try:
            #     # Update payment status to failure
            #     payment = Payment.objects.get(provider_order_id=data['razorpay_order_id'])
            #     payment.status = PaymentStatus.FAILURE
            #     payment.save()
            # except Payment.DoesNotExist:
            #     print("Payment record not found.")
            # return JsonResponse({"success": False, "message": "Payment processing failed."})
    else:
        return JsonResponse({"success": False, "message": "Invalid request method."})


def generate_unique_username(base_username):
    prefix = "000000500"
    base_username = f"{prefix}{base_username}"
    # User = get_user_model()
    username = base_username
    while User.objects.filter(username=username).exists():
        suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
        username = f"{base_username}{suffix}"
    return username


def send_welcome_email(user_registration):
    subject = "Welcome to the Samatwa Service Centre E-Governance LTD"
    html_content = (
        f"<p>Thank you for registering. Your account has been created successfully.</p>"
        f"<p><strong>Centre ID:</strong> {user_registration.id}</p>"
        f"<p><strong>Username:</strong> {user_registration.user.username}</p>"
        f"<p><strong>Password:</strong> {user_registration.mobile}</p>"
        f"<p>We recommend you change your password after logging in.</p>"
        f"<p>For more information, visit our website: <a href='https://sscegov.com'>https://sscegov.com</a></p>"
        f"<p>Best regards,<br>The SSC Team</p>"
    )

    api_instance = _get_brevo_transactional_emails_api()
    if api_instance is None:
        return

    email_data = SendSmtpEmail(
        to=[{"email": user_registration.email}],
        subject=subject,
        html_content=html_content,
        sender={
            "name": "Samatwa Service Centre",
            "email": "samatwaservicecenter.gov.in@gmail.com",
        },
    )

    try:
        api_instance.send_transac_email(email_data)
    except ApiException as e:
        print("Exception when sending email:", e)

# def login_view(request):
#     if request.method == "POST":
#         username = request.POST.get("username")
#         password = request.POST.get("password")

#         print(f"Trying to authenticate: {username}, {password}")

#         user = authenticate(request, username=username, password=password)

#         if user is not None:
#             print(f"Authenticated successfully: {user.username}")
#             login(request, user)
#             return redirect("exam:dashboard")
#         else:
#             print("Authentication failed!")
#             messages.error(request, "Invalid username or password")

#     return render(request, "web/exam/userlogin.html")


def login_view(request):
    if request.method == "POST":
        username = request.POST.get("username")
        password = request.POST.get("password")

        print(f"Trying to authenticate: {username}, {password}")

        user = authenticate(request, username=username, password=password)

        if user is not None:
            print(f"Authenticated successfully: {user.username}")
            login(request, user)
            return redirect("exam:dashboard")
        else:
            print("Authentication failed!")
            messages.error(request, "Invalid username or password")
    else:
        response = render(request, "web/exam/userlogin.html")
        for cookies in request.COOKIES:
            response.delete_cookie(cookies)
        return response

    return render(request, "web/exam/userlogin.html")


def logout_view(request):
        response = render(request, "web/exam/userlogin.html")
        for cookies in request.COOKIES:
            response.delete_cookie(cookies)
        return response 

from django.contrib.auth.decorators import login_required


def _main_exam_active_attempt(request, progress):
    """Return the active attempt, if the current model/flow has one."""
    model_field_names = {field.name for field in MainExamProgress._meta.fields}
    if "is_active" in model_field_names:
        active_attempt = (
            MainExamProgress.objects.filter(user=request.user, is_active=True)
            .order_by("-attempt_number", "-id")
            .first()
        )
        if active_attempt is not None:
            return active_attempt

    in_progress = next(
        (entry for entry in progress if entry.status == "In Progress"), None
    )
    return in_progress


def _main_exam_dashboard_summary(request, progress, eligible_to_start):
    """Build one current Main Exam status from the candidate's result data."""
    passed_attempt = next(
        (entry for entry in progress if entry.status == "Passed"), None
    )
    completed_attempts = [
        entry
        for entry in progress
        if entry.status == "Passed" or entry.status.startswith("Failed")
    ]
    active_attempt = _main_exam_active_attempt(request, progress)
    attempts_used = max(
        (entry.attempt_number for entry in progress if entry.attempt_number),
        default=0,
    )
    attempts_remaining = max(MAIN_EXAM_MAX_ATTEMPTS - attempts_used, 0)

    if passed_attempt is not None:
        status = "Passed"
    elif active_attempt is not None:
        status = "In progress"
    elif completed_attempts:
        status = (
            "Failed · No attempts remaining"
            if attempts_remaining == 0
            else f"Failed · {attempts_remaining} attempts remaining"
        )
    elif eligible_to_start:
        status = "Eligible to start"
    else:
        status = "Not eligible"

    return {
        "status": status,
        "passed": passed_attempt is not None,
        "active": active_attempt is not None and passed_attempt is None,
        "attempts_used": attempts_used,
        "attempts_remaining": attempts_remaining,
        "retry_allowed": (
            passed_attempt is None
            and active_attempt is None
            and attempts_used < MAIN_EXAM_MAX_ATTEMPTS
            and bool(completed_attempts)
        ),
        "start_allowed": (
            passed_attempt is None
            and active_attempt is None
            and not progress
            and eligible_to_start
        ),
    }


@login_required(login_url='exam:entrepreneur_userlogin')
def admin_dashboard(request):
    user = request.user
    profile = TemporaryUser.objects.filter(user=user).first()

    if not profile:
        return redirect("exam:entrepreneur_userlogin")

    progress = list(
        MainExamProgress.objects.filter(user=user).order_by("-attempt_number", "-id")
    )
    tec_progress = list(TecExamProgress.objects.filter(user=profile))
    passed_tec_count = sum(1 for entry in tec_progress if entry.status == "Passed")
    tec_certificate_status = passed_tec_count >= 5
    tec_status = (
        "Passed"
        if tec_certificate_status
        else "In progress"
        if any(entry.status == "Open" for entry in tec_progress)
        else "Eligible to start"
    )
    main_exam_summary = _main_exam_dashboard_summary(
        request,
        progress,
        eligible_to_start=tec_certificate_status,
    )
    try:
        exemption = MainExamExemption.objects.filter(
            candidate=profile, status=MainExamExemption.STATUS_APPROVED
        ).first()
    except OperationalError:
        exemption = None

    if exemption:
        main_exam_summary = {
            **main_exam_summary,
            "status": "Main Exam Exempted · Centre Approved",
            "passed": False,
            "active": False,
            "retry_allowed": False,
            "start_allowed": False,
        }

    # Default value for payment_button
    payment_button = None  

    # Determine the certificate status
    if main_exam_summary["passed"]:
        if profile.certificate_paid:
            certificate_status = "Certificate payment successful. Download your certificate anytime."
        else:
            certificate_status = "Congratulations! You have passed the exam. Please complete your details to pay for the certificate."
            payment_button = True
    elif main_exam_summary["active"]:
        certificate_status = "Your main exam is in progress. Continue the exam to submit it."
    elif not progress:
        certificate_status = "Exam not attempted. Please complete the assessment and take the exam."
    else:
        certificate_status = main_exam_summary["status"]

    if not profile.certificate_paid:  
        client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
        payment_data = {
            "amount": 100,  # Amount in paise (?500)
            "currency": "INR",
            "receipt": f"order_rcpt_{user.id}",
            "payment_capture": "1"
        }
        order = client.order.create(data=payment_data)
        order_id = order["id"]
    else:
        order_id = None

    context = {
        "profile": profile,
        "progress": progress,
        "certificate_status": certificate_status,
        "tec_certificate_status": tec_certificate_status,
        "payment_button": payment_button,
        "razorpay_key_id": settings.RAZORPAY_KEY_ID,
        "razorpay_order_id": order_id,
        "amount": 100,
        "active_attempt": _main_exam_active_attempt(request, progress),
        "retry_exam": main_exam_summary["retry_allowed"],
        "attempts_used": main_exam_summary["attempts_used"],
        "max_attempts": MAIN_EXAM_MAX_ATTEMPTS,
        "tec_status": tec_status,
        "main_exam_status": main_exam_summary["status"],
        "main_exam_passed": main_exam_summary["passed"],
        "main_exam_active": main_exam_summary["active"],
        "main_exam_attempts_used": main_exam_summary["attempts_used"],
        "main_exam_attempts_remaining": main_exam_summary["attempts_remaining"],
        "main_exam_retry_allowed": main_exam_summary["retry_allowed"],
        "main_exam_start_allowed": main_exam_summary["start_allowed"],
        "main_exam_exempted": bool(exemption),
        "exemption_centre_account_status": exemption.get_centre_account_status_display() if exemption else "",
        "exemption_sync_status": exemption.get_sync_status_display() if exemption else "",
        "exemption_email_status": exemption.get_email_status_display() if exemption else "",
    }

    return render(request, "web/exam/dashboard.html", context)

# @login_required
def learning(request):
    # Retrieve all exam categories
    questions = ExamCategory.objects.all()
    user = request.user
    profile = TemporaryUser.objects.get(user=user)

    # Render the learning page with the exam categories
    return render(request, "web/exam/learning.html", {"questions": questions, 'profile': profile})


# @login_required
def assessments(request):
    user = request.user
    user_registration = get_object_or_404(TemporaryUser, user=user)
    profile = TemporaryUser.objects.get(user=user)

    # Retrieve all exam categories
    exams = ExamCategory.objects.all()

    # Fetch progress data for the current user
    progress_data = TecExamProgress.objects.filter(
        user=user_registration
    ).select_related("exam_category")

    # Convert progress data into a dictionary for easy access
    progress_dict = {p.exam_category.id: p for p in progress_data}

    # Prepare a list to store progress information
    progress_list = []

    all_exams_passed = True  

    for index, exam in enumerate(exams):
        exam_progress = progress_dict.get(exam.id)
        total_questions = Question.objects.filter(exam_category=exam).count()
        correct_answers = exam_progress.correct_answers if exam_progress else None

        # Determine the status of the current exam
        if index == 0:
            # First exam's status is determined based on its progress
            if exam_progress:
                status = (
                    exam_progress.status.capitalize()
                    if exam_progress.status
                    else "Open"
                )
            else:
                status = (
                    "Open"  # Assuming we want the first exam open if no progress exists
                )
        else:
            # Check the status of the previous exam
            previous_exam = exams[index - 1]
            previous_progress = progress_dict.get(previous_exam.id)

            if previous_progress and previous_progress.status == "Passed":  
                status = (
                    "Open" if not exam_progress else exam_progress.status.capitalize()
                )
            elif previous_progress and previous_progress.status == "Failed":  
                status = (
                    "Open" if not exam_progress else exam_progress.status.capitalize()
                )
            else:
                status = "Locked"
                all_exams_passed = (
                    False  # Mark as False if any exam is locked or not passed
                )


        progress_list.append(
            {
                "exam_name": exam.name,
                "total_questions": total_questions,
                "correct_answers": correct_answers,
                "status": status,
                "exam_id": exam.id,
            }
        )


    current_user = TemporaryUser.objects.get(user=request.user)
    lists = TecExamProgress.objects.filter(user=current_user, status='Passed')
    length = len(lists)
    if length >= 5:
        all_exams_passed =True
        auth_email = request.user.email
        auth_username = request.user.username
        auth_user = User.objects.get(email=auth_email, username=auth_username)
        try:
            new_username = generate_tec_username(current_user.user.username)
            try:
                existing_user = MainExamRegistration.objects.filter(username=new_username)
                messages.warning(request, 'user is already existing.......')
            except MainExamRegistration.DoesNotExist:
                existing_user = None
            if not existing_user:
                already = MainExamRegistration.objects.filter(user=auth_user).first()
                if already is not None:
                    # Credentials were issued earlier: just make sure the
                    # tracking row exists. No new record, no new email.
                    record_event(
                        UserCredentialEvent.EVENT_TEC_PASSED,
                        temp_user=current_user, user=auth_user, username=already.username,
                        source="tec_pass_existing", tec_registration=already,
                        email_status=UserCredentialEvent.EMAIL_UNKNOWN,
                    )
                else:
                    new_user = MainExamRegistration.objects.create(user=auth_user, 
                                                username = new_username, 
                                                password = hash_main_exam_password(current_user.mobile), 
                                                mobile = current_user.mobile)
                    new_user.save()
                    track_and_send(
                        UserCredentialEvent.EVENT_TEC_PASSED,
                        temp_user=current_user, user=auth_user, username=new_username,
                        source="tec_pass", tec_registration=new_user,
                    )
                    return redirect('exam:dashboard')
        except Exception as e:
            messages.error(request, f'error{e}')
    return render(
        request,
        "web/exam/assessments.html",
        {
            "progress_data": progress_list,
            "all_exams_passed": all_exams_passed,
            'profile': profile
        },
    )


# @login_required
def take_exam(request, exam_id):
    exam_category = get_object_or_404(ExamCategory, id=exam_id)
    user = request.user
    user_registration = get_object_or_404(TemporaryUser, user=user)

    # Get or create a progress record for this user and exam category
    progress, created = TecExamProgress.objects.get_or_create(
        user=user_registration, exam_category=exam_category
    )

    if request.method == "GET":
        if "selected_question_ids" not in request.session:
            request.session["selected_question_ids"] = list(
            Question.objects.filter(exam_category=exam_category)
            .order_by('?')[:10]
            .values_list('id', flat=True)
            )
            request.session.modified = True
        questions = Question.objects.filter(id__in=request.session["selected_question_ids"])

    if request.method == "POST":
        questions = Question.objects.filter(id__in=request.session.get("selected_question_ids", []))

        user_answers = {}
        correct_count = 0

        for question in questions:
            answer_id = request.POST.get(f"question_{question.id}")
            if answer_id:
                user_answers[question.id] = answer_id
                if Option.objects.filter(id=answer_id, question=question, is_correct=True).exists():
                    correct_count += 1

        # Clear the session data after submission
        del request.session["selected_question_ids"]

        score = correct_count
        update_user_progress(user, exam_category, score)
        return redirect("exam:assessments")

    context = {
        "exam_category": exam_category,
        "questions": questions,
        "progress": progress,
    }
    return render(request, "web/exam/exam/take_exam.html", context)


def update_user_progress(user, exam_category, score):
    """
    Update user's progress for the exam category based on score.
    """
    user_registration = get_object_or_404(TemporaryUser, user=user)
    user_progress, created = TecExamProgress.objects.get_or_create(
        user=user_registration, exam_category=exam_category
    )

    # Passing mark is 5 correct answers
    user_progress.score = score
    user_progress.status = "Passed" if score >= 5 else "Failed"
    user_progress.correct_answers = score  
    user_progress.save()

    
    current_user = TemporaryUser.objects.get(user=user)
    lists = TecExamProgress.objects.filter(user=current_user, status='Passed')
    length = len(lists)
    if length >= 5:
        all_exams_passed =True
        auth_email = user.email
        auth_username = user.username
        auth_user = User.objects.get(email=auth_email, username=auth_username)
        try:
            new_username = generate_tec_username(current_user.user.username)
            try:
                existing_user = MainExamRegistration.objects.filter(username=new_username)
                print('user is already existing.......')
            except MainExamRegistration.DoesNotExist:
                existing_user = None
            if not existing_user:
                already = MainExamRegistration.objects.filter(user=auth_user).first()
                if already is not None:
                    # Credentials were issued earlier: just make sure the
                    # tracking row exists. No new record, no new email.
                    record_event(
                        UserCredentialEvent.EVENT_TEC_PASSED,
                        temp_user=current_user, user=auth_user, username=already.username,
                        source="tec_pass_existing", tec_registration=already,
                        email_status=UserCredentialEvent.EMAIL_UNKNOWN,
                    )
                else:
                    new_user = MainExamRegistration.objects.create(user=auth_user, 
                                                username = new_username, 
                                                password = hash_main_exam_password(current_user.mobile), 
                                                mobile = current_user.mobile)
                    new_user.save()
                    track_and_send(
                        UserCredentialEvent.EVENT_TEC_PASSED,
                        temp_user=current_user, user=auth_user, username=new_username,
                        source="tec_pass", tec_registration=new_user,
                    )
                    return redirect('exam:dashboard')
        except Exception as e:
            print(f'error{e}')

def calculate_score(questions, user_answers):
    """
    Calculate the number of correct answers based on user responses.
    """
    correct_answers = 0
    for question in questions:
        if question.id in user_answers:
            selected_option_id = user_answers[question.id]
            if Option.objects.filter(
                id=selected_option_id, question=question, is_correct=True
            ).exists():
                correct_answers += 1
    return correct_answers  # Return the count of correct answers


from web.models import CentreUserAccount

MAIN_EXAM_DURATION_SECONDS = 3600
MAIN_EXAM_MAX_ATTEMPTS = 3
MAIN_EXAM_MAX_WARNINGS = 3
MAIN_EXAM_PASSING_PERCENTAGE = 50


def _attempt_question_ids(attempt):
    return [int(value) for value in (attempt.assigned_question_ids or [])]


def _attempt_data(attempt):
    return {
        "attempt_id": str(attempt.attempt_id),
        "warning_count": attempt.warning_count,
        "warning_reasons": list(attempt.warning_reasons or []),
        "deadline_at": attempt.deadline_at.isoformat() if attempt.deadline_at else "",
        "attempt_number": attempt.attempt_number,
        "status": attempt.status,
    }


def _request_attempt_id(request):
    value = request.POST.get("attempt_id") or request.GET.get("attempt_id")
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


def _create_main_exam_attempt(user, question_ids=None):
    user_model = get_user_model()
    with transaction.atomic():
        locked_user = user_model.objects.select_for_update().get(pk=user.pk)
        if MainExamProgress.objects.filter(user=locked_user, status="Passed").exists():
            return None

        active = (
            MainExamProgress.objects.select_for_update()
            .filter(user=locked_user, is_active=True)
            .order_by("-attempt_number", "-id")
            .first()
        )
        if active:
            return active

        last_attempt = (
            MainExamProgress.objects.filter(user=locked_user)
            .order_by("-attempt_number", "-id")
            .first()
        )
        attempt_number = (last_attempt.attempt_number + 1) if last_attempt else 1
        if attempt_number > MAIN_EXAM_MAX_ATTEMPTS:
            return None

        available_ids = list(MainExamQuestion.objects.values_list("pk", flat=True))
        requested_ids = []
        for value in question_ids or []:
            try:
                value = int(value)
            except (TypeError, ValueError):
                continue
            if value in available_ids and value not in requested_ids:
                requested_ids.append(value)
        if not requested_ids:
            requested_ids = random.sample(
                available_ids, min(50, len(available_ids))
            )
        if not requested_ids:
            return None

        now = timezone.now()
        return MainExamProgress.objects.create(
            user=locked_user,
            status="In Progress",
            attempt_number=attempt_number,
            total_questions=len(requested_ids),
            assigned_question_ids=requested_ids,
            deadline_at=now + timedelta(seconds=MAIN_EXAM_DURATION_SECONDS),
            is_active=True,
        )


def _get_or_create_main_exam_attempt(request):
    attempt_id = _request_attempt_id(request)
    if attempt_id:
        attempt = MainExamProgress.objects.filter(
            user=request.user, attempt_id=attempt_id
        ).first()
        if attempt and attempt.is_active:
            return attempt

    active = (
        MainExamProgress.objects.filter(user=request.user, is_active=True)
        .order_by("-attempt_number", "-id")
        .first()
    )
    if active:
        return active

    return _create_main_exam_attempt(
        request.user, request.session.get("exam_questions", [])
    )


def _grade_main_exam_attempt(attempt, submitted_answers):
    question_ids = _attempt_question_ids(attempt)
    questions = list(
        MainExamQuestion.objects.filter(pk__in=question_ids)
        .prefetch_related("options")
        .order_by("pk")
    )
    correct_answers = 0
    for question in questions:
        selected_option_id = submitted_answers.get(f"question_{question.pk}")
        if not selected_option_id:
            continue
        try:
            selected_option_id = int(selected_option_id)
        except (TypeError, ValueError):
            continue
        if MainExamOption.objects.filter(
            pk=selected_option_id, question=question, is_correct=True
        ).exists():
            correct_answers += 1
    return len(questions), correct_answers


def _complete_passed_main_exam(user, attempt):
    temp_user = None
    try:
        with transaction.atomic():
            locked_user = get_user_model().objects.select_for_update().get(pk=user.pk)
            temp_user = get_object_or_404(TemporaryUser, user=locked_user)
            temp_user.main_exam_passed = True
            temp_user.save(update_fields=["main_exam_passed"])

            main_reg = MainExamRegistration.objects.filter(user=locked_user).first()
            if main_reg is not None:
                main_reg.is_mail_send = True
                main_reg.is_passed = True
                main_reg.save(update_fields=["is_mail_send", "is_passed"])
            else:
                logger.warning(
                    "MainExamRegistration missing user_id=%s candidate_id=%s",
                    locked_user.pk,
                    temp_user.pk,
                )

            new_username = generate_main_username()
            locked_user.username = new_username
            locked_user.save(update_fields=["username"])
            centre_user = ensure_centre_user_account_for_pass(
                temp_user,
                locked_user,
                username=new_username,
            )

        track_and_send(
            UserCredentialEvent.EVENT_MAIN_EXAM_PASSED,
            temp_user=temp_user, user=locked_user, username=new_username,
            source="main_exam_pass",
        )
        sync_result = sync_qualified_user(temp_user)
        return {
            "account": centre_user,
            "sync_success": bool(getattr(sync_result, "success", False)),
            "error": None,
        }
    except Exception as exc:
        logger.error(
            "Exam pass local account flow failed user_id=%s candidate_id=%s error_type=%s",
            user.pk,
            getattr(temp_user, "pk", "unknown"),
            type(exc).__name__,
        )
        return {"account": None, "sync_success": False, "error": exc}


def _finalize_main_exam_attempt(user, attempt_id, submitted_answers, closed_reason):
    user_model = get_user_model()
    with transaction.atomic():
        locked_user = user_model.objects.select_for_update().get(pk=user.pk)
        attempt = (
            MainExamProgress.objects.select_for_update()
            .filter(user=locked_user, attempt_id=attempt_id)
            .first()
        )
        if attempt is None:
            return {"missing": True}
        if not attempt.is_active:
            return {
                "attempt": attempt,
                "finalized_now": False,
                "passed": attempt.status == "Passed",
                "score": (
                    (attempt.correct_answers / attempt.total_questions) * 100
                    if attempt.total_questions
                    else 0
                ),
                "correct_answers": attempt.correct_answers,
                "total_questions": attempt.total_questions,
            }

        total_questions, correct_answers = _grade_main_exam_attempt(
            attempt, submitted_answers
        )
        score = (correct_answers / total_questions) * 100 if total_questions else 0
        passed = score >= MAIN_EXAM_PASSING_PERCENTAGE
        now = timezone.now()
        if attempt.deadline_at and now >= attempt.deadline_at:
            closed_reason = "timeout"

        attempt.total_questions = total_questions
        attempt.correct_answers = correct_answers
        attempt.status = (
            "Passed" if passed else f"Failed Attempt {attempt.attempt_number}"
        )
        attempt.completed_at = now
        attempt.is_active = False
        attempt.closed_reason = closed_reason
        attempt.save(
            update_fields=[
                "total_questions",
                "correct_answers",
                "status",
                "completed_at",
                "is_active",
                "closed_reason",
            ]
        )
        result = {
            "attempt": attempt,
            "finalized_now": True,
            "passed": passed,
            "score": score,
            "correct_answers": correct_answers,
            "total_questions": total_questions,
        }

    if result["finalized_now"] and result["passed"]:
        result["pass_flow"] = _complete_passed_main_exam(user, result["attempt"])
    return result


def _repair_existing_passed_account(request):
    temp_user = None
    try:
        temp_user = get_object_or_404(TemporaryUser, user=request.user)
        with transaction.atomic():
            ensure_centre_user_account_for_pass(
                temp_user,
                request.user,
                username=request.user.username,
            )
    except LocalCentreUserAccountError as exc:
        logger.error(
            "Local CentreUserAccount repair failed user_id=%s candidate_id=%s error_type=%s",
            request.user.pk,
            getattr(temp_user, "pk", "unknown"),
            type(exc).__name__,
        )
        messages.error(
            request,
            "Your exam is already passed, but local centre access needs support review.",
        )
    except Exception as exc:
        logger.error(
            "Passed-exam local account repair failed user_id=%s error_type=%s",
            request.user.pk,
            type(exc).__name__,
        )
        messages.error(
            request,
            "Your exam is already passed, but local centre access needs support review.",
        )
    else:
        messages.info(request, "You have already passed the exam.")


def _main_exam_result_json(result):
    if result.get("missing"):
        return JsonResponse(
            {"success": False, "message": "The exam attempt is no longer available."},
            status=409,
        )
    attempt = result["attempt"]
    return JsonResponse(
        {
            "success": True,
            "score": result["score"],
            "pass_exam": result["passed"],
            "attempt_number": attempt.attempt_number,
            "warning_count": attempt.warning_count,
            "redirect_url": "/exam/dashboard/",
            "already_finalized": not result["finalized_now"],
            "closed_reason": attempt.closed_reason,
        }
    )


def main_exam(request):
    if not request.user.is_authenticated:
        return redirect("exam:entrepreneur_userlogin")

    passed_exists = MainExamProgress.objects.filter(
        user=request.user, status="Passed"
    ).exists()
    if passed_exists:
        if request.method == "POST":
            _repair_existing_passed_account(request)
        else:
            messages.info(request, "You have already passed the exam.")
        return redirect("exam:dashboard")

    candidate = TemporaryUser.objects.filter(user=request.user).first()
    if candidate and not DocumentValidation.objects.filter(
        user=candidate, status__in=DocumentValidation.VERIFIED_STATUSES
    ).exists():
        messages.info(request, "Complete document validation before entering the Main Exam.")
        return redirect("exam:document_validation")

    if request.method == "POST":
        attempt = _get_or_create_main_exam_attempt(request)
        if attempt is None:
            messages.error(request, "You have reached the maximum number of attempts.")
            return redirect("exam:dashboard")
        result = _finalize_main_exam_attempt(
            request.user, attempt.attempt_id, request.POST, "submitted"
        )
        if result.get("missing"):
            messages.error(request, "The exam attempt is no longer available.")
            return redirect("exam:dashboard")
        if result["passed"]:
            pass_flow = result.get("pass_flow", {})
            if pass_flow.get("error"):
                messages.error(
                    request,
                    "Exam passed, but local centre access could not be completed. Please contact support.",
                )
            elif pass_flow.get("sync_success"):
                messages.success(
                    request, "Final exam passed and centre access synchronized."
                )
            else:
                messages.warning(
                    request,
                    "Final exam passed. Centre access sync is queued for retry.",
                )
            return render(
                request,
                "web/exam/mainexam_congratulations.html",
                {"score": result["score"]},
            )
        remaining = MAIN_EXAM_MAX_ATTEMPTS - result["attempt"].attempt_number
        if remaining:
            messages.warning(
                request,
                f"You scored {result['score']:.2f}%. {remaining} attempts left.",
            )
        else:
            messages.error(
                request,
                f"You scored {result['score']:.2f}%. No attempts left.",
            )
        return redirect("exam:dashboard")

    attempt = _get_or_create_main_exam_attempt(request)
    if attempt is None:
        messages.error(request, "You have reached the maximum number of attempts.")
        return redirect("exam:dashboard")
    if attempt.deadline_at and timezone.now() >= attempt.deadline_at:
        _finalize_main_exam_attempt(
            request.user, attempt.attempt_id, request.POST, "timeout"
        )
        messages.error(request, "Your exam time has expired.")
        return redirect("exam:dashboard")

    questions = list(
        MainExamQuestion.objects.filter(pk__in=_attempt_question_ids(attempt))
        .prefetch_related("options")
        .order_by("pk")
    )
    request.session["exam_questions"] = _attempt_question_ids(attempt)
    request.session["main_exam_attempt_id"] = str(attempt.attempt_id)
    return render(
        request,
        "web/exam/main_exam.html",
        {
            "questions": questions,
            "attempt": attempt,
            "attempt_id": str(attempt.attempt_id),
            "deadline_at": attempt.deadline_at,
            "warning_count": attempt.warning_count,
            "warning_reasons": attempt.warning_reasons or [],
            "warning_reasons_json": json.dumps(attempt.warning_reasons or []),
        },
    )


def submit_exam(request):
    if request.method != "POST":
        return JsonResponse({"success": False, "message": "Invalid request method."}, status=400)
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "message": "Authentication required."}, status=401)
    requested_attempt_id = _request_attempt_id(request)
    attempt = (
        MainExamProgress.objects.filter(
            user=request.user, attempt_id=requested_attempt_id
        ).first()
        if requested_attempt_id
        else None
    )
    attempt = attempt or _get_or_create_main_exam_attempt(request)
    if attempt is None:
        return JsonResponse(
            {"success": False, "message": "You have reached the maximum number of attempts."},
            status=400,
        )
    result = _finalize_main_exam_attempt(
        request.user, attempt.attempt_id, request.POST, "submitted"
    )
    return _main_exam_result_json(result)


def main_exam_warning(request):
    if request.method != "POST":
        return JsonResponse({"success": False, "message": "Invalid request method."}, status=400)
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "message": "Authentication required."}, status=401)

    try:
        data = json.loads(request.body.decode("utf-8")) if request.body else {}
    except (TypeError, ValueError, UnicodeDecodeError):
        data = request.POST
    attempt_id = _request_attempt_id(request)
    if not attempt_id:
        try:
            attempt_id = uuid.UUID(str(data.get("attempt_id")))
        except (ValueError, AttributeError, TypeError):
            attempt_id = None
    warning_key = str(data.get("warning_key", "")).strip()
    if not attempt_id or not warning_key:
        return JsonResponse(
            {"success": False, "message": "Attempt identity and warning key are required."},
            status=400,
        )
    raw_reasons = data.get("reasons", [])
    if isinstance(raw_reasons, str):
        try:
            raw_reasons = json.loads(raw_reasons)
        except (TypeError, ValueError):
            raw_reasons = [raw_reasons]
    reasons = []
    for reason in raw_reasons if isinstance(raw_reasons, list) else []:
        reason = str(reason).strip()
        if reason and reason not in reasons:
            reasons.append(reason[:80])
    try:
        increment = 1 if int(data.get("increment", 1)) else 0
    except (TypeError, ValueError):
        increment = 1

    with transaction.atomic():
        locked_user = get_user_model().objects.select_for_update().get(pk=request.user.pk)
        attempt = (
            MainExamProgress.objects.select_for_update()
            .filter(user=locked_user, attempt_id=attempt_id)
            .first()
        )
        if attempt is None:
            return JsonResponse({"success": False, "message": "Attempt not found."}, status=404)

        event_keys = list(attempt.warning_event_keys or [])
        duplicate = warning_key in event_keys
        if attempt.is_active and attempt.deadline_at and timezone.now() >= attempt.deadline_at:
            attempt.status = f"Failed Attempt {attempt.attempt_number}"
            attempt.is_active = False
            attempt.closed_reason = "timeout"
            attempt.completed_at = timezone.now()
            attempt.save(update_fields=["status", "is_active", "closed_reason", "completed_at"])
            return JsonResponse(
                {
                    "success": True,
                    "duplicate": False,
                    "active": False,
                    "expired": True,
                    "warning_count": attempt.warning_count,
                    "warning_reasons": attempt.warning_reasons or [],
                    "final_warning": False,
                    "closed_reason": attempt.closed_reason,
                }
            )
        if not duplicate and attempt.is_active:
            event_keys.append(warning_key)
            attempt.warning_event_keys = event_keys
            saved_reasons = list(attempt.warning_reasons or [])
            for reason in reasons:
                if reason not in saved_reasons:
                    saved_reasons.append(reason)
            attempt.warning_reasons = saved_reasons
            if increment:
                attempt.warning_count = min(
                    MAIN_EXAM_MAX_WARNINGS, attempt.warning_count + 1
                )
            if attempt.warning_count >= MAIN_EXAM_MAX_WARNINGS:
                attempt.status = f"Failed Attempt {attempt.attempt_number}"
                attempt.is_active = False
                attempt.closed_reason = "warning_limit"
                attempt.completed_at = timezone.now()
            attempt.save(
                update_fields=[
                    "warning_event_keys",
                    "warning_reasons",
                    "warning_count",
                    "status",
                    "is_active",
                    "closed_reason",
                    "completed_at",
                ]
            )

        final_warning = attempt.warning_count >= MAIN_EXAM_MAX_WARNINGS
        return JsonResponse(
            {
                "success": True,
                "duplicate": duplicate,
                "active": attempt.is_active,
                "warning_count": attempt.warning_count,
                "warning_reasons": attempt.warning_reasons or [],
                "final_warning": final_warning,
                "closed_reason": attempt.closed_reason,
            }
        )



@csrf_exempt
def save_video(request):
    if request.method == "POST":
        video_file = request.FILES.get("video_file")
        if video_file:
            user = request.user
            user_registration = TemporaryUser.objects.get(user=user)

            # Save the video file
            filename = f"{user.username}_{uuid.uuid4()}.webm"
            video_record = VideoRecord(
                user_registration=user_registration, video_file=video_file
            )
            video_record.save()

            return JsonResponse({"success": True})
        else:
            return JsonResponse(
                {"success": False, "message": "No video file uploaded."}, status=400
            )
    return JsonResponse(
        {"success": False, "message": "Invalid request method."}, status=400
    )


# @login_required
from .models.user_registration import Certificate
from datetime import datetime

def certificate_payment(request):
    if request.method == "POST":
        try:
            payment_id = request.POST.get("razorpay_payment_id")
            order_id = request.POST.get("razorpay_order_id")
            signature = request.POST.get("razorpay_signature")

            client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))

            # Verify payment signature
            client.utility.verify_payment_signature({
                "razorpay_order_id": order_id,
                "razorpay_payment_id": payment_id,
                "razorpay_signature": signature
            })

            # Update user profile
            profile = TemporaryUser.objects.get(user=request.user)
            profile.certificate_paid = True
            profile.save()

            # Create certificate entry
            Certificate.objects.create(user=profile, is_paid=True, time=datetime.today().date())

            return JsonResponse({"status": "success", "message": "Payment successful!"})

        except razorpay.errors.SignatureVerificationError:
            return JsonResponse({"status": "error", "message": "Payment verification failed!"})
    return JsonResponse({"status": "error", "message": "Invalid request!"})


# @login_required
def download_certificate(request):
    # Retrieve the user registration profile
    profile = TemporaryUser.objects.get(user=request.user)

    # Check if the certificate payment has been made
    if profile.certificate_paid:
        # Path to the generated certificate file (PDF)
        certificate_file_path = "/path/to/generated/certificate.pdf"

        # Open the certificate file and prepare a response
        with open(certificate_file_path, "rb") as pdf:
            response = HttpResponse(pdf.read(), content_type="application/pdf")
            response["Content-Disposition"] = 'inline; filename="certificate.pdf"'
            return response
    else:
        # If payment has not been made, show an error message and redirect to the dashboard
        messages.error(request, "You must pay for the certificate before downloading.")
        return redirect("exam:dashboard")


# Get the custom user model from the `web` app
User = get_user_model()


def generate_username():
    """
    Generate a unique username that does not exist in the database.
    """
    while True:
        # Generate a 12-digit random username
        username = "".join([str(random.randint(0, 9)) for _ in range(12)])

        # Check if the username already exists in the custom user model
        if not User.objects.filter(username=username).exists():
            return username


# @login_required
def details_entry(request):
    # Attempt to retrieve or create a UserRegistration object for the current user
    user_registration, created = TemporaryUser.objects.get_or_create(
        user=request.user
    )

    # Handle form submission
    if request.method == "POST":
        # Create a form instance with POST data and files
        form = CentreUserForm(request.POST, request.FILES, request=request)

        # Check if the form is valid
        if form.is_valid():
            # Save the form data, but do not commit to the database yet
            centre_user = form.save(commit=False)

            # Generate a unique username
            username = generate_username()
            password = str(
                centre_user.mobile
            )  # Use the user's mobile number as the password

            # Create a new user with the generated username, password, and email
            user = User.objects.create_user(
                username=username,
                password=password,
                email=centre_user.email,  # Assuming the email field is filled in the form
            )

            # Set the user type to 'centre' and save the user
            user.usertype = "centre"
            user.save()

            # Assign the created user to the form instance and save it to the database
            centre_user.user = user
            centre_user.save()

            # Create a CentreUserAccount for the user
            centre_user_account = CentreUserAccount.objects.create(
                user=user,
                username=username,
                owner_centre=centre_user.centre_name,
                mobile=centre_user.mobile,
                # Add other fields as needed
            )

            # Access the formatted ID from the CentreUserAccount instance
            formatted_id = centre_user_account.formatted_id

            # Send a welcome email to the user with the credentials and formatted ID
            subject = "Welcome to the Samatwa Service Centre E-Governance LTD"
            html_content = (
                f"<p>Thank you for registering. Your account has been created successfully.</p>"
                f"<p><strong>Centre ID:</strong> {formatted_id}</p>"
                f"<p><strong>Username:</strong> {username}</p>"
                f"<p><strong>Password:</strong> {password}</p>"
                f"<p>We recommend you change your password after logging in.</p>"
                f"<p>For more information, visit our website: <a href='https://sscegov.com'>https://sscegov.com</a></p>"
                f"<p>Best regards,<br>The SSC Team</p>"
            )

            api_instance = _get_brevo_transactional_emails_api()

            if api_instance is not None:
                email_data = SendSmtpEmail(
                    to=[{"email": centre_user.email}],
                    subject=subject,
                    html_content=html_content,
                    sender={
                        "name": "Samatwa Service Centre",
                        "email": "samatwaservicecenter.gov.in@gmail.com",
                    },
                )

                try:
                    api_response = api_instance.send_transac_email(email_data)
                    print("Email sent successfully:", api_response)
                except ApiException as e:
                    print(f"Exception when sending email: {e}\n")

            # Redirect to the dashboard after successful form submission
            return redirect("exam:dashboard")
    else:
        # Create a form instance for GET request
        form = CentreUserForm(request=request)

    # Render the details entry page with the form instance
    return render(request, "web/exam/details_entry.html", {"form": form})



def test(request):
    return render(request, "web/exam/test.html")




def gotopayment(request):
    return render(request, "web/exam/cnfm_pymt-btn.html")


import json
from django.http import JsonResponse



def render_button(request):
    return render(request, 'web/js-test.html') 


def csp_report_view(request):
    if request.method == 'POST':
        try:
            # Decode the JSON payload
            report = json.loads(request.body.decode('utf-8'))
            print("CSP Violation Report:", report)  # Log the report
            return JsonResponse({'status': 'success'})
        except json.JSONDecodeError:
            return JsonResponse({'status': 'error', 'message': 'Invalid JSON'}, status=400)
    return JsonResponse({'status': 'error', 'message': 'Method not allowed'}, status=405)



from django.http import JsonResponse

def csp_violation_report(request):
    # Log or analyze CSP violation reports
    if request.method == "POST":
        print("CSP Violation Report:", request.body.decode())
    return JsonResponse({'status': 'ok'})




from django.views.decorators.csrf import csrf_exempt
from django.http import JsonResponse

@csrf_exempt
def csp_report_endpoint(request):
    if request.method == "POST":
        # Handle CSP violation report
        return JsonResponse({"status": "success"})
    return JsonResponse({"error": "Invalid request method"}, status=400)



# views.py
import json
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

@csrf_exempt
def csp_report_view(request):
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            # Log the CSP report (or save it to your database)
            print("CSP Violation Report:", data)
            return JsonResponse({"status": "received"}, status=200)
        except json.JSONDecodeError:    
            return JsonResponse({"error": "Invalid JSON"}, status=400)
    return JsonResponse({"error": "GET method not allowed"}, status=405)


def sbi(request):
    data = {"message": "we are currently working on this stay tuned....!!"}
    return JsonResponse(data)

def temporary_user(request):
    states = RegistrationState.objects.all()
    selected_state = request.POST.get('state')
    districts = RegistrationDistrict.objects.filter(state=selected_state) if selected_state else []

    if request.method == 'POST':
            name = request.POST.get('name')
            photo = request.FILES.get('photo')
            email = request.POST.get('email')
            mobile = request.POST.get('mobile')
            another_name = request.POST.get('another_name')
            state = request.POST.get('state')
            state = get_object_or_404(RegistrationState, state_id=state)
            district = request.POST.get('district')
            district = get_object_or_404(RegistrationDistrict, district_id=district)
            local_body = request.POST.get('local_body')
            panchayat = request.POST.get('panchayat')
            panchayat = get_object_or_404(RegistrationPanchayat, panchayat_id=panchayat)
            ward_number = request.POST.get('ward_number')
            gender = request.POST.get('gender')
            aadhaar_number = request.POST.get('aadhaar_number')
            cheque_passbook = request.FILES.get('cheque_passbook')
            date_of_birth = request.POST.get('date_of_birth')
            address = request.POST.get('address')
            location_data = request.POST.get('latitude') 
            try:
                lattitude, longitude = map(lambda x: float(x.strip()), location_data.split(','))  
            except (ValueError, AttributeError):
                return render(
                    request,
                    "web/exam/register.html",
                    _registration_template_context(
                        request,
                        states=states,
                        districts=districts,
                        selected_state=selected_state,
                        error="Select your centre location on the map to continue.",
                    ),
                )
            if not (-90 <= lattitude <= 90 and -180 <= longitude <= 180):
                return render(
                    request,
                    "web/exam/register.html",
                    _registration_template_context(
                        request,
                        states=states,
                        districts=districts,
                        selected_state=selected_state,
                        error="Select your centre location on the map to continue.",
                    ),
                )


            availability = check_location_availability(lattitude, longitude)
            if not availability["valid"]:
                return render(
                    request,
                    "web/exam/register.html",
                    _registration_template_context(
                        request,
                        states=states,
                        districts=districts,
                        selected_state=selected_state,
                        error=availability["message"],
                    ),
                )


            try:
                same_ward_user = CentreUserAccount.objects.filter(is_approved=True,
                                                              rural_areas=local_body, 
                                                              state=state.name, 
                                                              district=district.district_name, 
                                                              ward_number=ward_number).first()
                same_email_user = TemporaryUser.objects.filter(payment=True, email=email).first()
                same_aadhaar_user = TemporaryUser.objects.filter(payment=True, aadhaar_number=aadhaar_number).first()
                same_mobile_user = TemporaryUser.objects.filter(payment=True, mobile=mobile).first()
                if same_email_user:
                    return render(
                        request,
                        "web/exam/register.html",
                        _registration_template_context(
                            request,
                            states=states,
                            districts=districts,
                            selected_state=selected_state,
                            error="Another user has already registered with this email",
                        ),
                    )
                elif same_ward_user:
                    return render(
                        request,
                        "web/exam/register.html",
                        _registration_template_context(
                            request,
                            states=states,
                            districts=districts,
                            selected_state=selected_state,
                            error="Another user has already registered in this location....Please Try again at another location",
                        ),
                    )
                elif same_aadhaar_user:
                    return render(
                        request,
                        "web/exam/register.html",
                        _registration_template_context(
                            request,
                            states=states,
                            districts=districts,
                            selected_state=selected_state,
                            error="Another user has already registered with this aadhaar number",
                        ),
                    )
                elif same_mobile_user:
                    return render(
                        request,
                        "web/exam/register.html",
                        _registration_template_context(
                            request,
                            states=states,
                            districts=districts,
                            selected_state=selected_state,
                            error="Another user has already registered with this mobile number",
                        ),
                    )


            except Exception as e:
                messages.error(request, 'cannot register this user')

            try:
                # Save User Before Payment
                user = TemporaryUser.objects.create(
                    name=name,
                    photo=photo,
                    email=email,
                    mobile=mobile,
                    another_name=another_name,
                    state=state.name,
                    district=district.district_name,
                    local_body=local_body,
                    panchayat=panchayat.name,
                    ward_number=ward_number,
                    gender=gender,
                    aadhaar_number=aadhaar_number,
                    cheque_passbook=cheque_passbook,
                    date_of_birth=date_of_birth,
                    address=address,
                    lattitude=lattitude,
                    longitude=longitude
                )
                return render(request, "web/exam/cnfm_pymt-btn.html", {
                    'user': user,
                    'amount': 100,
                    "razorpay_key_id": settings.RAZORPAY_KEY_ID
                })
            except Exception as e:
                messages.error(request, f'error{e}')
                print(e)

    # Render Registration Form
    return render(
        request,
        "web/exam/register.html",
        _registration_template_context(
            request,
            states=states,
            districts=districts,
            selected_state=selected_state,
        ),
    )
    
    


def create_payment_order(request):

    razorpay_client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
    if request.method == 'POST':
        amount = 146900
        currency = 'INR'
        order_data = {
            'amount': amount,
            'currency': currency,
            'payment_capture': 1,
        }
        
        # Create Razorpay order
        order = razorpay_client.order.create(data=order_data)
        razorpay_order_id = order['id']
        print("order id is: ", razorpay_order_id)
        
        # Send the Razorpay order ID to the frontend
        return JsonResponse({
            'razorpay_order_id': razorpay_order_id,
            'amount': amount
        })
    

def payment_success(request):
    if request.method == "POST":
        import json
        data = json.loads(request.body)
        payment_id = data.get('payment_id')
        razorpay_order_id = data.get('razorpay_order_id')

        razorpay_client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
        
        # Verify the payment
        try:
            payment = razorpay_client.payment.fetch(payment_id)
            if payment['status'] == 'captured':
                user_email = payment['email']
                user = None
                username = None
                new_account = False
                # Row lock + "already linked" check make replays of this callback
                # idempotent: a candidate gets one Django user, ever.
                with transaction.atomic():
                    temp_user = TemporaryUser.objects.select_for_update().get(email=user_email)
                    temp_user.payment = True
                    temp_user.save()
                    if temp_user.user_id is None:
                        try:
                            username = generate_unique_username(temp_user.id)
                            with transaction.atomic():  # savepoint: a failed insert must not poison the outer transaction
                                user = User.objects.create_user(username=username, password=temp_user.mobile, email=temp_user.email, usertype='centre')
                            temp_user.user = user
                            temp_user.save()
                            new_account = True
                        except Exception as e:
                            print(e)
                    else:
                        user = temp_user.user

                if user is not None:
                    # Idempotent: one registration event per candidate.
                    if new_account:
                        track_and_send(
                            UserCredentialEvent.EVENT_REGISTRATION,
                            temp_user=temp_user, user=user, username=user.username,
                            source="payment_success", payment_ref=str(payment_id or "")[:64],
                        )
                    elif not temp_user.main_exam_passed:
                        # (after the Main Exam the login username was replaced; the
                        # backfill command recovers the original one safely)
                        record_event(
                            UserCredentialEvent.EVENT_REGISTRATION,
                            temp_user=temp_user, user=user, username=user.username,
                            source="payment_success_replay", payment_ref=str(payment_id or "")[:64],
                            email_status=UserCredentialEvent.EMAIL_UNKNOWN,
                        )

                if new_account:
                    try:
                        username = user.username
                        user_reg_district = get_object_or_404(RegistrationDistrict, district_id=temp_user.district)

                        try:
                            form_data = {
                            'name': username,
                            'mobile': temp_user.mobile,
                            'email': temp_user.email,
                            'another_name': temp_user.another_name,
                            'state': temp_user.state,
                            'district': user_reg_district,
                            'panchayat': temp_user.panchayat,
                            'ward_number': temp_user.ward_number,
                            'gender': temp_user.gender,
                            'aadhaar_number': temp_user.aadhaar_number,
                            'cheque_passbook': temp_user.cheque_passbook,
                            'date_of_birth': temp_user.date_of_birth,
                            'address': temp_user.address,
                            'photo': temp_user.photo,
                            }
                            form = UserRegistrationForm(form_data)

                            if form.is_valid():
                                user_registration = form.save(commit=False)
                                user_registration.user = user
                                user_registration.is_paid = True  # Setting is_paid manually
                                user_registration.save()
                                messages.success(request, "User registration successful.")
                            else:
                                messages.error(request, f"Form errors: {form.errors}")

                        except Exception as e:
                            messages.error(request, f"Error creating user: {e}")
                    except Exception as e:
                        print(e)
                return JsonResponse({"success": True, "message": "Payment Successful", "redirect_url": "/exam/userlogin/"})
            else:
                return JsonResponse({"success": False, "message": "Payment Failed"})
        except razorpay.errors.SignatureVerificationError:
            return JsonResponse({"success": False, "message": "Signature Verification Failed"})
    return JsonResponse({"success": False, "message": "Invalid request"})



def tec_email_send(user_registration):
    subject = "Welcome to the Samatwa Service Centre E-Governance LTD"
    html_content = (
        f"<p>Thank you for registering. Your account has been created successfully.</p>"
        f"<p><strong>Centre ID:</strong> {user_registration.id}</p>"
        f"<p><strong>Username:</strong> {user_registration.user.username}</p>"
        f"<p><strong>Password:</strong> {user_registration.mobile}</p>"
        f"<p>We recommend you change your password after logging in.</p>"
        f"<p>For more information, visit our website: <a href='https://sscegov.com'>https://sscegov.com</a></p>"
        f"<p>Best regards,<br>The SSC Team</p>"
    )

    api_instance = _get_brevo_transactional_emails_api()
    if api_instance is None:
        return False

    email_data = SendSmtpEmail(
        to=[{"email": user_registration.email}],
        subject=subject,
        html_content=html_content,
        sender={
            "name": "Samatwa Service Centre",
            "email": "samatwaservicecenter.gov.in@gmail.com",
        },
    )

    try:
        api_response = api_instance.send_transac_email(email_data)
        print("Email sent successfully:", api_response)
        return True
    except ApiException as e:
        print(f"Exception when sending email: {e}\n")
        return False





from .models.user_registration import Complaints
def complaints(request):
    current_user = request.user
    messages = Complaints.objects.filter(user=request.user)
    if request.method == 'POST':
        complaint  = request.POST.get('message')
        try:
            if not request.user.is_superuser:
                Complaints.objects.create(user=request.user, complaint=complaint)
                print('message sent successfully')
                return redirect('exam:complaints')
            else:
                print('user is superuser')
        except Exception as e:
            print(e)
    return render(request, 'web/exam/complaints.html', {'messages': messages, 'current_userr': current_user})






def vlc_register_doc(request):
    return render(request,"web/exam/vlc_register_doc.html")


from math import radians, sin, cos, sqrt, atan2
def haversine(lat1, lon1, lat2, lon2):
    # Radius of the Earth in km
    R = 6371.0  

    # Convert latitude and longitude from degrees to radians
    lat1, lon1, lat2, lon2 = map(radians, [lat1, lon1, lat2, lon2])

    # Calculate differences
    dlat = lat2 - lat1
    dlon = lon2 - lon1

    # Haversine formula
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    c = 2 * atan2(sqrt(a), sqrt(1 - a))
    distance =  R * c
    return distance


_COORDINATE_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_PLAIN_COORDINATES = re.compile(
    rf"^\s*({_COORDINATE_NUMBER})\s*,\s*({_COORDINATE_NUMBER})\s*$"
)
_GOOGLE_COORDINATES = re.compile(
    rf"!3d({_COORDINATE_NUMBER})!2d({_COORDINATE_NUMBER})"
)
LOCATION_CONFLICT_MESSAGE = (
    "A registered centre already exists within 1 km of this location. "
    "Please select another location."
)
LOCATION_AVAILABLE_MESSAGE = "This location is available for registration."


def _coerce_coordinate_pair(latitude, longitude):
    """Return a valid coordinate pair, or None for malformed input."""
    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except (TypeError, ValueError):
        return None

    if not (
        math.isfinite(latitude)
        and math.isfinite(longitude)
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    ):
        return None
    return latitude, longitude


def parse_location_coordinates(value):
    """Safely extract latitude/longitude from plain or legacy map values."""
    if not isinstance(value, str) or not value.strip():
        return None

    match = _PLAIN_COORDINATES.fullmatch(value)
    if match is None:
        match = _GOOGLE_COORDINATES.search(value)
    if match is None:
        return None
    return _coerce_coordinate_pair(match.group(1), match.group(2))


def _registered_location_coordinates():
    """Yield stored locations without exposing or depending on centre identity."""
    for user in TemporaryUser.objects.all():
        coordinates = _coerce_coordinate_pair(
            getattr(user, "lattitude", None), getattr(user, "longitude", None)
        )
        if coordinates is not None:
            yield coordinates, "temporary_user"

    for user in CentreUserAccount.objects.all():
        coordinates = parse_location_coordinates(getattr(user, "location", ""))
        if coordinates is not None:
            yield coordinates, "centre_user"


def check_location_availability(latitude, longitude):
    """Apply the single registration proximity rule used by AJAX and POST."""
    coordinates = _coerce_coordinate_pair(latitude, longitude)
    if coordinates is None:
        return {"valid": False, "message": "Invalid location coordinates."}

    latitude, longitude = coordinates
    nearest_distance = None
    for (existing_latitude, existing_longitude), conflict_type in _registered_location_coordinates():
        distance = haversine(
            latitude, longitude, existing_latitude, existing_longitude
        )
        if nearest_distance is None or distance < nearest_distance:
            nearest_distance = distance
        if distance <= 1.0:
            return {
                "valid": False,
                "message": LOCATION_CONFLICT_MESSAGE,
                "nearest_distance_km": round(distance, 3),
                "conflict_type": conflict_type,
            }

    result = {
        "valid": True,
        "message": LOCATION_AVAILABLE_MESSAGE,
    }
    if nearest_distance is not None:
        result["nearest_distance_km"] = round(nearest_distance, 3)
    return result


def check_location(request):
    """CSRF-protected availability endpoint for the registration map."""
    if request.method != "POST":
        return JsonResponse(
            {"valid": False, "message": "Only POST requests are allowed."},
            status=405,
        )

    payload = request.POST
    if request.content_type.startswith("application/json"):
        try:
            payload = json.loads(request.body or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            return JsonResponse(
                {"valid": False, "message": "Invalid location request."}, status=400
            )

    latitude = payload.get("latitude") if hasattr(payload, "get") else None
    longitude = payload.get("longitude") if hasattr(payload, "get") else None
    coordinates = _coerce_coordinate_pair(latitude, longitude)
    if coordinates is None:
        return JsonResponse(
            {"valid": False, "message": "Invalid location coordinates."}, status=400
        )

    return JsonResponse(check_location_availability(*coordinates))



def certificate_view(request):
    current_user = TemporaryUser.objects.get(user=request.user)
    tec_user = MainExamRegistration.objects.get(user=request.user)
    return render(request, 'web/exam/certificate_pdf.html', {'current_user': current_user, 'tec_user': tec_user})

def certificate_download(request):
    pass


def generate_tec_username(base_username):

    prefix = "TEC"
    base_username = base_username.strip() if base_username else "user"
    username = f"{prefix}{base_username}"
    while MainExamRegistration.objects.filter(username=username).exists():
        suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
        username = f"{prefix}{base_username}{suffix}"
    return username

def tec_passed_email_send(user_registration):
    subject = "Welcome to the Samatwa Service Centre E-Governance LTD"
    html_content = (
        f"<p>Congratulations...!! You have passed the TEC Exams, Here is your new ID</p>"
        f"<p><strong>Username:</strong> {user_registration.username}</p>"
        f"<p><strong>Password:</strong> {user_registration.mobile}</p>"
        f"<p>We recommend you change your password after logging in.</p>"
        f"<p>For more information, visit our website: <a href='https://sscegov.com'>https://sscegov.com</a></p>"
        f"<p>Best regards,<br>The SSC Team</p>"
    )

    api_instance = _get_brevo_transactional_emails_api()
    if api_instance is None:
        return False

    email_data = SendSmtpEmail(
        to=[{"email": user_registration.user.email}],
        subject=subject,
        html_content=html_content,
        sender={
            "name": "Samatwa Service Centre",
            "email": "samatwaservicecenter.gov.in@gmail.com",
        },
    )

    try:
        api_response = api_instance.send_transac_email(email_data)
        print("Email sent successfully:", api_response)
        return True
    except ApiException as e:
        print(f"Exception when sending email: {e}\n")
        return False



def main_exam_login(request):
    username = ""
    errors = {}

    if request.method == 'POST':
        username = request.POST.get('username', '')
        password = request.POST.get('password', '')
        lookup_username = username.strip()

        if not lookup_username:
            errors['username'] = 'Enter your Main Exam username.'
        if not password:
            errors['password'] = 'Enter your Main Exam password.'

        if not errors:
            if not request.user.is_authenticated:
                errors['username'] = (
                    'Incorrect Main Exam username or password'
                )
            else:
                user_now = (
                    MainExamRegistration.objects
                    .filter(user=request.user, username=lookup_username)
                    .first()
                )
                if user_now is None:
                    errors['username'] = (
                        'This username does not match your Main Exam registration.'
                    )
                elif not verify_main_exam_password(user_now, password):
                    errors['password'] = 'Incorrect Main Exam password.'
                else:
                    return redirect('exam:document_validation')

    return render(
        request,
        "web/exam/main_exam_login.html",
        {"username": username, "errors": errors},
    )

def congratulations_view(request):
    return render(request, "web/exam/mainexam_congratulations.html")





def main_email_send(user_registration):
    subject = "Welcome to the Samatwa Service Centre E-Governance LTD"
    html_content = (
        f"<p>Thank you for registering. Your account has been created successfully.</p>"
        f"<p><strong>Centre ID:</strong> {user_registration.id}</p>"
        f"<p><strong>Username:</strong> {user_registration.user.username}</p>"
        f"<p><strong>Password:</strong> {user_registration.mobile}</p>"
        f"<p>We recommend you change your password after logging in.</p>"
        f"<p>For more information, visit our website: <a href='https://sscegov.com'>https://sscegov.com</a></p>"
        f"<p>Best regards,<br>The SSC Team</p>"
    )

    api_instance = _get_brevo_transactional_emails_api()
    if api_instance is None:
        return False

    email_data = SendSmtpEmail(
        to=[{"email": user_registration.email}],
        subject=subject,
        html_content=html_content,
        sender={
            "name": "Samatwa Service Centre",
            "email": "samatwaservicecenter.gov.in@gmail.com",
        },
    )

    try:
        api_response = api_instance.send_transac_email(email_data)
        print("Email sent successfully:", api_response)
        return True
    except ApiException as exc:
        http_status = getattr(exc, "status", None)
        if not isinstance(http_status, int) or isinstance(http_status, bool):
            http_status = "unavailable"
        logger.warning(
            "Main Exam credentials email failed http_status=%s "
            "brevo_error_code=%s error_type=%s",
            http_status,
            _brevo_error_code_from_exception(exc),
            type(exc).__name__,
        )
        return False


def generate_main_username():
    numeric_suffix = "".join(random.choices(string.digits, k=12))  
    username = numeric_suffix  
    
    while User.objects.filter(username=username).exists():
        numeric_suffix = "".join(random.choices(string.digits, k=12))  
        username = numeric_suffix

    return username


def certificates(request):
    user = request.user
    centreusers = CentreUserAccount.objects.filter(user=user).first()
    razorpay_key_id = settings.RAZORPAY_KEY_ID

    return render(request, "web/exam/certificates.html", {"centreusers": centreusers, 'razorpay_key_id': razorpay_key_id})


from web.models import MainCertificatePayment
def main_certificate(request):
    user = request.user
    temp_user = TemporaryUser.objects.filter(user=user).first()
    centre_user = CentreUserAccount.objects.filter(user=user).first()
    current_user = MainCertificatePayment.objects.filter(user=centre_user).first()
    return render(request, 'web/franchise/main_certificate.html', {'current_user': current_user, 'temp_user': temp_user})

from .models.user_registration import Resources
def resources(request):
    resources = Resources.objects.all()
    return render(request, 'web/home/resources.html', {'resources': resources})



from .models.user_registration import DocumentValidation
from .document_validation import (
    CONSENT_VERSION,
    MAX_SCAN_REQUEST_BYTES,
    DocumentScanInputError,
    decode_capture_data_url,
    decode_qr_payload,
    evaluate_secure_qr,
    ScanDecision,
)


def _document_validation_payload(validation):
    status = validation.status if validation else DocumentValidation.STATUS_PENDING
    labels = dict(DocumentValidation.STATUS_CHOICES)
    return {
        "status": status,
        "status_label": labels.get(status, "Pending"),
        "reason": validation.status_reason if validation else "",
    }


@login_required(login_url="exam:entrepreneur_userlogin")
def document_validation(request):
    candidate = get_object_or_404(TemporaryUser, user=request.user)
    validation = DocumentValidation.objects.filter(user=candidate).first()
    if validation and validation.status in DocumentValidation.VERIFIED_STATUSES:
        return redirect('exam:main_exam')
    return render(
        request,
        'web/exam/document_validation.html',
        {
            "validation": validation,
            "validation_state": _document_validation_payload(validation),
            "consent_version": CONSENT_VERSION,
            "auto_complete_enabled": bool(
                getattr(settings, "AADHAAR_SECURE_QR_AUTO_COMPLETE", False)
            ),
            "can_scan": not validation
            or validation.status != DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED,
        },
    )


@login_required
@require_POST
def upload_images(request):
    return JsonResponse(
        {
            "success": False,
            "message": "Aadhaar Secure QR verification is required for document validation.",
        },
        status=410,
    )


@login_required
@require_POST
def document_validation_scan(request):
    if len(request.body) > MAX_SCAN_REQUEST_BYTES:
        return JsonResponse(
            {"success": False, "message": "The scan request is too large."},
            status=413,
        )

    try:
        payload = json.loads(request.body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise DocumentScanInputError("The scan request is invalid.")
        if payload.get("consent") is not True:
            raise DocumentScanInputError("Consent is required before scanning.")
        if payload.get("consent_version") != CONSENT_VERSION:
            raise DocumentScanInputError("The consent version is not supported.")

        face_capture = decode_capture_data_url(
            payload.get("face_image"), filename="candidate-face.jpg"
        )
        document_capture = decode_capture_data_url(
            payload.get("document_image"), filename="candidate-document.jpg"
        )
        qr_payload = decode_qr_payload(
            payload.get("qr_payload"), allow_unreadable=True
        )
    except (DocumentScanInputError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return JsonResponse({"success": False, "message": str(exc)}, status=400)

    candidate = get_object_or_404(TemporaryUser, user=request.user)
    now = timezone.now()
    with transaction.atomic():
        candidate = TemporaryUser.objects.select_for_update().get(pk=candidate.pk)
        validation = (
            DocumentValidation.objects.select_for_update()
            .filter(user=candidate)
            .first()
        )
        if validation and validation.status in {
            *DocumentValidation.VERIFIED_STATUSES,
            DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED,
        }:
            return JsonResponse(
                {"success": True, **_document_validation_payload(validation)},
                status=200,
            )

        if validation is None:
            validation = DocumentValidation(
                user=candidate,
                status=DocumentValidation.STATUS_PENDING,
            )

        old_photo_name = validation.photo.name if validation.photo else ""
        old_aadhaar_name = validation.aadhaar.name if validation.aadhaar else ""
        validation.photo.save(
            f"candidate_{candidate.pk}_face.jpg", face_capture, save=False
        )
        validation.aadhaar.save(
            f"candidate_{candidate.pk}_document.jpg", document_capture, save=False
        )
        if old_photo_name and old_photo_name != validation.photo.name:
            default_storage.delete(old_photo_name)
        if old_aadhaar_name and old_aadhaar_name != validation.aadhaar.name:
            default_storage.delete(old_aadhaar_name)

        decision = (
            ScanDecision(
                DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED,
                "qr_unreadable",
            )
            if qr_payload is None
            else evaluate_secure_qr(candidate, qr_payload)
        )
        validation.status = decision.status
        validation.status_reason = decision.reason
        validation.consent_given_at = validation.consent_given_at or now
        validation.consent_version = CONSENT_VERSION
        validation.scan_attempts += 1
        validation.signature_verified_at = now if decision.signature_verified else None
        validation.reviewed_by = None
        validation.reviewed_at = None
        validation.save()

    response = {"success": True, **_document_validation_payload(validation)}
    if validation.status == DocumentValidation.STATUS_VERIFIED:
        response["redirect_url"] = reverse("exam:main_exam")
    return JsonResponse(response, status=200)

import os
from exam.models.user_registration import ExamValidation
import requests
@csrf_exempt
def capture_image(request):
    if request.method == 'POST' and request.FILES.get('captured_image'):
        image = request.FILES['captured_image']

        image_dir = os.path.join(settings.MEDIA_ROOT, 'examvalidation')
        os.makedirs(image_dir, exist_ok=True)

        unique_filename = f'exam_image_{uuid.uuid4().hex}.jpg'

        # Save the uploaded image
        image_path = os.path.join(image_dir, unique_filename)
        with open(image_path, 'wb') as img_file:
            for chunk in image.chunks():
                img_file.write(chunk)

        try:
            temp_user = TemporaryUser.objects.get(user=request.user)
            document_image = DocumentValidation.objects.get(user=temp_user)

            # Create ExamValidation entry if it doesn't exist
            if not ExamValidation.objects.filter(user=document_image).exists():
                exam_validation = ExamValidation.objects.create(
                    user=document_image,
                    captured_image=f'examvalidation/{unique_filename}',  # Use the saved path
                    uploaded_image=document_image.photo
                )
                api_url = "http://65.108.247.141:8080/verify"
                image1_path = exam_validation.uploaded_image.path
                print(image1_path)
                image2_path = exam_validation.captured_image.path
                print(image2_path)
                # Check if files exist before proceeding
                if not os.path.exists(image1_path):
                    raise FileNotFoundError(f"File not found: {image1_path}")
                if not os.path.exists(image2_path):
                    raise FileNotFoundError(f"File not found: {image2_path}")

                with open(image1_path, 'rb') as img1, open(image2_path, 'rb') as img2:
                    files = {'image1': img1, 'image2': img2}
                    data = {'strict': 'false'}
                    response = requests.post(api_url, files=files, data=data)

                if response.status_code == 200:
                    result = response.json()

                    # Filter ArcFace result only
                    arcface_result = next(
                        (res for res in result.get('results', []) if res['model'] == 'ArcFace'),
                        None
                    )

                    if arcface_result:
                        if arcface_result.get('verified', False):
                            print('user is verfied.......!!!!!!!!!')
                            return JsonResponse({'success': True, 'message': 'Face verification successful'})
                        else:
                            return JsonResponse({'success': False, 'message': 'Face verification failed', 'redirect_url': '/exam/dashboard/'})
                    else:
                        return JsonResponse({'success': False, 'message': 'ArcFace model result not found', 'redirect_url': '/exam/dashboard/'})

                else:
                    return JsonResponse({'success': False, 'message': 'API error', 'redirect_url': '/exam/dashboard/'})
            else:
                print('Data already exists')
                exam_validation = ExamValidation.objects.get(user=document_image)
                exam_validation.captured_image = f'examvalidation/{unique_filename}'
                exam_validation.save()
                api_url = "http://65.108.247.141:8080/verify"
                image1_path = exam_validation.uploaded_image.path
                print(image1_path)
                image2_path = exam_validation.captured_image.path
                print(image2_path)

                # Check if files exist before proceeding
                if not os.path.exists(image1_path):
                    raise FileNotFoundError(f"File not found: {image1_path}")
                if not os.path.exists(image2_path):
                    raise FileNotFoundError(f"File not found: {image2_path}")

                with open(image1_path, 'rb') as img1, open(image2_path, 'rb') as img2:
                    files = {'image1': img1, 'image2': img2}
                    data = {'strict': 'false'}
                    response = requests.post(api_url, files=files, data=data)

                if response.status_code == 200:
                    result = response.json()

                    # Filter ArcFace result only
                    arcface_result = next(
                        (res for res in result.get('results', []) if res['model'] == 'ArcFace'),
                        None
                    )
                    if arcface_result:
                        print(arcface_result)
                        if arcface_result.get('verified', False):
                            print('user is verfied.......!!!!!!!!!')
                            return JsonResponse({'success': True, 'message': 'Face verification successful'})
                        else:
                            print('faileddd........!!!!!!!!!')
                            return JsonResponse({'success': False, 'message': 'Face verification failed', 'redirect_url': '/exam/main_exam_login/'})
                    else:
                        return JsonResponse({'success': False, 'message': 'ArcFace model result not found', 'redirect_url': '/exam/dashboard/'})

                else:
                    return JsonResponse({'success': False, 'message': 'API error', 'redirect_url': '/exam/dashboard/'}) 

        except TemporaryUser.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'User not found', 'redirect_url': '/exam/dashboard/'})

    return JsonResponse({'success': False, 'message': 'No image received', 'redirect_url': '/exam/dashboard/'})


def extract_coordinates(url, user_id):
    del user_id  # Kept for compatibility with existing map-view callers.
    return parse_location_coordinates(url) or (None, None)


def map_view(request):

    users = []
    for user in CentreUserAccount.objects.exclude(location__isnull=True).exclude(location=''):
        lat, lon = extract_coordinates(user.location, user.id)
        if lat is not None and lon is not None:
            users.append({'id': user.id, 'location_lat': lat, 'location_lon': lon, 'owner': user.owner_centre})

    return render(request, 'web/exam/map_view.html', {'users': users})
