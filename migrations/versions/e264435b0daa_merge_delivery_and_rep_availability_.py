"""merge delivery and rep availability migrations

Revision ID: e264435b0daa
Revises: 7a9c1d4e6b20, e5b1f2a9c308
Create Date: 2026-10-28 22:53:52.606753

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e264435b0daa'
down_revision: Union[str, Sequence[str], None] = ('7a9c1d4e6b20', 'e5b1f2a9c308')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
