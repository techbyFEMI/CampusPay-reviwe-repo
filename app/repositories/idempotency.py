"""Persistence for idempotent command responses."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert

from app.models.idempotency import IdempotencyKey


class IdempotencyRepository:
    REQUEST_CLAIM_TTL = timedelta(minutes=5)

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, caller_user_id: str, key: str) -> IdempotencyKey | None:
        result = await self.session.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.caller_user_id == caller_user_id,
                IdempotencyKey.idempotency_key == key,
            )
        )
        return result.scalar_one_or_none()

    def add(self, record: IdempotencyKey) -> None:
        self.session.add(record)

    async def claim_payout_request(
        self,
        caller_user_id: str,
        key: str,
        payload_hash: str,
        claim_token: str,
    ) -> bool:
        """Claim an idempotency key before making external Paystack calls.

        A stale preparation claim may be replaced after five minutes. Claims
        with a different payload or a completed payout are never overwritten.
        """
        now = datetime.now(timezone.utc)
        body = {"workflow_state": "processing", "claim_token": claim_token}
        statement = insert(IdempotencyKey).values(
            caller_user_id=caller_user_id,
            idempotency_key=key,
            payload_hash=payload_hash,
            response_body=body,
            response_status=202,
            created_at=func.now(),
        )
        statement = statement.on_conflict_do_update(
            index_elements=[
                IdempotencyKey.caller_user_id,
                IdempotencyKey.idempotency_key,
            ],
            set_={
                "payload_hash": payload_hash,
                "response_body": body,
                "response_status": 202,
                "created_at": func.now(),
            },
            where=and_(
                IdempotencyKey.payload_hash == payload_hash,
                IdempotencyKey.response_body["workflow_state"].as_string()
                == "processing",
                IdempotencyKey.created_at < now - self.REQUEST_CLAIM_TTL,
            ),
        ).returning(IdempotencyKey.id)
        result = await self.session.execute(statement)
        claimed_id = result.scalar_one_or_none()
        if claimed_id is None:
            await self.session.rollback()
            return False
        await self.session.commit()
        return True

    async def release_payout_request_claim(
        self, caller_user_id: str, key: str, claim_token: str
    ) -> bool:
        """Release only the caller's still-unconsumed preparation claim."""
        result = await self.session.execute(
            delete(IdempotencyKey).where(
                IdempotencyKey.caller_user_id == caller_user_id,
                IdempotencyKey.idempotency_key == key,
                IdempotencyKey.response_body["workflow_state"].as_string()
                == "processing",
                IdempotencyKey.response_body["claim_token"].as_string()
                == claim_token,
            )
        )
        await self.session.commit()
        return bool(result.rowcount)
