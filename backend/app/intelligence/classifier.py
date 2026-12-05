import re

from app.core.contracts import DocumentKind, PageArtifact

CLASSIFIER_VERSION = "page-headings-1"
TITLES = {
    DocumentKind.REFERRAL: ("referral form", "patient referral", "referral request"),
    DocumentKind.NOTE: ("clinical note", "consultation note", "progress note"),
    DocumentKind.INSURANCE: ("insurance card", "health plan card", "member card"),
    DocumentKind.ORDER: ("service order", "physician order", "medical order"),
    DocumentKind.LAB: ("lab report", "laboratory report", "test results"),
}


def classify(page: PageArtifact) -> PageArtifact:
    candidates = set()
    for line in page.lines[:12]:
        title = re.sub(r"\s+", " ", line.text.strip()).casefold()
        for kind, headings in TITLES.items():
            for heading in headings:
                pattern = (
                    r"^(?:(?:patient|specialty|visit|health plan|laboratory)\s+)?"
                    + re.escape(heading)
                    + r"(?:\s+form)?(?:\s+-\s+[a-z ]+)?$"
                )
                if re.fullmatch(pattern, title):
                    candidates.add(kind)
    if len(candidates) == 1:
        kind = next(iter(candidates))
        reason = f"Recognized an explicit {kind.replace('_', ' ')} heading on this page."
    else:
        kind = DocumentKind.UNKNOWN
        reason = (
            "Multiple document headings on one page require review."
            if candidates
            else "No supported document heading found; no class was guessed."
        )
    return page.model_copy(update={"kind": kind, "classification_reason": reason})
