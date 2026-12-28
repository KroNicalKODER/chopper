"""Vault DB models (data/vault.db, DB.md D9-D11). Only the Chopper app's Vault view writes here (db/vault_store.py)."""
from __future__ import annotations

from sqlalchemy import LargeBinary, MetaData, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .models import NAMING, STRICT, _in, new_id, utc_now


class VaultBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class VaultItem(VaultBase):
    __tablename__ = "vault_item"
    __table_args__ = (_in("category", ("personal", "credential")), STRICT)
    id: Mapped[str] = mapped_column(Text, primary_key=True, default=new_id)
    key: Mapped[str] = mapped_column(Text, unique=True)  # visible to models
    label: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text, default="personal")
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)  # DPAPI (D10)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now)
    updated_at: Mapped[str] = mapped_column(Text, default=utc_now, onupdate=utc_now)
