import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security_webhook import verify_paystack_signature
from app.repositories.webhooks import WebhookRepository
from app.providers.paystack.transactions import PaystackTransactionsClient
from app.services.errors import InvalidWebhookEventError
from app.services.webhook_service import PaystackWebhookService


logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/webhook/paystack")
async def paystack_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    raw_body = await request.body()
    signature = request.headers.get("paystack-signature")
    legacy_signature = request.headers.get("x-paystack-signature")
    if not verify_paystack_signature(raw_body, signature, legacy_signature):
        raise HTTPException(status_code=401, detail="Invalid Paystack signature")
    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Malformed JSON payload") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Malformed JSON payload")

    service = PaystackWebhookService(
        db,
        WebhookRepository(db),
        transaction_client=PaystackTransactionsClient(),
    )
    try:
        duplicate = await service.process_event(payload, raw_body)
    except InvalidWebhookEventError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Paystack webhook processing failed")
        raise HTTPException(status_code=500, detail="Webhook processing failed") from exc

    message = "Duplicate event acknowledged" if duplicate else "Event acknowledged"
    return JSONResponse(content={"message": message}, status_code=200)
