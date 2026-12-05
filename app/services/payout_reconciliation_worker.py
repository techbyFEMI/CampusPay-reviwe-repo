"""Durably reconcile completed transfers whose Paystack fee posts later."""

import asyncio
import logging

from app.core.config import settings
from app.providers.paystack.transfers import (
    PaystackTransferOutcomeUnknownError,
    PaystackTransferRejectedError,
    PaystackTransfersClient,
)
from app.repositories.idempotency import IdempotencyRepository
from app.repositories.ledger import LedgerRepository
from app.repositories.payouts import PayoutRepository
from app.repositories.user import UserRepository
from app.services.payout_service import PayoutService
from app.services.payout_workflow_service import PayoutWorkflowService


logger = logging.getLogger(__name__)
_BATCH_SIZE = 10
_POLL_SECONDS = 60


class PayoutReconciliationWorker:
    """Retry provider-ledger reconciliation from durable payout rows.

    The pending fee state is stored in ``rep_payouts``. If the process restarts,
    the next worker iteration picks it up again. Reconciliation itself locks the
    payout row and posts a deterministic journal, so repeated workers cannot
    settle the same reservation twice.
    """

    def __init__(self, session_factory):
        self.session_factory = session_factory

    async def run_forever(self) -> None:
        while True:
            try:
                processed = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("payout_reconciliation_worker_iteration_failed")
                processed = False
            await asyncio.sleep(1 if processed else _POLL_SECONDS)

    async def run_once(self) -> bool:
        if not settings.PAYSTACK_SECRET_KEY:
            return False
        async with self.session_factory() as session:
            payout_ids = await PayoutRepository(
                session
            ).list_fee_reconciliation_candidates(limit=_BATCH_SIZE)
            await session.rollback()

        settled_any = False
        for payout_id in payout_ids:
            async with self.session_factory() as session:
                payout_repository = PayoutRepository(session)
                ledger_repository = LedgerRepository(session)
                workflow = PayoutWorkflowService(
                    payout_service=PayoutService(
                        session=session,
                        payout_repository=payout_repository,
                        idempotency_repository=IdempotencyRepository(session),
                        ledger_repository=ledger_repository,
                        user_repository=UserRepository(session),
                    ),
                    provider=PaystackTransfersClient(),
                    payout_repository=payout_repository,
                    idempotency_repository=IdempotencyRepository(session),
                    ledger_repository=ledger_repository,
                    user_repository=UserRepository(session),
                )
                try:
                    result = await workflow.reconcile_pending_provider_fee(payout_id)
                except (PaystackTransferOutcomeUnknownError, PaystackTransferRejectedError):
                    await session.rollback()
                    logger.info(
                        "payout_fee_reconciliation_unavailable payout_id=%s",
                        payout_id,
                    )
                except Exception:
                    await session.rollback()
                    logger.exception(
                        "payout_fee_reconciliation_failed payout_id=%s", payout_id
                    )
                else:
                    if result.get("result") == "settled":
                        settled_any = True
                        logger.info(
                            "payout_fee_reconciled payout_id=%s", payout_id
                        )
        return settled_any
