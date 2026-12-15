"""Tables for the AI Search Score internal app (queue + cleanup)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db import Base


class AssSubmission(Base):
    __tablename__ = "ass_submissions"
    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="new")  # new | cleaned | ready
    source: Mapped[str] = mapped_column(String(300), default="Manual")
    source_id: Mapped[str] = mapped_column(String(120), default="")
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    brand_name: Mapped[str] = mapped_column(String(200), default="")
    domain: Mapped[str] = mapped_column(String(300), default="")
    raw_url: Mapped[str] = mapped_column(String(600), default="")
    path_note: Mapped[str] = mapped_column(String(300), default="")
    scope: Mapped[str] = mapped_column(String(10), default="domain")  # domain | path
    search_names: Mapped[list] = mapped_column(JSON, default=list)
    ambiguous: Mapped[bool] = mapped_column(Boolean, default=False)
    category: Mapped[str] = mapped_column(String(80), default="")
    country: Mapped[str] = mapped_column(String(2), default="")
    country_detected: Mapped[str] = mapped_column(String(2), default="")
    country_share: Mapped[int | None] = mapped_column(Integer, nullable=True)
    worldwide: Mapped[bool] = mapped_column(Boolean, default=False)
    site_audit_project_id: Mapped[str] = mapped_column(String(30), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    competitors_raw: Mapped[str] = mapped_column(Text, default="")
    duplicate_of_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    already_in_queue_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    competitors = relationship(
        "AssCompetitor", cascade="all, delete-orphan", order_by="AssCompetitor.position",
        lazy="selectin",
    )


class AssCompetitor(Base):
    __tablename__ = "ass_competitors"
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("ass_submissions.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(200), default="")
    domain: Mapped[str] = mapped_column(String(300), default="")
    search_names: Mapped[list] = mapped_column(JSON, default=list)
    ambiguous: Mapped[bool] = mapped_column(Boolean, default=False)
    category: Mapped[str] = mapped_column(String(80), default="")
    source: Mapped[str] = mapped_column(String(30), default="manual")  # url | manual
    raw_fragment: Mapped[str] = mapped_column(String(400), default="")
    is_alternative: Mapped[bool] = mapped_column(Boolean, default=False)


class AssMappingProfile(Base):
    __tablename__ = "ass_mapping_profiles"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    headers: Mapped[list] = mapped_column(JSON, default=list)
    mapping: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AssJob(Base):
    __tablename__ = "ass_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(30), default="detect_country")
    status: Mapped[str] = mapped_column(String(12), default="running")  # running | done | error
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AssImport(Base):
    """An uploaded CSV, kept in the DB (not on disk)."""
    __tablename__ = "ass_imports"
    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(200), default="")
    data: Mapped[bytes] = mapped_column(LargeBinary)
    headers: Mapped[list] = mapped_column(JSON, default=list)
    mapping: Mapped[dict] = mapped_column(JSON, default=dict)
    profile_name: Mapped[str] = mapped_column(String(120), default="")
    created_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    committed: Mapped[bool] = mapped_column(Boolean, default=False)


class AssSuggestion(Base):
    """A suggested fix for a submission (from the pre-flight check or later checks)."""
    __tablename__ = "ass_suggestions"
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("ass_submissions.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))  # domain | country | ambiguity | ai_answers | size | path | competitor
    severity: Mapped[str] = mapped_column(String(10), default="medium")  # high | medium | low
    title: Mapped[str] = mapped_column(String(300))
    evidence: Mapped[str] = mapped_column(Text, default="")
    fix: Mapped[str] = mapped_column(Text, default="")
    action: Mapped[dict] = mapped_column(JSON, default=dict)  # {} = advice only; else {"type": ..., ...}
    status: Mapped[str] = mapped_column(String(12), default="open")  # open | applied | dismissed
    source: Mapped[str] = mapped_column(String(60), default="pre-flight 11 Dec")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resolved_by: Mapped[str] = mapped_column(String(200), default="")


class AssVerdict(Base):
    """Pre-flight verdict per submission."""
    __tablename__ = "ass_verdicts"
    submission_id: Mapped[int] = mapped_column(ForeignKey("ass_submissions.id", ondelete="CASCADE"), primary_key=True)
    verdict: Mapped[str] = mapped_column(String(10))  # safe | caveats | weak | fix
    summary: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AssCustomPrompts(Base):
    """Brand Radar custom-prompts run per submission (one row per submission)."""
    __tablename__ = "ass_custom_prompts"
    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("ass_submissions.id", ondelete="CASCADE"), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(12), default="none")  # none|creating|running|chatgpt_done|done|no_aio|error
    report_id: Mapped[str] = mapped_column(String(60), default="")
    report_url: Mapped[str] = mapped_column(String(300), default="")
    country: Mapped[str] = mapped_column(String(2), default="")
    prompts: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    created_by: Mapped[str] = mapped_column(String(200), default="")
    chatgpt_answers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    aio_answers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    chatgpt_disabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    aio_disabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str] = mapped_column(Text, default="")  # e.g. "Worldwide submission: ran in US"
