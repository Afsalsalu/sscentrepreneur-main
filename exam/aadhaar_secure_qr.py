"""Fail-closed boundary for UIDAI Aadhaar Secure QR verification.

The browser decoder only supplies opaque QR bytes.  This module is the only
place where a production UIDAI Secure QR verifier may be connected.  Until a
current UIDAI specification, trusted certificate chain, and approved test
sample are configured, it deliberately refuses automatic verification.
"""

from dataclasses import dataclass

from django.conf import settings


class AadhaarSecureQrError(Exception):
    """Base class for safe, user-facing Secure QR verification failures."""


class AadhaarSecureQrInvalid(AadhaarSecureQrError):
    """The payload is not a valid UIDAI Secure QR payload or signature."""


class AadhaarSecureQrVerifierUnavailable(AadhaarSecureQrError):
    """A trusted, configured UIDAI Secure QR verifier is not available."""


@dataclass(frozen=True)
class AadhaarQrIdentity:
    """The minimal signed identity data needed by the candidate comparison."""

    last_four: str
    name: str
    dob: str = ""


def verify_secure_qr_payload(payload):
    """Verify *payload* with the UIDAI implementation when production-ready.

    The Secure QR binary format and currently trusted production certificate
    are not verified in this checkout.  Keeping this boundary disabled avoids
    treating a decoded, ordinary, or unsigned QR as Aadhaar proof.
    """
    del payload
    if not getattr(settings, "AADHAAR_SECURE_QR_VERIFIER_READY", False):
        raise AadhaarSecureQrVerifierUnavailable(
            "UIDAI Secure QR verifier is not configured."
        )
    raise AadhaarSecureQrVerifierUnavailable(
        "UIDAI Secure QR verifier implementation is not installed."
    )
