from typing import TypedDict


class WorkflowState(TypedDict, total=False):
    document_version_ids: list[str]
    parsed: list[dict]
    pages: list[dict]
    observations: list[dict]
    rejected_candidates: list[dict]
    model_candidates_validated: int
    model_candidates_new: int
    verified_observations: int
    documents: list[dict]
    fields: list[dict]
    findings: list[dict]
    retrieval: list[dict]
    policy: dict
    summary: str
    automatic_approval: bool
