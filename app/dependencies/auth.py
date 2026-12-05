"""Dependency factories for authentication use cases."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.provisioning import ProvisioningRepository
from app.repositories.accounts import AccountRepository
from app.repositories.roster import RosterRepository
from app.repositories.user import UserRepository
from app.repositories.wallet import WalletRepository
from app.services.auth.account_provisioning_service import AccountProvisioningService
from app.services.auth.reconciliation_service import ProvisioningReconciliationService
from app.services.auth.rep_bootstrap_service import RepBootstrapService
from app.services.auth.roster_service import RosterService
from app.services.auth.student_claim_service import StudentClaimService
from app.services.auth.session_service import AuthSessionService
from app.services.dva_provisioning_service import DVAProvisioningService
from app.services.dva_reconciliation_service import DVAReconciliationService


def get_account_provisioning_service(db: AsyncSession) -> AccountProvisioningService:
    return AccountProvisioningService(
        session=db,
        provisioning_repository=ProvisioningRepository(db),
        roster_repository=RosterRepository(db),
        user_repository=UserRepository(db),
        wallet_repository=WalletRepository(db),
    )


def get_roster_service(db: AsyncSession) -> RosterService:
    return RosterService(
        session=db,
        roster_repository=RosterRepository(db),
        user_repository=UserRepository(db),
    )


def get_auth_session_service(db: AsyncSession) -> AuthSessionService:
    return AuthSessionService(UserRepository(db))


def get_rep_bootstrap_service(db: AsyncSession) -> RepBootstrapService:
    return RepBootstrapService(
        account_provisioning_service=get_account_provisioning_service(db),
    )


def get_student_claim_service(db: AsyncSession) -> StudentClaimService:
    return StudentClaimService(
        account_provisioning_service=get_account_provisioning_service(db),
        dva_provisioning_service=DVAProvisioningService(
            db, AccountRepository(db)
        ),
    )


def get_provisioning_reconciliation_service(
    db: AsyncSession,
) -> ProvisioningReconciliationService:
    return ProvisioningReconciliationService(
        account_provisioning_service=get_account_provisioning_service(db),
    )


def get_dva_reconciliation_service(db: AsyncSession) -> DVAReconciliationService:
    return DVAReconciliationService(
        session=db,
        account_repository=AccountRepository(db),
        user_repository=UserRepository(db),
    )
