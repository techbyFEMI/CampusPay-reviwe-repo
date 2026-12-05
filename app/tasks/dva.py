"""Background execution for durable DVA assignment requests."""

import logging

from app.core.database import sessionLocal
from app.repositories.accounts import AccountRepository
from app.repositories.user import UserRepository
from app.services.dva_provisioning_service import DVAProvisioningService


logger = logging.getLogger(__name__)


async def process_dva_assignment(user_id: str) -> None:
    """Process one queued assignment using a task-owned database session.

    The queue marker lives on the account row. If a deployment interrupts the
    task before it claims that marker, the next backend login can schedule it
    again. Once claimed, retries are suppressed because Paystack may have
    accepted the request even if the task did not receive its response.
    """
    async with sessionLocal() as session:
        try:
            user = await UserRepository(session).get_user_by_id(user_id)
            if user is None:
                logger.error("queued_dva_user_not_found", extra={"user_id": user_id})
                return
            service = DVAProvisioningService(session, AccountRepository(session))
            await service.process_queued_assignment(user)
        except Exception:
            await session.rollback()
            logger.exception("queued_dva_assignment_failed", extra={"user_id": user_id})
