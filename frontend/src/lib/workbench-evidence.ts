import type { components } from "@/lib/api-types";

export type CaseDetail = components["schemas"]["CaseDetail"];
export type Observation = components["schemas"]["FieldObservation"];
export type PageArtifact = components["schemas"]["PageArtifact"];
export type DocumentView = components["schemas"]["DocumentView"];
export type Box = components["schemas"]["Box"];
export type ReviewAction =
  | { endpoint: "corrections"; values: Omit<components["schemas"]["CorrectionRequest"], "expected_revision"> }
  | { endpoint: "reviews"; values: Omit<components["schemas"]["FindingReviewRequest"], "expected_revision"> }
  | { endpoint: "notes"; values: Omit<components["schemas"]["NoteRequest"], "expected_revision"> }
  | { endpoint: "approve"; values: Omit<components["schemas"]["ApprovalRequest"], "expected_revision"> }
  | { endpoint: "reprocess"; values: Omit<components["schemas"]["ReprocessRequest"], "expected_revision"> }
  | { endpoint: "documents"; values: FormData };
export type SaveAction = (action: ReviewAction) => Promise<boolean>;

export const fieldLabel = (value: string) => value.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());

export function safeReturnTo(value: string | null): string {
  if (!value || !value.startsWith("/") || value.startsWith("//") || /[\\\u0000-\u0020]/.test(value)) return "/";
  try {
    const url = new URL(value, "http://local.invalid");
    return url.origin === "http://local.invalid" && url.pathname === "/" ? `${url.pathname}${url.search}${url.hash}` : "/";
  } catch { return "/"; }
}

export function validBox(box: Box): boolean {
  return [box.x0, box.y0, box.x1, box.y1].every((n) => Number.isFinite(n) && n >= 0 && n <= 1)
    && box.x0 < box.x1 && box.y0 < box.y1;
}

// Normalized source coordinates are top-left, unrotated cropbox coordinates.
export function rotateBox(box: Box, rotation: number): Box | null {
  if (!validBox(box)) return null;
  switch (((rotation % 360) + 360) % 360) {
    case 0: return box;
    case 90: return { x0: 1 - box.y1, y0: box.x0, x1: 1 - box.y0, y1: box.x1 };
    case 180: return { x0: 1 - box.x1, y0: 1 - box.y1, x1: 1 - box.x0, y1: 1 - box.y0 };
    case 270: return { x0: box.y0, y0: 1 - box.x1, x1: box.y1, y1: 1 - box.x0 };
    default: return null;
  }
}

export function evidenceMatches(observation: Observation, page: PageArtifact, runId: string): boolean {
  const e = observation.evidence;
  // Python offsets count code points, not JavaScript UTF-16 code units.
  const text = Array.from(page.text);
  return observation.run_id === runId && e.verified && !!e.quote && !!observation.raw_value
    && e.document_version_id === page.document_version_id && e.page_id === page.id
    && e.page_number === page.page_number && e.source_text_sha256 === page.text_sha256
    && Number.isInteger(e.start) && Number.isInteger(e.end) && e.start >= 0 && e.end > e.start && e.end <= text.length
    && text.slice(e.start, e.end).join("") === e.quote && e.quote.includes(observation.raw_value);
}

export function evidenceBoxes(observation: Observation | undefined, page: PageArtifact | undefined, runId: string): Box[] {
  if (!observation || !page || !evidenceMatches(observation, page, runId)
    || page.coordinate_system !== "normalized_unrotated_cropbox") return [];
  const e = observation.evidence;
  const allowed = page.lines.filter((line) => line.start >= e.start && line.end <= e.end).flatMap((line) => line.box ? [line.box] : []);
  return e.boxes.every((box) => validBox(box) && allowed.some((b) => b.x0 === box.x0 && b.y0 === box.y0 && b.x1 === box.x1 && b.y1 === box.y1)) ? e.boxes : [];
}

export function selectEvidence(detail: CaseDetail, params: Pick<URLSearchParams, "get" | "has" | "getAll">) {
  const requestedVersion = params.get("version");
  const requestedObservation = params.get("observation");
  const requestedRun = params.get("run_id");
  const rawPage = params.get("page");
  const pinned = ["version", "observation", "page"].some((key) => params.has(key));
  const invalid = (error: string) => ({ error, document: undefined, page: undefined, observation: undefined, pageNumber: 1 });
  if (["version", "observation", "page", "run_id"].some((key) => params.getAll(key).length > 1)) return invalid("This evidence link contains duplicate identifiers. Select a source again.");
  if (pinned && (!requestedVersion || !requestedRun || !rawPage)) return invalid("This evidence link is incomplete. Select a source to pin its run, version and page.");
  if (requestedRun && requestedRun !== (detail.result?.run_id ?? detail.job?.run_id)) return invalid("The requested run has no matching evidence available.");
  const document = requestedVersion ? detail.documents.find((d) => d.version_id === requestedVersion) : detail.documents[0];
  if (requestedVersion && !document) return invalid("This document version does not belong to the selected run. No newer source has been substituted.");
  const pageNumber = rawPage && /^[1-9]\d*$/.test(rawPage) ? Number(rawPage) : rawPage ? NaN : 1;
  if (!Number.isSafeInteger(pageNumber)) return invalid("The evidence page number is invalid.");
  const pages = detail.result?.documents.find((d) => d.version_id === document?.version_id)?.pages;
  const page = pages?.find((p) => p.page_number === pageNumber);
  if (pages && !page) return invalid("This page is not present in the selected document version.");
  const observation = requestedObservation ? detail.result?.observations.find((o) => o.id === requestedObservation) : undefined;
  if (requestedObservation && (!observation || !page || !requestedRun || observation.run_id !== requestedRun
    || observation.evidence.document_version_id !== document?.version_id || observation.evidence.page_number !== pageNumber
    || observation.evidence.page_id !== page.id)) return invalid("The observation does not match this exact run, document version and page.");
  return { error: undefined, document, page, observation, pageNumber };
}
