"""Grounded descriptions and per-proposal checks; models never choose scores."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from app.schemas.api_models import UTCModel


class VisualFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["visible_object", "visible_interaction", "visibility_issue", "ordinary_movement", "unclear"]
    description: str = Field(min_length=1, max_length=400)
    attribution: Literal["candidate", "other_person", "unclear"]
    frame_indices: list[int] = Field(min_length=1, max_length=8)


class VisualAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    assessment: Literal["review_recommended", "no_issue_observed", "insufficient_evidence"]
    summary: str = Field(min_length=1, max_length=600)
    findings: list[VisualFinding] = Field(max_length=8)
    limitations: list[str] = Field(min_length=1, max_length=6)
    proposal_checks: list["ProposalCheck"] = Field(max_length=8)


class ProposalCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    proposal_id: str = Field(min_length=32, max_length=32)
    event_type: Literal["phone_detected", "book_detected", "multiple_faces", "no_face", "camera_obstructed"]
    verdict: Literal["supported", "not_supported", "unclear"]
    observed_fact: Literal["phone", "book", "additional_people", "face_absent", "dark_or_obstructed", "unknown"]
    attribution: Literal["candidate", "other_person", "unclear", "not_applicable"]
    frame_indices: list[int] = Field(min_length=1, max_length=8)
    reason: str = Field(min_length=1, max_length=500)


VisualAssessment.model_rebuild()


class StoredProposalCheck(ProposalCheck):
    """Historical event and fact names stay readable after a detector is removed."""
    event_type: str = Field(min_length=1, max_length=64)
    observed_fact: str = Field(min_length=1, max_length=64)


class StoredVisualAssessment(VisualAssessment):
    proposal_checks: list[StoredProposalCheck] = Field(max_length=8)


class VisualProposalResponse(UTCModel):
    id: str
    session_id: int
    event_type: str
    description: str
    proposed_points: int
    status: str
    vlm_review_id: str | None = None
    accepted_event_id: int | None = None
    reason: str | None = None
    snapshot_url: str
    created_at: datetime
    completed_at: datetime | None = None


class ProposalReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["accept", "reject"]
    reason: str = Field(min_length=3, max_length=500)


class VlmReviewResponse(UTCModel):
    id: str
    session_id: int
    status: str
    provider: str
    model: str
    frame_count: int
    attempts: int
    error_code: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
    result: StoredVisualAssessment | None = None
    advisory_only: bool = True
    verifies_visual_proposals: bool = False
    human_decision_required: bool = True
    frame_urls: list[str] = Field(default_factory=list)
    frame_timestamps: list[str] = Field(default_factory=list)
