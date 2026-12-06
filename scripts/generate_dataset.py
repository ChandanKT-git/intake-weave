"""Generate frozen, synthetic-only referral packets and independent evaluation labels."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
from datetime import date
from pathlib import Path

import fitz
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "data"
NOTICE = "Synthetic demo only"
PAYER = "Synthetic Horizon Health"
SERVICES = (
    "Cardiology consultation",
    "Orthopedics consultation",
    "Neurology consultation",
)
BUCKETS = ("clean",) * 4 + ("missing",) * 2 + ("conflict",) * 2 + ("low_quality",) * 2
ALIASES = {
    "patient_name": ("Patient name", "Patient", "Name", "Patient name", "Patient"),
    "date_of_birth": ("Date of birth", "DOB", "Birth date", "DOB", "Date of birth"),
    "member_id": (
        "Member ID",
        "Subscriber ID",
        "Policy member ID",
        "Member ID",
        "Subscriber ID",
    ),
    "payer": ("Payer", "Health plan", "Insurer", "Payer", "Health plan"),
    "requested_service": (
        "Requested service",
        "Service",
        "Referral for",
        "Service",
        "Requested service",
    ),
    "referring_provider": (
        "Referring provider",
        "Provider",
        "Ordering provider",
        "Provider",
        "Referring provider",
    ),
    "diagnosis_code": (
        "Diagnosis code",
        "ICD-10",
        "Diagnosis",
        "ICD-10",
        "Diagnosis code",
    ),
    "procedure_code": ("Procedure code", "CPT", "Procedure", "Procedure code", "CPT"),
    "order_date": (
        "Order date",
        "Date ordered",
        "Order date",
        "Date ordered",
        "Order date",
    ),
    "signature": ("Signature", "Signed by", "Signature", "Signed by", "Signature"),
    "clinical_indication": (
        "Clinical indication",
        "Reason for referral",
        "Clinical indication",
        "Reason for referral",
        "Clinical indication",
    ),
}
TITLES = {
    "referral_form": (
        "Referral form",
        "Patient referral form",
        "Specialty referral form",
        "Referral form - intake",
        "Referral form - routing",
    ),
    "clinical_note": (
        "Clinical note",
        "Clinical note - summary",
        "Visit clinical note",
        "Clinical note - encounter",
        "Clinical note - referral context",
    ),
    "insurance_card": (
        "Insurance card",
        "Health plan insurance card",
        "Insurance card - member record",
        "Insurance card - enrollment",
        "Insurance card - subscriber",
    ),
    "service_order": (
        "Service order",
        "Service order - request",
        "Specialty service order",
        "Service order - authorization record",
        "Service order - scheduling",
    ),
    "lab_report": (
        "Lab report",
        "Lab report - attachment",
        "Laboratory lab report",
        "Lab report - record",
        "Lab report - supporting document",
    ),
}
DOCUMENT_FIELDS = {
    "referral_form": tuple(ALIASES),
    "clinical_note": (
        "patient_name",
        "date_of_birth",
        "member_id",
        "payer",
        "requested_service",
        "referring_provider",
        "diagnosis_code",
        "clinical_indication",
    ),
    "insurance_card": ("patient_name", "date_of_birth", "member_id", "payer"),
    "service_order": (
        "patient_name",
        "date_of_birth",
        "member_id",
        "payer",
        "requested_service",
        "referring_provider",
        "diagnosis_code",
        "procedure_code",
        "order_date",
        "signature",
        "clinical_indication",
    ),
    "lab_report": ("patient_name", "date_of_birth", "referring_provider"),
}
COLORS = ("#245B64", "#384A72", "#65547C", "#476854", "#7B5547")


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, sort_keys=True, indent=2, ensure_ascii=True) + "\n"
    ).encode()


def make_page(
    document_type: str,
    family: int,
    values: dict,
    page: int = 1,
    ambiguous: bool = False,
    textual_dates: bool = False,
) -> dict:
    """Ground truth comes from authoring text, not OCR or application extraction."""
    fields = {}
    for name in DOCUMENT_FIELDS[document_type]:
        value = values[name]
        raw = value
        if name in ("date_of_birth", "order_date") and textual_dates:
            parsed = date.fromisoformat(value)
            # Avoid locale-dependent strftime month names.
            months = (
                "January",
                "February",
                "March",
                "April",
                "May",
                "June",
                "July",
                "August",
                "September",
                "October",
                "November",
                "December",
            )
            raw = f"{months[parsed.month - 1]} {parsed.day:02d}, {parsed.year}"
        if ambiguous and name == "order_date":
            raw, value = "03/04/2025", None
        quote = f"{ALIASES[name][family]}: {raw}"
        fields[name] = {
            "value": value,
            "raw_value": raw,
            "page": page,
            "evidence_quote": quote,
        }
        if value is None:
            fields[name]["possible_values"] = ["2025-03-04", "2025-04-03"]
    return {
        "page": page,
        "document_type": document_type,
        "title": TITLES[document_type][family],
        "fields": fields,
        "quality": "readable",
        "text_extractable": True,
    }


def render_pdf(pages: list[dict], family: int, case_id: str) -> bytes:
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(612, 792), invariant=1, pageCompression=1)
    pdf.setTitle(f"{NOTICE} | {case_id}")
    pdf.setAuthor("Synthetic Intake Studio")
    for page in pages:
        accent = HexColor(COLORS[family])
        pdf.setFillColor(accent)
        pdf.rect(0, 682, 612, 110, fill=1, stroke=0)
        pdf.setFillColor(HexColor("#FFFFFF"))
        pdf.setFont("Helvetica-Bold", 13)
        pdf.drawString(42, 758, NOTICE)
        pdf.setFont("Helvetica-Bold", 20)
        pdf.drawString(42, 718, page["title"])
        pdf.setFillColor(HexColor("#334155"))
        pdf.setFont("Helvetica", 10)
        pdf.drawString(
            42, 656, f"SYNTHETIC INTAKE STUDIO  /  {case_id}  /  LAYOUT {family + 1}"
        )
        pdf.drawString(
            42, 637, "Fictional records for administrative workflow testing only."
        )
        pdf.drawString(
            42,
            621,
            "No clinical advice, care recommendations, benefits or coverage determinations.",
        )
        y = 575
        for index, field in enumerate(page["fields"].values()):
            if index % 2 == 0:
                pdf.setFillColor(HexColor("#F1F5F9"))
                pdf.roundRect(36, y - 12, 540, 34, 4, fill=1, stroke=0)
            pdf.setFillColor(HexColor("#182D3D"))
            pdf.setFont("Helvetica", 11)
            pdf.drawString(46, y, field["evidence_quote"])
            y -= 39
        if page["document_type"] == "lab_report":
            pdf.setFont("Helvetica", 11)
            pdf.drawString(
                46,
                y - 10,
                "Administrative attachment only; no test results or clinical assertions.",
            )
        pdf.setStrokeColor(accent)
        pdf.line(42, 69, 570, 69)
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(42, 48, NOTICE)
        pdf.setFont("Helvetica", 10)
        pdf.drawRightString(570, 48, f"Page {page['page']} / {len(pages)}")
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def rasterize(source: bytes, unreadable: bool, as_pdf: bool) -> bytes:
    """Scan an actual rendered PDF; never disguise embedded text as a scan."""
    with fitz.open(stream=source, filetype="pdf") as document:
        pixmap = document[0].get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
    image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    if unreadable:
        image = image.resize((61, 79), Image.Resampling.BILINEAR)
        image = image.resize((918, 1188), Image.Resampling.NEAREST).filter(
            ImageFilter.GaussianBlur(3)
        )
        # Preserve a visibly legible safety notice even on the unusable sample.
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, image.width, 64), fill="white")
        draw.text((25, 16), NOTICE, font=ImageFont.load_default(size=25), fill="black")
    else:
        image = image.convert("L").filter(ImageFilter.GaussianBlur(0.35))
    result = io.BytesIO()
    if as_pdf:
        pdf = canvas.Canvas(result, pagesize=(612, 792), invariant=1, pageCompression=1)
        pdf.setTitle(NOTICE)
        pdf.drawImage(ImageReader(image), 0, 0, width=612, height=792)
        pdf.showPage()
        pdf.save()
    else:
        image.save(result, format="PNG", optimize=False)
    return result.getvalue()


def build_dataset(count: int = 10, seed: int = 731) -> tuple[dict, dict[str, bytes]]:
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("count must be a positive integer")
    rng = random.Random(seed)
    files: dict[str, bytes] = {}
    policies = []
    for index, service in enumerate(SERVICES):
        policy_id = f"SYN-ADMIN-{index + 1:03d}"
        path = f"synthetic_policies/{policy_id}.txt"
        text = "\n".join(
            [
                NOTICE,
                f"ID: {policy_id}",
                "Version: 1.0",
                f"Service: {service}",
                f"Payer: {PAYER}",
                "Effective from: 2025-01-01",
                "Administrative completeness checklist for fictional demo packets only.",
                "Not a clinical guideline, benefit promise or coverage determination.",
                "Required document: referral_form",
                "Required document: clinical_note",
                "Required document: insurance_card",
                "Required document: service_order",
                "Required field: patient_name",
                "Required field: date_of_birth",
                "Required field: member_id",
                "Required field: payer",
                "Required field: requested_service",
                "Required field: referring_provider",
                "Required field: diagnosis_code",
                "Required field: procedure_code",
                "Required field: order_date",
                "Required field: signature",
                "Required field: clinical_indication",
                "",
            ]
        )
        files[path] = text.encode()
        policies.append(
            {
                "policy_id": policy_id,
                "version": "1.0",
                "path": path,
                "service": service,
                "payer": PAYER,
            }
        )
    cases = []
    ambiguous_used = False
    low_index = 0
    for index in range(count):
        family = index % 5
        local_index = index // 5
        bucket = BUCKETS[(local_index + family * 2) % 10]
        case_id = f"case-{index + 1:04d}"
        person = f"synthetic-person-{seed}-{index + 1:04d}"
        service_index = index % len(SERVICES)
        values = {
            "patient_name": f"Synthetic Patient {index + 1:04d}",
            "date_of_birth": f"{1970 + rng.randrange(30)}-{1 + rng.randrange(12):02d}-{1 + rng.randrange(28):02d}",
            "member_id": f"SYN{rng.randrange(100000, 999999)}{index + 1:04d}",
            "payer": PAYER,
            "requested_service": SERVICES[service_index],
            "referring_provider": f"Synthetic Provider {index % 7 + 1:02d}",
            "diagnosis_code": ("R69", "M25.50", "R51.9")[service_index],
            "procedure_code": ("99202", "99203", "99204")[service_index],
            "order_date": f"2025-02-{index % 28 + 1:02d}",
            "signature": f"Synthetic Provider {index % 7 + 1:02d}",
            "clinical_indication": "Fictional administrative routing exercise",
        }
        ambiguous = bucket == "low_quality" and not ambiguous_used
        if ambiguous:
            ambiguous_used = True
        findings = []
        if bucket == "missing":
            findings.append(
                {
                    "type": "missing_document",
                    "field": None,
                    "document_type": "service_order",
                }
            )
        elif bucket == "conflict":
            findings.append(
                {
                    "type": "field_conflict",
                    "field": "member_id",
                    "document_type": "insurance_card",
                }
            )
        if ambiguous:
            findings.append({"type": "ambiguous_date", "field": "order_date"})
        documents = []
        types = list(DOCUMENT_FIELDS)[:4]
        if bucket == "missing":
            types.remove("service_order")
        if index % 3 == 2:
            types.append("lab_report")
        for document_type in types:
            doc_values = dict(values)
            if bucket == "conflict" and document_type == "insurance_card":
                doc_values["member_id"] += "X"
            pages = [
                make_page(
                    document_type,
                    family,
                    doc_values,
                    ambiguous=ambiguous,
                    textual_dates=family % 2 == 1,
                )
            ]
            mixed = index == 1 and document_type == "clinical_note"
            if mixed:
                pages.append(make_page("lab_report", family, doc_values, page=2))
            data = render_pdf(pages, family, case_id)
            extension = "pdf"
            # All low-quality cases contain a real scan; one also has ambiguous dates.
            scanned = bucket == "low_quality" and document_type == "clinical_note"
            if scanned:
                unreadable = low_index == 1
                as_pdf = low_index % 2 == 1
                extension = "pdf" if as_pdf else "png"
                data = rasterize(data, unreadable=unreadable, as_pdf=as_pdf)
                pages[0]["quality"] = "unreadable" if unreadable else "scan"
                pages[0]["text_extractable"] = False
                findings.append(
                    {
                        "type": "unreadable_document"
                        if unreadable
                        else "low_quality_document",
                        "field": None,
                        "document_type": document_type,
                    }
                )
            path = f"synthetic_packets/{case_id}/{document_type}.{extension}"
            files[path] = data
            documents.append(
                {
                    "document_id": f"{case_id}-{document_type}",
                    "path": path,
                    "sha256": sha256(data),
                    "document_type": "mixed" if mixed else document_type,
                    "expected_document_types": [p["document_type"] for p in pages],
                    "pages": pages,
                    "duplicate_of": None,
                }
            )
        if index == 0:
            original = documents[0]
            duplicate = dict(
                original,
                document_id=f"{case_id}-referral-copy",
                path=f"synthetic_packets/{case_id}/referral_copy.pdf",
                duplicate_of=original["document_id"],
            )
            files[duplicate["path"]] = files[original["path"]]
            documents.append(duplicate)
            findings.append(
                {
                    "type": "duplicate_document",
                    "field": None,
                    "document_type": "referral_form",
                }
            )
        if bucket == "low_quality":
            low_index += 1
        expected_fields = dict(values)
        if ambiguous:
            expected_fields["order_date"] = None
        cases.append(
            {
                "case_id": case_id,
                "case_key": case_id,
                "patient_id": person,
                "template_family": f"family-{family + 1}",
                "split": "train" if family < 3 else ("dev" if family == 3 else "test"),
                "bucket": bucket,
                "documents": documents,
                "expected_fields": expected_fields,
                "expected_findings": findings,
                "relevant_policy_ids": [policies[service_index]["policy_id"]],
            }
        )
    file_hashes = {path: sha256(data) for path, data in sorted(files.items())}
    manifest = {
        "schema_version": 1,
        "generator_version": 1,
        "notice": NOTICE,
        "seed": seed,
        "count": count,
        "cases": cases,
        "policies": policies,
        "files": file_hashes,
        "dataset_hash": sha256(json_bytes(file_hashes)),
        "label_provenance": "Independent authoring values and exact source text; no pipeline outputs.",
        "split_strategy": "Patient groups are unique; families 1-3 train, 4 dev, 5 test.",
    }
    files["evaluation/manifest.json"] = json_bytes(manifest)
    return manifest, files


def generate_dataset(
    output: Path | str = DEFAULT_OUTPUT, count: int = 10, seed: int = 731
) -> dict:
    """Verify an identical frozen dataset or create one without overwriting any files."""
    output = Path(output).resolve()
    manifest, files = build_dataset(count=count, seed=seed)
    managed = (
        output / "synthetic_packets",
        output / "synthetic_policies",
        output / "evaluation",
    )
    existing = {
        str(path.relative_to(output))
        for root in managed
        if root.exists()
        for path in root.rglob("*")
        if path.is_file()
    }
    if existing:
        if existing == set(files) and all(
            (output / path).read_bytes() == data for path, data in files.items()
        ):
            return manifest
        raise FileExistsError(
            "Dataset is frozen or incomplete; refusing overwrite. Choose an explicit --output elsewhere."
        )
    for root in managed:
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            raise FileExistsError(f"Refusing non-directory or symlink output: {root}")
    # The manifest is last: interrupted generation is never treated as a frozen success.
    for relative, data in files.items():
        path = output / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(data)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--seed", type=int, default=731)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    try:
        manifest = generate_dataset(args.output, args.count, args.seed)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"{NOTICE}: verified {manifest['count']} cases at {args.output.resolve()}")
    print(f"Dataset SHA-256: {manifest['dataset_hash']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
