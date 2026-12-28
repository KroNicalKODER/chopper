"""vault_item.category may be 'credential' (DB.md D30)

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-14

SQLite cannot alter a CHECK: the table is rebuilt (STRICT kept), rows copied.
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = """CREATE TABLE vault_item_new (
    id TEXT NOT NULL, key TEXT NOT NULL, label TEXT NOT NULL, category TEXT NOT NULL, ciphertext BLOB NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    CONSTRAINT ck_vault_item_category CHECK (category IN ({cats})),
    CONSTRAINT pk_vault_item PRIMARY KEY (id), CONSTRAINT uq_vault_item_key UNIQUE (key)) STRICT"""


def _rebuild(cats: str) -> None:
    op.execute(_TABLE.format(cats=cats))
    op.execute("INSERT INTO vault_item_new SELECT id, key, label, category, ciphertext, created_at, updated_at "
               "FROM vault_item")
    op.execute("DROP TABLE vault_item")
    op.execute("ALTER TABLE vault_item_new RENAME TO vault_item")


def upgrade() -> None:
    _rebuild("'personal', 'credential'")


def downgrade() -> None:
    op.execute("DELETE FROM vault_item WHERE category = 'credential'")
    _rebuild("'personal'")
