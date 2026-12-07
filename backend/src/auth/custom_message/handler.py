"""Custom Message Lambda handler for customizing Cognito email/SMS messages.

This Lambda is triggered before Cognito sends verification emails or SMS messages.
It customizes the message content based on the trigger source (sign-up, password reset, etc.).

For AdminCreateUser and ForgotPassword triggers, the handler reads the CloudFront domain
from SSM Parameter Store at runtime to include a login URL in the email.
"""

import logging
import os
from typing import Any

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# ---------------------------------------------------------------------------
# Shared HTML email scaffolding
# ---------------------------------------------------------------------------

_EMAIL_HEAD = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="X-UA-Compatible" content="IE=edge">
<title>{title}</title>
</head>
<body style="margin:0;padding:0;background-color:#f4f7fa;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;">
<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="background-color:#f4f7fa;">
<tr><td align="center" style="padding:40px 20px;">
<table role="presentation" cellpadding="0" cellspacing="0" width="600" style="max-width:600px;width:100%;background-color:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 4px 24px rgba(0,0,0,0.08);">
"""

_EMAIL_HEADER_BANNER = """\
<tr>
<td style="background:linear-gradient(135deg,#1a73e8 0%,#0d47a1 100%);padding:32px 40px;text-align:center;">
<h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;letter-spacing:-0.5px;">Media Lake</h1>
</td>
</tr>
"""

_EMAIL_BODY_OPEN = """\
<tr>
<td style="padding:40px 40px 32px 40px;">
"""

_EMAIL_BODY_CLOSE = """\
</td>
</tr>
"""

_EMAIL_FOOTER = """\
<tr>
<td style="padding:24px 40px;background-color:#f8fafc;border-top:1px solid #e2e8f0;text-align:center;">
<p style="margin:0;font-size:12px;color:#94a3b8;line-height:1.5;">
This is an automated message from Media Lake. Please do not reply to this email.<br>
If you need help, contact your Media Lake administrator.
</p>
</td>
</tr>
"""

_EMAIL_TAIL = """\
</table>
</td></tr>
</table>
</body>
</html>"""


def _wrap_email(title: str, body_html: str) -> str:
    """Wrap body content in the full branded email shell."""
    return (
        _EMAIL_HEAD.format(title=title)
        + _EMAIL_HEADER_BANNER
        + _EMAIL_BODY_OPEN
        + body_html
        + _EMAIL_BODY_CLOSE
        + _EMAIL_FOOTER
        + _EMAIL_TAIL
    )


def _code_block(code: str) -> str:
    """Render a verification/password code in a styled block."""
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" width="100%">'
        '<tr><td align="center" style="padding:16px 0;">'
        '<div style="display:inline-block;background-color:#f0f4ff;border:2px dashed #1a73e8;'
        "border-radius:8px;padding:16px 32px;font-size:28px;font-weight:700;"
        f'letter-spacing:4px;color:#1a73e8;font-family:monospace;">{code}</div>'
        "</td></tr></table>"
    )


def _cta_button(url: str, label: str) -> str:
    """Render a call-to-action button linking to the given URL."""
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" width="100%">'
        '<tr><td align="center" style="padding:24px 0;">'
        f'<a href="{url}" target="_blank" style="display:inline-block;'
        "background-color:#1a73e8;color:#ffffff;font-size:16px;font-weight:600;"
        "text-decoration:none;padding:14px 32px;border-radius:8px;"
        f'box-shadow:0 2px 8px rgba(26,115,232,0.3);">{label}</a>'
        "</td></tr></table>"
    )


# ---------------------------------------------------------------------------
# Message templates for trigger sources that do NOT need CloudFront URL
# ---------------------------------------------------------------------------

MESSAGES = {
    "CustomMessage_SignUp": {
        "email_subject": "Verify your Media Lake account",
        "email_message": _wrap_email(
            "Verify your account",
            '<h2 style="margin:0 0 16px 0;font-size:22px;color:#1e293b;">Welcome to Media Lake!</h2>'
            '<p style="margin:0 0 12px 0;font-size:15px;color:#475569;line-height:1.6;">'
            "Thank you for signing up. Please verify your email address to complete your registration.</p>"
            '<p style="margin:0 0 8px 0;font-size:15px;color:#475569;">Your verification code is:</p>'
            "{_code_block_}"
            '<p style="margin:16px 0 0 0;font-size:13px;color:#94a3b8;">'
            "This code will expire in 24 hours. If you didn't create an account, "
            "you can safely ignore this email.</p>",
        ),
        "sms_message": "Your Media Lake verification code is {####}",
    },
    "CustomMessage_ResendCode": {
        "email_subject": "Your Media Lake verification code",
        "email_message": _wrap_email(
            "Verification code",
            '<h2 style="margin:0 0 16px 0;font-size:22px;color:#1e293b;">Verification Code Request</h2>'
            '<p style="margin:0 0 12px 0;font-size:15px;color:#475569;line-height:1.6;">'
            "You requested a new verification code for your Media Lake account.</p>"
            '<p style="margin:0 0 8px 0;font-size:15px;color:#475569;">Your verification code is:</p>'
            "{_code_block_}"
            '<p style="margin:16px 0 0 0;font-size:13px;color:#94a3b8;">'
            "This code will expire in 24 hours.</p>",
        ),
        "sms_message": "Your Media Lake verification code is {####}",
    },
    "CustomMessage_UpdateUserAttribute": {
        "email_subject": "Verify your new email address - Media Lake",
        "email_message": _wrap_email(
            "Email verification",
            '<h2 style="margin:0 0 16px 0;font-size:22px;color:#1e293b;">Email Address Verification</h2>'
            '<p style="margin:0 0 12px 0;font-size:15px;color:#475569;line-height:1.6;">'
            "You recently updated your email address on Media Lake.</p>"
            '<p style="margin:0 0 8px 0;font-size:15px;color:#475569;">Your verification code is:</p>'
            "{_code_block_}"
            '<p style="margin:16px 0 0 0;font-size:13px;color:#94a3b8;">'
            "If you didn't make this change, please contact support immediately.</p>",
        ),
        "sms_message": "Your Media Lake verification code for the new phone number is {####}",
    },
    "CustomMessage_VerifyUserAttribute": {
        "email_subject": "Verify your email address - Media Lake",
        "email_message": _wrap_email(
            "Email verification",
            '<h2 style="margin:0 0 16px 0;font-size:22px;color:#1e293b;">Email Verification</h2>'
            '<p style="margin:0 0 12px 0;font-size:15px;color:#475569;line-height:1.6;">'
            "Please verify your email address for your Media Lake account.</p>"
            '<p style="margin:0 0 8px 0;font-size:15px;color:#475569;">Your verification code is:</p>'
            "{_code_block_}",
        ),
        "sms_message": "Your Media Lake verification code is {####}",
    },
    "CustomMessage_Authentication": {
        "email_subject": "Your Media Lake sign-in code",
        "email_message": _wrap_email(
            "Sign-in code",
            '<h2 style="margin:0 0 16px 0;font-size:22px;color:#1e293b;">Sign-in Verification</h2>'
            '<p style="margin:0 0 8px 0;font-size:15px;color:#475569;">Your sign-in code is:</p>'
            "{_code_block_}"
            '<p style="margin:16px 0 0 0;font-size:13px;color:#94a3b8;">'
            "This code will expire in 5 minutes. "
            "If you didn't attempt to sign in, please secure your account immediately.</p>",
        ),
        "sms_message": "Your Media Lake sign-in code is {####}",
    },
}


def _get_cloudfront_url() -> str:
    """Read CloudFront domain from SSM Parameter Store and return full HTTPS URL.

    Reads the SSM parameter path from the CLOUDFRONT_DOMAIN_SSM_PARAM environment
    variable, fetches the domain value, and constructs the full URL.

    Returns:
        Full HTTPS URL (e.g., "https://d1234.cloudfront.net") if the parameter
        exists and contains a valid value. Empty string otherwise.

    Never raises exceptions — all errors are caught and logged.
    """
    ssm_param_path = os.environ.get("CLOUDFRONT_DOMAIN_SSM_PARAM", "")
    if not ssm_param_path:
        return ""

    try:
        ssm = boto3.client("ssm")
        response = ssm.get_parameter(Name=ssm_param_path)
        domain = response["Parameter"]["Value"].strip().strip("/")

        if not domain:
            return ""

        if domain.startswith("PENDING"):
            logger.info("CloudFront domain SSM parameter has PENDING value, skipping URL")
            return ""

        return f"https://{domain}"

    except Exception as e:
        logger.warning(f"Could not read CloudFront domain from SSM: {e}")
        return ""


def _resolve_display_username(event: dict[str, Any], username_param: str) -> str:
    """Resolve the sign-in identifier to show the user: their email address.

    This pool signs users in by email (``sign_in_aliases(email=True,
    username=False)``), which makes Cognito's internal ``Username`` — and the
    ``{username}`` placeholder — an opaque UUID. Showing that UUID as the
    "Username" in emails (or prefilling it into the reset screen's email
    field) is wrong: the user signs in with their email.

    Prefers the ``email`` user attribute; falls back to ``userName`` only if
    it looks like an email (defensive, e.g. pools keyed by email); otherwise
    falls back to the raw placeholder so Cognito still substitutes something.
    """
    attrs = event.get("request", {}).get("userAttributes", {}) or {}
    email = attrs.get("email", "")
    if email:
        return email
    user_name = event.get("userName", "")
    if "@" in user_name:
        return user_name
    return username_param


def _build_admin_create_user_email(
    cloudfront_url: str, code_param: str, username_param: str, display_username: str
) -> dict[str, str]:
    """Build the AdminCreateUser email response with or without CloudFront URL.

    ⚠️ Cognito HARD REQUIREMENT: for CustomMessage_AdminCreateUser, the returned
    emailMessage must contain BOTH the code placeholder (``code_param``) and the
    username placeholder (``username_param``). If either is missing, Cognito
    silently discards this custom message and falls back to the pool's plain
    invitation template (which renders the internal UUID as the username).
    Since the pool signs users in by email, ``{username}`` resolves to an opaque
    UUID we never want shown — so the placeholder is embedded in a hidden span
    to satisfy validation, while the user's email is displayed visibly.

    Args:
        cloudfront_url: Full HTTPS URL to the CloudFront distribution, or empty string.
        code_param: The code parameter placeholder value from Cognito.
        username_param: The raw username placeholder from Cognito (resolves to
            the internal UUID) — required in the message, rendered hidden.
        display_username: The sign-in identifier to display (the user's email —
            see _resolve_display_username; never the internal UUID username).

    Returns:
        Dict with emailSubject, emailMessage, and smsMessage keys.
    """
    # Cognito-mandated username placeholder, hidden from the reader (see above).
    hidden_username_placeholder = (
        f'<span style="display:none;font-size:0;line-height:0;max-height:0;'
        f'mso-hide:all;">{username_param}</span>'
    )

    # Credentials table — always shown
    credentials_html = (
        '<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        'style="margin:20px 0;border-radius:8px;overflow:hidden;border:1px solid #e2e8f0;">'
        "<tr>"
        '<td style="padding:12px 16px;background-color:#f8fafc;border-bottom:1px solid #e2e8f0;'
        'font-size:13px;color:#64748b;font-weight:600;width:140px;">Username</td>'
        f'<td style="padding:12px 16px;background-color:#ffffff;border-bottom:1px solid #e2e8f0;'
        f'font-size:15px;color:#1e293b;font-weight:500;">{display_username}'
        f"{hidden_username_placeholder}</td>"
        "</tr><tr>"
        '<td style="padding:12px 16px;background-color:#f8fafc;font-size:13px;color:#64748b;'
        'font-weight:600;width:140px;">Temporary Password</td>'
        f'<td style="padding:12px 16px;background-color:#ffffff;font-size:15px;color:#1e293b;'
        f'font-family:monospace;font-weight:500;">{code_param}</td>'
        "</tr></table>"
    )

    if cloudfront_url:
        body_html = (
            '<h2 style="margin:0 0 16px 0;font-size:22px;color:#1e293b;">Welcome to Media Lake!</h2>'
            '<p style="margin:0 0 16px 0;font-size:15px;color:#475569;line-height:1.6;">'
            "An administrator has created an account for you. "
            "Use the credentials below to sign in.</p>"
            + credentials_html
            + '<p style="margin:0 0 8px 0;font-size:15px;color:#475569;line-height:1.6;">'
            "<strong>Getting started:</strong></p>"
            '<ol style="margin:0 0 16px 0;padding-left:20px;font-size:14px;color:#475569;line-height:1.8;">'
            "<li>Click the button below to open Media Lake</li>"
            "<li>Sign in with your credentials</li>"
            "<li>You'll be prompted to create a new password</li>"
            "</ol>"
            + _cta_button(cloudfront_url, "Sign In to Media Lake")
            + '<p style="margin:16px 0 0 0;font-size:13px;color:#94a3b8;text-align:center;">'
            f'Or copy this link: <a href="{cloudfront_url}" style="color:#1a73e8;'
            f'text-decoration:underline;">{cloudfront_url}</a></p>'
        )
    else:
        body_html = (
            '<h2 style="margin:0 0 16px 0;font-size:22px;color:#1e293b;">Welcome to Media Lake!</h2>'
            '<p style="margin:0 0 16px 0;font-size:15px;color:#475569;line-height:1.6;">'
            "An administrator has created an account for you. "
            "Use the credentials below to sign in.</p>"
            + credentials_html
            + '<p style="margin:0 0 0 0;font-size:14px;color:#475569;line-height:1.6;">'
            "Please sign in and change your password on first login.</p>"
        )

    email_message = _wrap_email("Welcome to Media Lake", body_html)

    return {
        "emailSubject": "Welcome to Media Lake - Your account is ready",
        "emailMessage": email_message,
        # SMS keeps the raw placeholder (no way to hide content in SMS, and the
        # pool only delivers invites via EMAIL — this exists for Cognito's
        # both-placeholders validation).
        "smsMessage": (
            f"Welcome to Media Lake! Your username is {username_param} "
            f"and temporary password is {code_param}"
        ),
    }


def _reset_password_url(cloudfront_url: str, email: str) -> str:
    """Deep link to the password-reset screen (code + new-password entry).

    Cognito's ForgotPassword only emails a code; the previous CTA linked to the
    site root, which lands on the normal sign-in. This targets the login route in
    ``mode=reset`` with the email prefilled so the user goes straight to the
    code + new-password form.
    """
    from urllib.parse import quote

    base = f"{cloudfront_url}/login?mode=reset"
    if email:
        base += f"&email={quote(email)}"
    return base


def _build_forgot_password_email(
    cloudfront_url: str, code_param: str, email: str = ""
) -> dict[str, str]:
    """Build the ForgotPassword email response with or without CloudFront URL.

    Args:
        cloudfront_url: Full HTTPS URL to the CloudFront distribution, or empty string.
        code_param: The code parameter placeholder value from Cognito.
        email: The user's email address to prefill on the reset screen
            (resolved from user attributes — NOT the internal UUID username).

    Returns:
        Dict with emailSubject, emailMessage, and smsMessage keys.
    """
    if cloudfront_url:
        reset_url = _reset_password_url(cloudfront_url, email)
        body_html = (
            '<h2 style="margin:0 0 16px 0;font-size:22px;color:#1e293b;">Password Reset Request</h2>'
            '<p style="margin:0 0 12px 0;font-size:15px;color:#475569;line-height:1.6;">'
            "We received a request to reset your Media Lake password. "
            "Click the button below to open the password-reset screen, then enter the "
            "code and your new password.</p>"
            '<p style="margin:0 0 8px 0;font-size:15px;color:#475569;">Your reset code:</p>'
            + _code_block(code_param)
            + _cta_button(reset_url, "Reset Your Password")
            + '<p style="margin:16px 0 0 0;font-size:13px;color:#94a3b8;text-align:center;">'
            f'Or copy this link: <a href="{reset_url}" style="color:#1a73e8;'
            f'text-decoration:underline;">{reset_url}</a></p>'
            '<p style="margin:20px 0 0 0;font-size:13px;color:#94a3b8;">'
            "This code will expire in 1 hour. "
            "If you didn't request a password reset, you can safely ignore this email.</p>"
        )
    else:
        body_html = (
            '<h2 style="margin:0 0 16px 0;font-size:22px;color:#1e293b;">Password Reset Request</h2>'
            '<p style="margin:0 0 12px 0;font-size:15px;color:#475569;line-height:1.6;">'
            "We received a request to reset your Media Lake password. "
            "Use the code below to set a new password.</p>"
            '<p style="margin:0 0 8px 0;font-size:15px;color:#475569;">Your reset code:</p>'
            + _code_block(code_param)
            + '<p style="margin:16px 0 0 0;font-size:13px;color:#94a3b8;">'
            "This code will expire in 1 hour. "
            "If you didn't request a password reset, you can safely ignore this email.</p>"
        )

    email_message = _wrap_email("Reset your password", body_html)

    return {
        "emailSubject": "Reset your Media Lake password",
        "emailMessage": email_message,
        "smsMessage": f"Your Media Lake password reset code is {code_param}",
    }


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Handle Custom Message trigger from Cognito.

    For AdminCreateUser and ForgotPassword triggers, reads the CloudFront domain
    from SSM and includes it in the email. For all other triggers, uses static templates.

    Args:
        event: Cognito trigger event containing trigger source and code parameter
        _context: Lambda context (unused)

    Returns:
        Modified event with custom message content
    """
    trigger_source = event.get("triggerSource", "")

    # Get the code parameter placeholder from the request
    code_param = event.get("request", {}).get("codeParameter", "{####}")
    username_param = event.get("request", {}).get("usernameParameter", "{username}")

    # Enhanced triggers: AdminCreateUser and ForgotPassword get CloudFront URL
    if trigger_source == "CustomMessage_AdminCreateUser":
        cloudfront_url = _get_cloudfront_url()
        # Show the user's email as their sign-in identifier — the raw
        # {username} placeholder resolves to the pool's internal UUID. The
        # placeholder itself is still embedded (hidden) because Cognito
        # requires it in the message or it discards the customization.
        display_username = _resolve_display_username(event, username_param)
        response = _build_admin_create_user_email(
            cloudfront_url, code_param, username_param, display_username
        )
        event["response"] = response
        return event

    if trigger_source == "CustomMessage_ForgotPassword":
        cloudfront_url = _get_cloudfront_url()
        # Prefill the reset screen with the user's email. event["userName"] is
        # the pool's internal UUID (email is a sign-in ALIAS here, not the
        # username), so read the email attribute instead.
        email = _resolve_display_username(event, "")
        response = _build_forgot_password_email(cloudfront_url, code_param, email)
        event["response"] = response
        return event

    # All other triggers: use static templates (unchanged behavior)
    messages = MESSAGES.get(trigger_source)
    if messages:
        # Replace the code placeholder in the pre-rendered HTML
        rendered_email = messages["email_message"].replace(
            "{_code_block_}", _code_block(code_param)
        )
        event["response"] = {
            "emailSubject": messages["email_subject"],
            "emailMessage": rendered_email.replace("{####}", code_param).replace(
                "{username}", username_param
            ),
            "smsMessage": messages["sms_message"]
            .replace("{####}", code_param)
            .replace("{username}", username_param),
        }

    return event
