"""Compatibility imports for the original single-file model module.

New model definitions live in focused domain modules. Existing callers can keep
importing from ``app.models.models`` while they are migrated incrementally.
Importing each module here also registers every table on ``Base.metadata`` for
Alembic and ``create_all``.
"""

from app.core.database import Base
from app.models.catalog import products
from app.models.enums import (
    JSON_TYPE,
    accstatus,
    accounttype,
    approles,
    deliverystat,
    dva_provisioning_status,
    entrytype,
    hookstate,
    kycstat,
    paymentstat,
    payoutmode,
    payoutstatus,
    provisioningstat,
    transferattemptstat,
)
from app.models.identity import accounts, departments, rosters, users
from app.models.feature_flags import FeatureFlag, FeatureFlagAudit
from app.models.idempotency import IdempotencyKey
from app.models.ledger import Journal, JournalEntry, LedgerAccount
from app.models.orders import TransferAttempt, orders
from app.models.payout import RepPayout
from app.models.provisioning import AccountProvisioning
from app.models.notifications import Notification, PushDelivery, PushSubscription
from app.models.wallet import wallets
from app.models.webhooks import webhook_events
from app.models.admin import ApiRequestMetric, ApiRequestFailure, AdminAlert, RepInvitation
from app.models.support_ticket import SupportTicket

__all__ = [
    "Base",
    "JSON_TYPE",
    "accounts",
    "accstatus",
    "accounttype",
    "AccountProvisioning",
    "AdminAlert",
    "ApiRequestFailure",
    "ApiRequestMetric",
    "approles",
    "departments",
    "deliverystat",
    "dva_provisioning_status",
    "entrytype",
    "FeatureFlag",
    "FeatureFlagAudit",
    "hookstate",
    "IdempotencyKey",
    "Journal",
    "JournalEntry",
    "kycstat",
    "LedgerAccount",
    "orders",
    "paymentstat",
    "payoutmode",
    "payoutstatus",
    "RepPayout",
    "Notification",
    "PushDelivery",
    "PushSubscription",
    "provisioningstat",
    "transferattemptstat",
    "products",
    "rosters",
    "RepInvitation",
    "SupportTicket",
    "TransferAttempt",
    "users",
    "wallets",
    "webhook_events",
]
