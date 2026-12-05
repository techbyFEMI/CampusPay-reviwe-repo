from enum import Enum

from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB


JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


class approles(str, Enum):
    Rep = "Rep"
    Student = "Student"
    Admin = "Admin"


class transferattemptstat(str, Enum):
    pending = "pending"
    success = "success"
    failed = "failed"


class payoutmode(str, Enum):
    exact_amount = "exact_amount"
    withdraw_all = "withdraw_all"


class payoutstatus(str, Enum):
    reserved = "reserved"
    pending = "pending"
    outcome_unknown = "outcome_unknown"
    succeeded = "succeeded"
    failed = "failed"
    reversed = "reversed"
    review_required = "review_required"


class accstatus(str, Enum):
    active = "Active"
    suspended = "Suspended"


class dva_provisioning_status(str, Enum):
    pending = "pending"
    assigned = "assigned"
    failed = "failed"
    review_required = "review_required"


class hookstate(str, Enum):
    processed = "Processed"
    failed = "Failed"
    duplicate = "Duplicate"


class paymentstat(str, Enum):
    pending = "pending"
    approved = "approved"
    failed = "failed"


class deliverystat(str, Enum):
    awaiting_delivery = "awaiting_delivery"
    delivered = "delivered"


class accounttype(str, Enum):
    student_wallet = "student_wallet"
    rep_available = "rep_available"
    rep_clearing = "rep_clearing"
    rep_payout_in_progress = "rep_payout_in_progress"
    platform_revenue = "platform_revenue"
    cashback_obligation = "cashback_obligation"
    external_paystack = "external_paystack"


class entrytype(str, Enum):
    debit = "debit"
    credit = "credit"


class kycstat(str, Enum):
    pending = "pending"
    verified = "verified"
    failed = "failed"


class provisioningstat(str, Enum):
    pending = "pending"
    auth_user_created = "auth_user_created"
    completed = "completed"
    cleanup_required = "cleanup_required"
