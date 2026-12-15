from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Req(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompetitorIn(_Req):
    name: str = Field(default="", max_length=200)
    domain: str = Field(default="", max_length=300)
    search_names: list[str] = Field(default_factory=list, max_length=6)
    ambiguous: bool = False
    category: str = Field(default="", max_length=80)
    source: str = Field(default="manual", max_length=30)
    raw_fragment: str = Field(default="", max_length=400)
    is_alternative: bool = False


class SubmissionSave(_Req):
    brand_name: str = Field(default="", max_length=200)
    domain: str = Field(default="", max_length=300)
    scope: Literal["domain", "path"] = "domain"
    path_note: str = Field(default="", max_length=300)
    search_names: list[str] = Field(default_factory=list, max_length=6)
    ambiguous: bool = False
    category: str = Field(default="", max_length=80)
    country: str = Field(default="", max_length=2)
    worldwide: bool = False
    site_audit_project_id: str = Field(default="", max_length=30, pattern=r"^\d*$")
    notes: str = Field(default="", max_length=4000)
    competitors: list[CompetitorIn] = Field(default_factory=list, max_length=40)
    mark_ready: bool = False
    confirm_few: bool = False


class SubmissionCreate(_Req):
    brand_name: str = Field(default="", max_length=200)
    site_url: str = Field(min_length=1, max_length=600)
    competitors_text: str = Field(default="", max_length=6000)


class Mapping(_Req):
    site_url: str | None = None
    competitors: str | None = None
    submitted_at: str | None = None
    source_id: str | None = None
    brand_name: str | None = None


class ParseReq(_Req):
    mapping: Mapping
    profile_name: str = Field(default="", max_length=120)


class CommitReq(_Req):
    include_rows: list[int] = Field(default_factory=list, max_length=500)
