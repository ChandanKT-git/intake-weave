from pathlib import Path

import pytest
from reportlab.pdfgen.canvas import Canvas

VALUES = {
    "Patient name": "Synthetic Morgan Reed",
    "Date of birth": "1984-07-16",
    "Member ID": "SYN-81042",
    "Payer": "Synthetic Horizon Health",
    "Requested service": "Cardiology consultation",
    "Referring provider": "Synthetic Provider 01",
    "Diagnosis code": "R69",
    "Procedure code": "99202",
    "Order date": "2025-02-01",
    "Signature": "Synthetic Provider 01",
    "Clinical indication": "Fictional routing exercise",
}
DOC_FIELDS = {
    "Referral form": list(VALUES)[:6],
    "Clinical note": ["Patient name", "Date of birth", "Diagnosis code", "Clinical indication"],
    "Insurance card": ["Patient name", "Date of birth", "Member ID", "Payer"],
    "Service order": [
        "Patient name",
        "Date of birth",
        "Requested service",
        "Procedure code",
        "Order date",
        "Signature",
    ],
}


def write_pdf(path: Path, title: str, fields: dict, rotation: int = 0):
    canvas = Canvas(str(path), invariant=1)
    canvas.setPageRotation(rotation)
    canvas.setFont("Helvetica", 12)
    for i, line in enumerate(
        ["Synthetic demo only", title, *[f"{k}: {v}" for k, v in fields.items()]]
    ):
        canvas.drawString(50, 760 - 30 * i, line)
    canvas.save()
    return path


@pytest.fixture
def packet_builder(tmp_path):
    def build(omit=(), overrides=None):
        paths = []
        for title, keys in DOC_FIELDS.items():
            if title in omit:
                continue
            fields = {key: VALUES[key] for key in keys}
            fields.update((overrides or {}).get(title, {}))
            fields = {key: value for key, value in fields.items() if value is not None}
            paths.append(
                write_pdf(tmp_path / f"{title.replace(' ', '_').lower()}.pdf", title, fields)
            )
        return paths

    return build
