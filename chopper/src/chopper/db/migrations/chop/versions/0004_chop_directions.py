"""the user's directions for a Chop (B26, DB.md D36)

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-24

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('chop', sa.Column('directions', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('chop', 'directions')
