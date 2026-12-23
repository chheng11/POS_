"""Password, session-token, and image security helpers (standard library only)."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets

PASSWORD_ALGORITHM = "pbkdf2_sha256"
PASSWORD_ITERATIONS = 260_000
USERNAME_PATTERN = re.compile(r"^[a-z0-9._-]{3,32}$")
MAX_IMAGE_BYTES = 1_500_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    return "$".join(
        [
            PASSWORD_ALGORITHM,
            str(PASSWORD_ITERATIONS),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        ]
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_b64, digest_b64 = encoded.split("$", 3)
        if algorithm != PASSWORD_ALGORITHM:
            return False
        salt = base64.b64decode(salt_b64, validate=True)
        expected = base64.b64decode(digest_b64, validate=True)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, int(iterations)
        )
    except (ValueError, TypeError, binascii.Error):
        return False
    return hmac.compare_digest(actual, expected)


def validate_password(password: object) -> str:
    if not isinstance(password, str):
        raise ValueError("Password must be text.")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    if len(password) > 128:
        raise ValueError("Password must be 128 characters or fewer.")
    if not password.strip():
        raise ValueError("Password cannot be only spaces.")
    return password


def normalize_username(value: object) -> str:
    username = str(value or "").strip().lower()
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError(
            "Username must be 3–32 characters using letters, numbers, dots, dashes, or underscores."
        )
    return username


def generate_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def sniff_image_mime(data: bytes) -> str | None:
    """Detect supported image types from magic bytes (not the filename)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def decode_image_payload(data_b64: object, declared_mime: object = None) -> tuple[bytes, str]:
    """Validate a base64 product image and return (bytes, detected mime)."""
    if not isinstance(data_b64, str) or not data_b64.strip():
        raise ValueError("Choose an image to upload.")
    encoded = data_b64.strip()
    if encoded.startswith("data:"):
        try:
            header, encoded = encoded.split(",", 1)
        except ValueError:
            raise ValueError("The image data is not valid.") from None
        if ";base64" not in header:
            raise ValueError("The image data is not valid.")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("The image data is not valid.") from None
    if not data:
        raise ValueError("The image file is empty.")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Image is too large. Please choose an image under 1.5 MB.")
    mime = sniff_image_mime(data)
    if mime is None:
        raise ValueError("Use a JPG, PNG, or WebP image.")
    if declared_mime and str(declared_mime) not in {mime, "image/jpg"}:
        # The detected bytes win; this branch exists only to reject obvious lies.
        if mime != str(declared_mime):
            raise ValueError("The image type does not match its contents.")
    return data, mime
