import type { components } from "@/lib/api-types";

export type CaseList = components["schemas"]["CaseList"];
export type CaseSummary = components["schemas"]["CaseSummary"];
export type CaseStatus = CaseSummary["status"];
export type QueueStats = components["schemas"]["QueueStats"];
export type CreateCaseResponse = components["schemas"]["CreateCaseResponse"];
export type HealthResponse = components["schemas"]["HealthResponse"];

export class ApiError extends Error {
  constructor(message: string, public readonly status: number, public readonly details: unknown) {
    super(message);
    this.name = "ApiError";
  }
}

function errorMessage(body: unknown, fallback: string): string {
  if (!body || typeof body !== "object" || !("detail" in body)) return fallback;
  const detail = body.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const messages = detail.map((item: unknown) => {
      if (!item || typeof item !== "object" || !("msg" in item)) return "Invalid request value";
      const location = "loc" in item && Array.isArray(item.loc)
        ? item.loc.filter((part) => part !== "body").join(" → ")
        : "";
      return `${location ? `${location}: ` : ""}${String(item.msg)}`;
    });
    return messages.join("; ") || fallback;
  }
  return fallback;
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  let response: Response;
  try {
    response = await fetch(path, { ...init, headers, cache: "no-store" });
  } catch (error) {
    if (error instanceof Error && error.name === "AbortError") throw error;
    throw new ApiError("Cannot reach the local API. Check that the backend is running, then try again.", 0, error);
  }
  const text = await response.text();
  let body: unknown;
  try {
    body = text ? JSON.parse(text) : undefined;
  } catch {
    throw new ApiError(
      response.ok
        ? "The API returned an unreadable response. Try again."
        : `The API returned HTTP ${response.status}${response.statusText ? ` (${response.statusText})` : ""}. Check the backend and try again.`,
      response.status,
      text,
    );
  }
  if (!response.ok) {
    throw new ApiError(errorMessage(body, `Request failed (HTTP ${response.status}). Try again.`), response.status, body);
  }
  return body as T;
}
