"""Application and paper/SOP assistance utilities for ScholarshipsHunter."""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    # review
    "CriterionEvaluation": ("src.assist.review", "CriterionEvaluation"),
    "EvidenceSpan": ("src.assist.review", "EvidenceSpan"),
    "ReviewReport": ("src.assist.review", "ReviewReport"),
    "ReviewRubric": ("src.assist.review", "ReviewRubric"),
    "RubricCriterion": ("src.assist.review", "RubricCriterion"),
    "UnsupportedClaimFlag": ("src.assist.review", "UnsupportedClaimFlag"),
    "default_rubrics_dir": ("src.assist.review", "default_rubrics_dir"),
    "detect_unsupported_claims": ("src.assist.review", "detect_unsupported_claims"),
    "extract_evidence_spans": ("src.assist.review", "extract_evidence_spans"),
    "list_rubrics": ("src.assist.review", "list_rubrics"),
    "load_rubric": ("src.assist.review", "load_rubric"),
    "render_review_markdown": ("src.assist.review", "render_review_markdown"),
    "review_document": ("src.assist.review", "review_document"),
    # profiles
    "ApplicantProfileData": ("src.assist.profiles", "ApplicantProfileData"),
    "list_profiles": ("src.assist.profiles", "list_profiles"),
    "load_profile": ("src.assist.profiles", "load_profile"),
    "save_profile_to_store": ("src.assist.profiles", "save_profile_to_store"),
    # applier
    "ApplicationChecklist": ("src.assist.applier", "ApplicationChecklist"),
    "build_application_checklist": ("src.assist.applier", "build_application_checklist"),
    "export_ics_calendar": ("src.assist.applier", "export_ics_calendar"),
    "extract_requirements": ("src.assist.applier", "extract_requirements"),
    "load_opportunity_from_store": ("src.assist.applier", "load_opportunity_from_store"),
    "render_checklist_markdown": ("src.assist.applier", "render_checklist_markdown"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = importlib.import_module(module_name)
    return getattr(module, attr_name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
