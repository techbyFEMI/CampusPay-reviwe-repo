"""Transactional mail delivery through the Resend HTTP API."""

from html import escape

import httpx

from app.core.config import settings


class EmailDeliveryError(RuntimeError):
    pass


async def send_email(*, to: str, subject: str, html: str, text: str) -> None:
    if not settings.RESEND_API_KEY:
        raise EmailDeliveryError("Transactional email is not configured.")
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            response = await client.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {settings.RESEND_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "from": settings.RESEND_FROM_EMAIL,
                    "to": [to],
                    "subject": subject,
                    "html": html,
                    "text": text,
                },
            )
        except httpx.HTTPError as exc:
            raise EmailDeliveryError("Could not reach the email delivery service.") from exc
    if response.is_error:
        raise EmailDeliveryError("The email delivery service rejected the message.")


async def send_rep_invitation(*, email: str, link: str) -> None:
    safe_link = escape(link, quote=True)
    safe_email = escape(email)
    await send_email(
        to=email,
        subject="Complete your CampusPay representative setup",
        text=(
            "You have been invited to set up a CampusPay representative account. "
            f"Open this one-time link within 48 hours: {link}\n\n"
            "If you were not expecting this invitation, you can ignore this email."
        ),
        html=(
            '<div style="background:#f3f6fb;padding:36px 16px;font-family:Arial,sans-serif;color:#152033">'
            '<div style="max-width:560px;margin:auto;background:#fff;border-radius:20px;padding:36px">'
            '<div style="font-size:13px;font-weight:700;letter-spacing:.12em;color:#2458dc">CAMPUSPAY</div>'
            '<h1 style="font-size:26px;margin:22px 0 12px">Finish setting up your rep account</h1>'
            f'<p style="color:#5b667a;line-height:1.6">This invitation was sent to {safe_email}. '
            'Use the secure link below to enter your account details and choose your password.</p>'
            f'<p style="margin:28px 0"><a href="{safe_link}" style="display:inline-block;background:#2458dc;color:#fff;'
            'padding:14px 22px;border-radius:10px;text-decoration:none;font-weight:700">Complete setup</a></p>'
            '<p style="font-size:13px;color:#68758a;line-height:1.6">This link expires in 48 hours and can only be used once. '
            'If you did not expect this invitation, ignore this message.</p></div></div>'
        ),
    )


async def send_support_ticket_confirmation(
    *, email: str, reference: str, ticket_type: str, category: str | None
) -> None:
    safe_reference = escape(reference)
    friendly_type = "complaint" if ticket_type == "complaint" else "improvement suggestion"
    category_label = {
        "payments": "payments",
        "wallet": "wallet",
        "account_access": "account access",
        "orders_and_vendors": "orders and vendors",
        "app_issue": "the app",
        "other": "another issue",
    }.get(category, "")
    category_text = f" about {category_label}" if category_label else ""
    await send_email(
        to=email,
        subject=f"We received your CampusPay {friendly_type}",
        text=(
            f"We received your {friendly_type}{category_text}. Your reference is CP-{reference}.\n\n"
            "Our team will review your message. You can reply to this email if you need to add context."
        ),
        html=(
            '<div style="background:#f3f6fb;padding:36px 16px;font-family:Arial,sans-serif;color:#152033">'
            '<div style="max-width:560px;margin:auto;background:#fff;border-radius:20px;padding:36px">'
            '<div style="font-size:13px;font-weight:700;letter-spacing:.12em;color:#2458dc">CAMPUSPAY</div>'
            '<h1 style="font-size:24px;margin:22px 0 12px">We received your message</h1>'
            f'<p style="color:#5b667a;line-height:1.6">Your {escape(friendly_type)}{escape(category_text)} is with our support team. '
            'We’ll review it and follow up if we need more information.</p>'
            f'<p style="margin:24px 0;padding:14px;background:#f3f6fb;border-radius:10px">Reference: '
            f'<strong>CP-{safe_reference}</strong></p>'
            '<p style="font-size:13px;color:#68758a;line-height:1.6">Thanks for helping us improve CampusPay.</p>'
            '</div></div>'
        ),
    )


async def send_support_ticket_notification(
    *,
    ticket_id: str,
    ticket_type: str,
    category: str | None,
    message: str,
    customer_name: str,
    customer_email: str | None,
) -> bool:
    """Notify the configured support inbox about a newly created ticket."""
    if not settings.SUPPORT_EMAIL:
        return False

    reference = ticket_id[:8].upper()
    friendly_type = "Complaint" if ticket_type == "complaint" else "Improvement suggestion"
    category_label = {
        "payments": "Payments",
        "wallet": "Wallet",
        "account_access": "Account access",
        "orders_and_vendors": "Orders and vendors",
        "app_issue": "App issue",
        "other": "Other",
    }.get(category, "No category")
    safe_message = escape(message)
    safe_name = escape(customer_name)
    safe_email = escape(customer_email or "Not provided")
    dashboard_url = f"{settings.PUBLIC_APP_URL.rstrip('/')}/admin"
    safe_dashboard_url = escape(dashboard_url, quote=True)
    await send_email(
        to=settings.SUPPORT_EMAIL,
        subject=f"New CampusPay support ticket · CP-{reference}",
        text=(
            f"A new {friendly_type.lower()} was submitted.\n"
            f"Reference: CP-{reference}\nCategory: {category_label}\n"
            f"From: {customer_name} ({customer_email or 'email not provided'})\n\n"
            f"{message}\n\nOpen the admin dashboard: {dashboard_url}"
        ),
        html=(
            '<div style="background:#f3f6fb;padding:36px 16px;font-family:Arial,sans-serif;color:#152033">'
            '<div style="max-width:620px;margin:auto;background:#fff;border-radius:18px;padding:32px">'
            '<div style="font-size:13px;font-weight:700;letter-spacing:.12em;color:#2458dc">CAMPUSPAY SUPPORT</div>'
            f'<h1 style="font-size:24px;margin:20px 0 8px">New {escape(friendly_type.lower())}</h1>'
            f'<p style="color:#5b667a">Reference: <strong>CP-{escape(reference)}</strong> · {escape(category_label)}</p>'
            '<div style="background:#f3f6fb;padding:18px;border-radius:10px;line-height:1.6;white-space:pre-wrap">'
            f'{safe_message}</div>'
            f'<p style="color:#5b667a;line-height:1.6">From: {safe_name} · {safe_email}</p>'
            f'<p style="margin:24px 0 8px"><a href="{safe_dashboard_url}" style="display:inline-block;background:#2458dc;color:#fff;'
            'padding:12px 18px;border-radius:9px;text-decoration:none;font-weight:700">Open admin dashboard</a></p>'
            '</div></div>'
        ),
    )
    return True


async def send_admin_alert(*, subject: str, summary: str, details: str) -> bool:
    if not settings.ADMIN_ALERT_EMAIL:
        return False
    await send_email(
        to=settings.ADMIN_ALERT_EMAIL,
        subject=subject,
        text=f"{summary}\n\n{details}",
        html=(
            '<div style="font-family:Arial,sans-serif;max-width:640px;margin:auto;color:#172033">'
            '<p style="color:#b45309;font-weight:700">CAMPUSPAY SECURITY ALERT</p>'
            f'<h1 style="font-size:22px">{escape(summary)}</h1>'
            f'<pre style="white-space:pre-wrap;background:#f4f6fa;padding:18px;border-radius:10px">{escape(details)}</pre>'
            '<p style="color:#667085">Review this event in the CampusPay admin dashboard.</p></div>'
        ),
    )
    return True
