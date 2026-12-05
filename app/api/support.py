import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin import require_admin
from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.identity import users
from app.models.support_ticket import SupportTicket
from app.schemas.support_ticket import (
    SupportTicketAdminItem,
    SupportTicketCreate,
    SupportTicketCreated,
    SupportTicketStatusUpdate,
)
from app.services.email_service import (
    EmailDeliveryError,
    send_support_ticket_confirmation,
    send_support_ticket_notification,
)


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/support/tickets", tags=["customer support"])
admin_router = APIRouter(prefix="/api/admin/support-tickets", tags=["admin support"])


@router.post("", response_model=SupportTicketCreated, status_code=201)
async def create_support_ticket(
    payload: SupportTicketCreate,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(users, auth_user["user_id"])
    if user is None:
        raise HTTPException(status_code=404, detail="Your account could not be found.")

    ticket = SupportTicket(
        user_id=user.user_id,
        ticket_type=payload.ticket_type,
        category=payload.category,
        message=payload.message,
    )
    db.add(ticket)
    await db.commit()
    await db.refresh(ticket)

    email_sent = False
    if user.email:
        try:
            await send_support_ticket_confirmation(
                email=user.email,
                reference=ticket.ticket_id[:8].upper(),
                ticket_type=ticket.ticket_type,
                category=ticket.category,
            )
            email_sent = True
        except EmailDeliveryError:
            logger.exception("support_ticket_confirmation_email_failed ticket_id=%s", ticket.ticket_id)

    if settings.SUPPORT_EMAIL:
        try:
            await send_support_ticket_notification(
                ticket_id=ticket.ticket_id,
                ticket_type=ticket.ticket_type,
                category=ticket.category,
                message=ticket.message,
                customer_name=user.full_name,
                customer_email=user.email,
            )
        except EmailDeliveryError:
            logger.exception("support_ticket_admin_notification_failed ticket_id=%s", ticket.ticket_id)
    else:
        logger.warning("support_ticket_admin_notification_skipped: SUPPORT_EMAIL is not configured")

    return SupportTicketCreated(
        ticket_id=ticket.ticket_id,
        reference=ticket.ticket_id[:8].upper(),
        status="new",
        email_sent=email_sent,
    )


@admin_router.get("", response_model=list[SupportTicketAdminItem])
async def list_support_tickets(
    _admin: users = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    status: str | None = Query(default=None, pattern="^(new|in_progress|resolved)$"),
    limit: int = Query(default=100, ge=1, le=200),
):
    query = select(SupportTicket, users).join(users, users.user_id == SupportTicket.user_id)
    if status:
        query = query.where(SupportTicket.status == status)
    rows = (await db.execute(query.order_by(SupportTicket.created_at.desc()).limit(limit))).all()
    return [
        SupportTicketAdminItem(
            ticket_id=ticket.ticket_id,
            ticket_type=ticket.ticket_type,
            category=ticket.category,
            message=ticket.message,
            status=ticket.status,
            created_at=ticket.created_at,
            updated_at=ticket.updated_at,
            user_id=user.user_id,
            full_name=user.full_name,
            email=user.email,
            matric_number=user.matric_number,
        )
        for ticket, user in rows
    ]


@admin_router.patch("/{ticket_id}", response_model=SupportTicketAdminItem)
async def update_support_ticket(
    ticket_id: str,
    payload: SupportTicketStatusUpdate,
    _admin: users = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    ticket = await db.get(SupportTicket, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Support ticket not found.")
    ticket.status = payload.status
    ticket.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(ticket)
    user = await db.get(users, ticket.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Ticket owner could not be found.")
    return SupportTicketAdminItem(
        ticket_id=ticket.ticket_id,
        ticket_type=ticket.ticket_type,
        category=ticket.category,
        message=ticket.message,
        status=ticket.status,
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
        user_id=user.user_id,
        full_name=user.full_name,
        email=user.email,
        matric_number=user.matric_number,
    )
