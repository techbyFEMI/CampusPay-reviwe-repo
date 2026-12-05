class UserNotFoundError(Exception):
    """The authenticated user has no CampusPay profile."""


class NotificationNotFoundError(Exception):
    """The requested notification or push subscription is not visible to the user."""


class UserDepartmentNotFoundError(Exception):
    """The authenticated student's CampusPay profile has no department."""


class AccessDeniedError(Exception):
    """The user is not allowed to perform the requested action."""


class ProductNotFoundError(Exception):
    """The requested product does not exist or is unavailable."""


class ProductOwnershipError(Exception):
    """The user does not own the requested product."""


class OrderNotFoundError(Exception):
    """The requested order does not exist."""


class InsufficientWalletBalanceError(Exception):
    """The student wallet does not contain enough funds for the order."""


class LedgerBalanceMismatchError(Exception):
    """The transitional wallet projection does not match its ledger account."""


class InsufficientRepProceedsError(Exception):
    """The rep's available proceeds cannot cover the transfer and its costs."""


class PayoutIdempotencyConflictError(Exception):
    """A payout idempotency key was reused with different payout details."""


class PayoutRequestInProgressError(Exception):
    """Another request currently owns this payout idempotency key."""


class PayoutNotFoundError(Exception):
    """A payout does not exist or is not visible to the requesting rep."""


class PayoutConfirmationMismatchError(Exception):
    """The account or quote changed after the rep reviewed the payout quote."""


class InvalidQRTokenError(Exception):
    """The supplied delivery QR token is invalid or belongs to another order."""


class InvalidDeliveryCodeError(Exception):
    """The supplied 6-digit delivery code is incorrect or missing for this order."""


class InvalidOrderStateError(Exception):
    """The requested action is invalid for the order's current state."""


class InvalidTransactionPinError(Exception):
    """The student has not configured a PIN or supplied the correct PIN."""


class IdempotencyConflictError(Exception):
    """An idempotency key was reused with a different request payload."""


class InvalidWebhookEventError(Exception):
    """A verified provider webhook payload is malformed or cannot be applied."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code
