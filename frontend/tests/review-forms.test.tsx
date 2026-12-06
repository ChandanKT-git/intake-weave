import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { PacketUpload } from "@/components/packet-upload";
import { CorrectionForm } from "@/components/finding-review";

const mocks = vi.hoisted(() => ({ api: vi.fn(), push: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mocks.push }) }));
vi.mock("@/lib/api", () => ({ api: mocks.api }));

beforeEach(() => {
  mocks.api.mockReset(); mocks.push.mockReset();
  mocks.api.mockImplementation(async (path: string) => {
    if (path === "/api/health") return { configurations: { baseline: "available", improved: "unavailable" } };
    throw new Error("Synthetic test request failed");
  });
});
afterEach(cleanup);

function upload() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={client}><PacketUpload open onOpenChange={vi.fn()} /></QueryClientProvider>);
  return userEvent.setup({ applyAccept: false });
}

describe("packet upload", () => {
  it("validates files and acknowledgement before a mutation", async () => {
    const user = upload();
    await user.click(screen.getByRole("button", { name: "Upload packet" }));
    expect(await screen.findByText("Choose at least one document for this packet.")).toBeTruthy();
    const picker = screen.getByLabelText("Or choose files from your device");
    expect(document.activeElement).toBe(picker);
    await user.upload(picker, new File([], "empty.pdf", { type: "application/pdf" }));
    expect(await screen.findByText("This file is empty. Replace it with a readable document.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Remove empty.pdf" }));
    expect(screen.queryByText("empty.pdf")).toBeNull();
    expect(mocks.api.mock.calls.every(([path]) => path === "/api/health")).toBe(true);
  });

  it("retains selected files and acknowledgement after a server failure", async () => {
    const user = upload();
    await user.upload(screen.getByLabelText("Or choose files from your device"), new File(["synthetic test bytes"], "synthetic.pdf", { type: "application/pdf" }));
    const acknowledgement = screen.getByRole("checkbox");
    await user.click(acknowledgement);
    await user.click(screen.getByRole("button", { name: "Upload packet" }));
    expect(await screen.findByText("Synthetic test request failed")).toBeTruthy();
    expect(screen.getByText("synthetic.pdf")).toBeTruthy();
    expect((acknowledgement as HTMLInputElement).checked).toBe(true);
    expect(mocks.push).not.toHaveBeenCalled();
    mocks.api.mockResolvedValue({ id: "confirmed-id", reference: "IW-CONFIRMED" });
    await user.click(screen.getByRole("button", { name: "Upload packet" }));
    await waitFor(() => expect(mocks.push).toHaveBeenCalledWith("/referrals/confirmed-id?returnTo=%2F"));
  });
});

describe("correction overlays", () => {
  it("requires rationale and retains input after rejected persistence", async () => {
    const save = vi.fn().mockResolvedValue(false);
    render(<CorrectionForm field="member_id" value="" observations={[]} disabled={false} onSave={save} onSelect={vi.fn()} />);
    const user = userEvent.setup();
    await user.click(screen.getByText("Correct member id"));
    await user.type(screen.getByLabelText("Corrected value"), "SYN-TEST");
    await user.click(screen.getByRole("button", { name: "Save correction" }));
    expect(await screen.findByText("Explain your decision in at least 10 characters.")).toBeTruthy();
    expect(save).not.toHaveBeenCalled();
    await user.type(screen.getByLabelText("Correction rationale"), "Synthetic test correction rationale");
    await user.click(screen.getByRole("button", { name: "Save correction" }));
    expect(await screen.findByText(/Not saved\. Review the request error/)).toBeTruthy();
    expect((screen.getByLabelText("Corrected value") as HTMLInputElement).value).toBe("SYN-TEST");
    expect(save).toHaveBeenCalledWith({ endpoint: "corrections", values: { field: "member_id", value: "SYN-TEST", observation_id: null, rationale: "Synthetic test correction rationale" } });
    expect(screen.getByText(/Unverified assertion:/)).toBeTruthy();
  });
});
