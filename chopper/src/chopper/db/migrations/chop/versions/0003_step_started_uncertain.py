"""step_result outcomes started and uncertain (B23, DB.md D34)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-21

"""
from typing import Sequence, Union

from alembic import op

revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _outcomes(values: str) -> None:
    with op.batch_alter_table('step_result', recreate='always', table_kwargs={'sqlite_strict': True}) as batch_op:
        batch_op.drop_constraint('outcome', type_='check')
        batch_op.create_check_constraint('outcome', f"outcome IN ({values})")


def upgrade() -> None:
    _outcomes("'passed', 'failed', 'skipped', 'started', 'uncertain'")


def downgrade() -> None:
    op.execute("UPDATE step_result SET outcome = 'failed' WHERE outcome IN ('started', 'uncertain')")
    _outcomes("'passed', 'failed', 'skipped'")
