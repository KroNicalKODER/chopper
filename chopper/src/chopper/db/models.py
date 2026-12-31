"""Chop DB models (data/chopper.db). Source of truth for the schema; see docs/DB.md."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, Integer, MetaData, Text, UniqueConstraint
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# STRICT tables only accept INTEGER/REAL/TEXT/BLOB/ANY (DB.md D15).
compiles(JSON, "sqlite")(lambda *_a, **_k: "TEXT")
compiles(Boolean, "sqlite")(lambda *_a, **_k: "INTEGER")

STRICT = {"sqlite_strict": True}


def new_id() -> str:
    return str(uuid.uuid4())


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _in(col: str, values: tuple[Any, ...]) -> CheckConstraint:
    return CheckConstraint(f"{col} IN ({', '.join(repr(v) for v in values)})", name=col)


def _bool(col: str) -> CheckConstraint:
    return _in(col, (0, 1))


def _json(col: str) -> CheckConstraint:
    return CheckConstraint(f"{col} IS NULL OR json_valid({col})", name=f"{col}_json")


def _json_col(nullable: bool = False) -> Any:
    return mapped_column(JSON(none_as_null=True), nullable=nullable)


VERSION_STATUS = ("draft", "verified", "retired")
CREATED_BY = ("recorder", "repair", "human")
SURFACES = ("desktop", "browser", "terminal")
RUN_STATES = ("created", "awaiting_approval", "running", "waiting", "failed", "cancelled", "completed")
OUTCOMES = ("passed", "failed", "skipped", "started", "uncertain")  # started: written before the step runs (B23)
ASSIST_KINDS = ("diagnose", "propose_repair", "guide", "answer")


# Named constraints let Alembic batch mode rebuild SQLite tables (D7).
NAMING = {
    "pk": "pk_%(table_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class Chop(Base):
    __tablename__ = "chop"
    __table_args__ = (STRICT,)
    id: Mapped[str] = mapped_column(Text, primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(Text, unique=True)
    title: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now)
    directions: Mapped[str | None] = mapped_column(Text)  # the user's "any directions for Chopper?" (D36)


class ChopVersion(Base):
    __tablename__ = "chop_version"
    __table_args__ = (
        UniqueConstraint("chop_id", "version"),
        _in("status", VERSION_STATUS),
        _in("created_by", CREATED_BY),
        STRICT,
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True, default=new_id)
    chop_id: Mapped[str] = mapped_column(ForeignKey("chop.id"))
    version: Mapped[int] = mapped_column(Integer)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("chop_version.id"))
    status: Mapped[str] = mapped_column(Text, default="draft")
    created_by: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now)
    side_by_side: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # 1: proven beside another run (D45)


class Step(Base):
    __tablename__ = "step"
    __table_args__ = (
        UniqueConstraint("chop_version_id", "ordinal"),
        UniqueConstraint("chop_version_id", "step_key"),
        _in("surface", SURFACES),
        _json("target"), _json("inputs"), _json("preconditions"), _json("postconditions"),
        _bool("idempotent"),
        STRICT,
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True, default=new_id)
    chop_version_id: Mapped[str] = mapped_column(ForeignKey("chop_version.id"))
    step_key: Mapped[str] = mapped_column(Text)
    ordinal: Mapped[int] = mapped_column(Integer)
    surface: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    target: Mapped[dict[str, Any]] = _json_col()
    inputs: Mapped[dict[str, Any]] = _json_col()  # $vault / $param refs only, never values
    preconditions: Mapped[dict[str, Any] | None] = _json_col(nullable=True)
    postconditions: Mapped[dict[str, Any] | None] = _json_col(nullable=True)
    idempotent: Mapped[bool] = mapped_column(Boolean)


class Run(Base):
    __tablename__ = "run"
    __table_args__ = (_in("state", RUN_STATES), _json("params"), STRICT)
    id: Mapped[str] = mapped_column(Text, primary_key=True, default=new_id)
    chop_version_id: Mapped[str] = mapped_column(ForeignKey("chop_version.id"))
    state: Mapped[str] = mapped_column(Text, default="created")
    agent: Mapped[str | None] = mapped_column(Text)  # assisting adapter id, NULL = unattended (D12)
    params: Mapped[dict[str, Any] | None] = _json_col(nullable=True)  # D13
    owner_pid: Mapped[int | None] = mapped_column(Integer)  # server process that runs it (D20)
    started_at: Mapped[str | None] = mapped_column(Text)
    ended_at: Mapped[str | None] = mapped_column(Text)


class StepResult(Base):
    __tablename__ = "step_result"
    __table_args__ = (_in("outcome", OUTCOMES), _json("error"), _json("evidence"), STRICT)
    id: Mapped[str] = mapped_column(Text, primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("run.id"))
    step_id: Mapped[str] = mapped_column(ForeignKey("step.id"))
    outcome: Mapped[str] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[dict[str, Any] | None] = _json_col(nullable=True)
    evidence: Mapped[list[str] | None] = _json_col(nullable=True)  # artifact paths (D4)


class AgentAssist(Base):
    """One request/response exchange with the assisting agent during a run (D14)."""
    __tablename__ = "agent_assist"
    __table_args__ = (_in("kind", ASSIST_KINDS), _json("request"), _json("response"), STRICT)
    id: Mapped[str] = mapped_column(Text, primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("run.id"))
    step_result_id: Mapped[str | None] = mapped_column(ForeignKey("step_result.id"))
    agent: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    request: Mapped[dict[str, Any]] = _json_col()  # exactly what crossed the redaction boundary
    response: Mapped[dict[str, Any] | None] = _json_col(nullable=True)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now)


class Repair(Base):
    __tablename__ = "repair"
    __table_args__ = (_json("diff"), _bool("validated"), STRICT)
    id: Mapped[str] = mapped_column(Text, primary_key=True, default=new_id)
    step_result_id: Mapped[str] = mapped_column(ForeignKey("step_result.id"))
    assist_id: Mapped[str | None] = mapped_column(ForeignKey("agent_assist.id"))
    from_version_id: Mapped[str] = mapped_column(ForeignKey("chop_version.id"))
    to_version_id: Mapped[str | None] = mapped_column(ForeignKey("chop_version.id"))
    diff: Mapped[dict[str, Any]] = _json_col()
    proposed_by: Mapped[str] = mapped_column(Text)
    validated: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[str] = mapped_column(Text, default=utc_now)


class AuditEvent(Base):
    __tablename__ = "audit_event"
    __table_args__ = (_json("detail"), STRICT)
    id: Mapped[str] = mapped_column(Text, primary_key=True, default=new_id)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("run.id"))
    kind: Mapped[str] = mapped_column(Text)
    detail: Mapped[dict[str, Any]] = _json_col()
    at: Mapped[str] = mapped_column(Text, default=utc_now)
