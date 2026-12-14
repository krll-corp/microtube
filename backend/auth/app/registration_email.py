import logging
import os
import smtplib
import ssl
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from hmac import digest

from fastapi import HTTPException


CODE_TTL_MINUTES = 10


def code_digest(verification_id, code):
    secret = os.getenv("AUTH_EMAIL_CODE_SECRET", "")
    if len(secret) < 32:
        raise HTTPException(503, "Email verification is unavailable.")
    return digest(secret.encode(), f"{verification_id}:{code}".encode(), "sha256").hex()


def send_email(email, subject, text):
    try:
        address = os.environ["GMAIL_ADDRESS"].strip()
        password = "".join(os.environ["GMAIL_APP_PASSWORD"].split())
        message = EmailMessage()
        message["From"] = Address("MicroTube", addr_spec=address)
        message["To"] = Address(addr_spec=email)
        message["Subject"] = subject
        message.set_content(text)
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=8) as client:
            client.starttls(context=ssl.create_default_context())
            client.login(address, password)
            client.send_message(message)
    except (OSError, ValueError, KeyError, HeaderParseError) as error:
        logging.getLogger(__name__).warning("Gmail delivery failed (%s, SMTP %s)",
                                            type(error).__name__, getattr(error, "smtp_code", "unavailable"))
        return False
    return True


def send_code(email, code, *, subject="Verify your MicroTube email address"):
    text = f"Your MicroTube code is {code}. It expires in {CODE_TTL_MINUTES} minutes."
    if not send_email(email, subject, text):
        raise HTTPException(503, "Could not send the verification email. Try again shortly.")
