"""SES email sender for OTP codes. Sandbox: sender and recipient must both be verified identities."""
import logging
import os

import boto3
from botocore.config import Config

log = logging.getLogger("liveness.aws")
SENDER = os.environ.get("LIVENESS_SES_SENDER", "")  # a verified SES identity, set in .env
NL = chr(10)


def mask(email: str) -> str:
    name, _, dom = email.partition("@")
    return f"{name[:1]}{'*' * max(len(name) - 1, 2)}@{dom}"


class SesMailer:
    def __init__(self, region: str | None = None):
        region = region or os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
        self.ses = boto3.client("ses", region_name=region,
                                config=Config(connect_timeout=2, read_timeout=4, retries={"max_attempts": 1}))

    def is_verified(self, email: str) -> bool:
        try:
            a = self.ses.get_identity_verification_attributes(Identities=[email])["VerificationAttributes"]
            return a.get(email, {}).get("VerificationStatus") == "Success"
        except Exception:  # noqa: BLE001
            return False

    def send_otp(self, to: str, code: str, name: str) -> tuple[bool, str]:
        if not SENDER:
            return False, "sender_not_configured"
        body = NL.join([
            f"Hi {name},",
            "",
            f"Your verification code is {code}.",
            "It expires in 5 minutes. If you did not request it, ignore this email.",
        ])
        try:
            self.ses.send_email(
                Source=SENDER,
                Destination={"ToAddresses": [to]},
                Message={
                    "Subject": {"Data": "Your access verification code"},
                    "Body": {"Text": {"Data": body}},
                },
            )
            return True, "sent"
        except Exception as e:  # noqa: BLE001
            code_ = (getattr(e, "response", None) or {}).get("Error", {}).get("Code", type(e).__name__)
            log.warning("ses send failed: %s", code_)
            return False, code_
