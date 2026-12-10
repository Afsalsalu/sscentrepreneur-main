"""Candidate document-capture input validation and Secure QR comparison."""

import base64
import binascii
import re
from dataclasses import dataclass
from datetime import date
from io import BytesIO

from django.conf import settings
from django.core.files.base import ContentFile
from PIL import Image, UnidentifiedImageError

from .aadhaar_secure_qr import (
    AadhaarSecureQrError,
    AadhaarSecureQrInvalid,
    AadhaarSecureQrVerifierUnavailable,
    verify_secure_qr_payload,
)
from .models.user_registration import DocumentValidation


MAX_CAPTURE_BYTES = 5 * 1024 * 1024
MAX_QR_PAYLOAD_BYTES = 64 * 1024
MAX_QR_PAYLOAD_BASE64_CHARS = 4 * ((MAX_QR_PAYLOAD_BYTES + 2) // 3)
MAX_SCAN_REQUEST_BYTES = 16 * 1024 * 1024
CONSENT_VERSION = "aadhaar-secure-qr-v1"


class DocumentScanInputError(ValueError):
    """The browser supplied an invalid or oversized capture payload."""


@dataclass(frozen=True)
class ScanDecision:
    status: str
    reason: str
    signature_verified: bool = False


def decode_capture_data_url(value, *, filename):
    if not isinstance(value, str) or len(value) > MAX_CAPTURE_BYTES * 2:
        raise DocumentScanInputError("Capture is missing or too large.")

    match = re.fullmatch(
        r"data:(image/(?:jpeg|jpg|png));base64,([A-Za-z0-9+/=\r\n]+)",
        value,
        flags=re.IGNORECASE,
    )
    if not match:
        raise DocumentScanInputError("Capture must be a JPEG or PNG image.")

    try:
        content = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise DocumentScanInputError("Capture is not valid base64 data.") from exc
    if not content or len(content) > MAX_CAPTURE_BYTES:
        raise DocumentScanInputError("Capture is missing or too large.")

    try:
        image = Image.open(BytesIO(content))
        image.verify()
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError) as exc:
        raise DocumentScanInputError("Capture is not a readable image.") from exc

    return ContentFile(content, name=filename)


def decode_qr_payload(value, *, allow_unreadable=False):
    if allow_unreadable and value in (None, ""):
        return None
    if not isinstance(value, str) or not value:
        raise DocumentScanInputError("QR payload is missing.")
    if len(value) > MAX_QR_PAYLOAD_BASE64_CHARS:
        raise DocumentScanInputError("QR payload is too large.")
    try:
        payload = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise DocumentScanInputError("QR payload is not valid base64 data.") from exc
    if not payload or len(payload) > MAX_QR_PAYLOAD_BYTES:
        raise DocumentScanInputError("QR payload is missing or too large.")
    return payload


def _normalise_name(value):
    return re.sub(r"[^\w]+", "", str(value or "").casefold())


def _parse_dob(value):
    if isinstance(value, date):
        return ("full", value.year, value.month, value.day)
    value = str(value or "").strip()
    if not value:
        return None
    if re.fullmatch(r"\d{4}", value):
        return ("year", int(value), None, None)
    for pattern in (r"%Y-%m-%d", r"%d-%m-%Y", r"%d/%m/%Y"):
        try:
            parsed = date.fromisoformat(value) if pattern == "%Y-%m-%d" else None
            if parsed is None:
                from datetime import datetime

                parsed = datetime.strptime(value, pattern).date()
            return ("full", parsed.year, parsed.month, parsed.day)
        except ValueError:
            continue
    return None


def _dob_mismatch(registered_dob, signed_dob):
    registered = _parse_dob(registered_dob)
    signed = _parse_dob(signed_dob)
    if not registered:
        return False
    if not signed:
        return bool(str(signed_dob or "").strip())
    if registered[1] != signed[1]:
        return True
    if registered[0] == "full" and signed[0] == "full":
        return registered[2:] != signed[2:]
    return False


def evaluate_secure_qr(candidate, payload):
    """Return a safe state transition without retaining QR data."""
    try:
        identity = verify_secure_qr_payload(payload)
    except AadhaarSecureQrInvalid:
        return ScanDecision(
            DocumentValidation.STATUS_RESCAN_REQUIRED,
            "invalid_signature",
        )
    except AadhaarSecureQrVerifierUnavailable:
        return ScanDecision(
            DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED,
            "verifier_unavailable",
        )
    except AadhaarSecureQrError:
        return ScanDecision(
            DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED,
            "verifier_error",
        )

    last_four = re.sub(r"\D", "", str(getattr(identity, "last_four", "")))
    registered_aadhaar = re.sub(r"\D", "", str(candidate.aadhaar_number or ""))
    if len(last_four) != 4 or len(registered_aadhaar) < 4:
        return ScanDecision(
            DocumentValidation.STATUS_RESCAN_REQUIRED,
            "last_four_unavailable",
        )
    if last_four != registered_aadhaar[-4:]:
        return ScanDecision(
            DocumentValidation.STATUS_RESCAN_REQUIRED,
            "last_four_mismatch",
        )

    differences = []
    if not _normalise_name(getattr(identity, "name", "")):
        differences.append("name_unavailable")
    elif _normalise_name(identity.name) != _normalise_name(candidate.name):
        differences.append("name_mismatch")

    if candidate.date_of_birth and getattr(identity, "dob", ""):
        if _dob_mismatch(candidate.date_of_birth, identity.dob):
            differences.append("dob_mismatch")

    if differences:
        return ScanDecision(
            DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED,
            "_".join(differences),
            signature_verified=True,
        )

    if not getattr(settings, "AADHAAR_SECURE_QR_AUTO_COMPLETE", False):
        return ScanDecision(
            DocumentValidation.STATUS_STAFF_REVIEW_REQUIRED,
            "automatic_completion_disabled",
            signature_verified=True,
        )

    return ScanDecision(
        DocumentValidation.STATUS_VERIFIED,
        "verified",
        signature_verified=True,
    )
