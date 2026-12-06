"use client";

import { useRef, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Controller, useForm, useWatch } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { AlertCircle, Check, FileText, LoaderCircle, RefreshCw, ShieldCheck, Trash2, Upload, X } from "lucide-react";
import { api, type CreateCaseResponse, type HealthResponse } from "@/lib/api";
import { Button } from "@/components/ui/button";

const maxFileBytes = 20 * 1024 * 1024;
const maxFiles = 20;
const acceptedTypes = ["application/pdf", "image/png", "image/jpeg"];
const accept = ".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg";

export function fileProblem(file: File): string | null {
  if (!/\.(pdf|png|jpe?g)$/i.test(file.name) || (file.type && !acceptedTypes.includes(file.type))) return "Use a PDF, PNG, or JPG file.";
  if (file.size === 0) return "This file is empty. Replace it with a readable document.";
  if (file.size > maxFileBytes) return "This file exceeds 20 MB. Replace it with a smaller file.";
  return null;
}

function fileSize(bytes: number) {
  return bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(1)} MB` : `${Math.max(1, Math.ceil(bytes / 1024))} KB`;
}

const uploadSchema = z.object({
  files: z.array(z.custom<File>((value) => typeof File !== "undefined" && value instanceof File, "Choose a file."))
    .min(1, "Choose at least one document for this packet.")
    .max(maxFiles, "A packet can contain up to 20 files. Remove the extra files.")
    .superRefine((files, context) => {
      files.forEach((file, index) => {
        if (!(typeof File !== "undefined" && file instanceof File)) return;
        const issue = fileProblem(file);
        if (issue) context.addIssue({ code: "custom", message: issue, path: [index] });
      });
    }),
  synthetic_only: z.boolean().refine((value) => value, "Confirm that every document contains synthetic data only."),
  configuration: z.enum(["baseline", "improved"]),
});
type UploadValues = z.infer<typeof uploadSchema>;

export function PacketUpload({ open, onOpenChange, returnTo = "/" }: { open: boolean; onOpenChange: (open: boolean) => void; returnTo?: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const picker = useRef<HTMLInputElement | null>(null);
  const replacePicker = useRef<HTMLInputElement | null>(null);
  const replacementIndex = useRef<number | null>(null);
  const dragDepth = useRef(0);
  const [dragging, setDragging] = useState(false);
  const [announcement, setAnnouncement] = useState("");
  const form = useForm<UploadValues>({
    resolver: zodResolver(uploadSchema),
    defaultValues: { files: [], synthetic_only: false, configuration: "baseline" },
    mode: "onSubmit",
    reValidateMode: "onChange",
    shouldFocusError: false,
  });
  const files = useWatch({ control: form.control, name: "files" });
  const health = useQuery<HealthResponse>({
    queryKey: ["health"],
    queryFn: ({ signal }) => api<HealthResponse>("/api/health", { signal }),
    enabled: open,
    staleTime: 60_000,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const improvedAvailable = !health.isError && health.data?.configurations.improved === "available";
  const upload = useMutation({
    mutationFn: async (values: UploadValues) => {
      const body = new FormData();
      values.files.forEach((file) => body.append("files", file));
      body.append("synthetic_only", "true");
      body.append("configuration", values.configuration);
      return api<CreateCaseResponse>("/api/cases", { method: "POST", body });
    },
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ["cases"] });
      setAnnouncement(`Packet created as ${result.reference}. Opening the referral.`);
      router.push(`/referrals/${encodeURIComponent(result.id)}?returnTo=${encodeURIComponent(returnTo)}`);
    },
  });
  const busy = upload.isPending || upload.isSuccess;
  const invalidFiles = files.some((file) => fileProblem(file));
  const filesError = form.formState.errors.files;

  function setFiles(next: File[], message: string) {
    form.setValue("files", next, { shouldDirty: true, shouldValidate: true });
    setAnnouncement(message);
  }
  function addFiles(incoming: File[]) {
    if (busy || !incoming.length) return;
    setFiles([...form.getValues("files"), ...incoming], `${incoming.length} ${incoming.length === 1 ? "file added" : "files added"}. Review the file list before uploading.`);
  }

  return <Dialog.Root open={open} onOpenChange={(next) => { if (!busy) onOpenChange(next); }}>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className="dialog-content" onOpenAutoFocus={(event) => { event.preventDefault(); picker.current?.focus(); }} onCloseAutoFocus={(event) => { event.preventDefault(); document.querySelector<HTMLAnchorElement>("[data-upload-trigger]")?.focus(); }} onPointerDownOutside={(event) => event.preventDefault()} onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }}>
        <div className="dialog-header"><div><Dialog.Title className="dialog-title">Upload a referral packet</Dialog.Title><Dialog.Description>Keep related documents together in one referral.</Dialog.Description></div><Dialog.Close asChild><Button variant="ghost" size="icon" disabled={busy} aria-label="Close upload"><X size={20} aria-hidden="true" /></Button></Dialog.Close></div>
        <form noValidate onSubmit={(event) => { void form.handleSubmit((values) => { if (values.configuration === "improved" && !improvedAvailable) { form.setError("configuration", { message: "Improved processing is not available. Select Baseline to continue." }, { shouldFocus: true }); return; } upload.mutate(values); }, (errors) => { if (errors.files) picker.current?.focus(); else if (errors.configuration) form.setFocus("configuration"); else if (errors.synthetic_only) form.setFocus("synthetic_only"); })(event); }} aria-busy={busy}>
          <div className="upload-grid">
            <section className="upload-files" aria-labelledby="upload-documents-heading"><h3 id="upload-documents-heading">Packet documents</h3>
              <Controller name="files" control={form.control} render={({ field }) => <div className="drop-zone" data-dragging={dragging} onDragEnter={(event) => { event.preventDefault(); if (busy) return; dragDepth.current += 1; setDragging(true); }} onDragOver={(event) => { event.preventDefault(); event.dataTransfer.dropEffect = busy ? "none" : "copy"; }} onDragLeave={(event) => { event.preventDefault(); dragDepth.current -= 1; if (dragDepth.current <= 0) setDragging(false); }} onDrop={(event) => { event.preventDefault(); dragDepth.current = 0; setDragging(false); addFiles(Array.from(event.dataTransfer.files)); }}>
                <Upload size={28} strokeWidth={1.5} aria-hidden="true" /><p>Drop your documents here</p><div id="upload-file-help" className="muted text-small">PDF, PNG, or JPG. Up to 20 files, 20 MB each.</div>
                <label htmlFor="packet-files" className="file-picker-label">Or choose files from your device</label><input id="packet-files" className="file-picker" name={field.name} ref={(element) => { field.ref(element); picker.current = element; }} type="file" accept={accept} multiple disabled={busy} onBlur={field.onBlur} aria-invalid={Boolean(filesError)} aria-describedby={`upload-file-help${filesError ? " upload-file-errors" : ""}`} onChange={(event) => { addFiles(Array.from(event.currentTarget.files ?? [])); event.currentTarget.value = ""; }} />
              </div>} />
              {filesError && <p className="field-error upload-file-errors" id="upload-file-errors" role="alert"><AlertCircle size={16} aria-hidden="true" />{filesError.message || "Review the file errors below before uploading."}</p>}
              <input ref={replacePicker} type="file" className="sr-only" tabIndex={-1} aria-label="Replacement document" accept={accept} disabled={busy} onChange={(event) => { const file = event.currentTarget.files?.[0]; const index = replacementIndex.current; if (file && index !== null) { const next = [...form.getValues("files")]; next[index] = file; setFiles(next, `Replaced document with ${file.name}.`); } event.currentTarget.value = ""; replacementIndex.current = null; }} />
              {files.length > 0 && <><div className="file-summary"><span>{files.length} of {maxFiles} files</span><span>{fileSize(files.reduce((total, file) => total + file.size, 0))} total</span></div><ul className="file-list" aria-label="Selected documents">{files.map((file, index) => {
                const problem = fileProblem(file);
                return <li className="file-list__item" key={`${index}:${file.name}:${file.lastModified}`}><FileText size={20} strokeWidth={1.5} aria-hidden="true" /><div><p className="file-name">{file.name}</p><div className="file-meta"><span>{fileSize(file.size)}</span>{!problem && <span className="inline"><Check size={13} aria-hidden="true" />Ready to upload</span>}</div>{problem && <p className="field-error"><AlertCircle size={15} aria-hidden="true" />{problem}</p>}</div><div className="file-actions"><Button variant="ghost" disabled={busy} onClick={() => { replacementIndex.current = index; replacePicker.current?.click(); }} aria-label={`Replace ${file.name}`}><RefreshCw size={14} aria-hidden="true" />Replace</Button><Button variant="ghost" disabled={busy} onClick={() => setFiles(files.filter((_, fileIndex) => fileIndex !== index), `Removed ${file.name}.`)} aria-label={`Remove ${file.name}`}><Trash2 size={14} aria-hidden="true" />Remove</Button></div></li>;
              })}</ul></>}
            </section>
            <section className="upload-settings" aria-labelledby="upload-settings-heading"><h3 id="upload-settings-heading">Processing setup</h3><div className="stack">
              <div className="field-group"><label htmlFor="packet-configuration">Configuration</label><select id="packet-configuration" className="field" {...form.register("configuration")} disabled={busy} aria-invalid={Boolean(form.formState.errors.configuration)} aria-describedby={`configuration-help${form.formState.errors.configuration ? " configuration-error" : ""}`}><option value="baseline">Baseline</option><option value="improved" disabled={!improvedAvailable}>{improvedAvailable ? "Improved" : "Improved — unavailable"}</option></select><p id="configuration-help" className="field-help">{improvedAvailable ? "Both configurations are available on the local API." : health.data?.configurations.improved && !health.isError ? `Improved is ${health.data.configurations.improved}.` : "Improved stays unavailable until the local API confirms support. Baseline is the default."}</p>{form.formState.errors.configuration && <p id="configuration-error" className="field-error" role="alert">{form.formState.errors.configuration.message}</p>}</div>
              <div className="upload-note"><strong>One packet, one referral</strong><p>Documents are uploaded together. Processing starts after the API accepts your packet.</p></div>
              <div className="upload-note"><strong className="inline"><ShieldCheck size={16} aria-hidden="true" />Synthetic documents only</strong><p>This local demonstration is not a clinical system. Do not include real names, identifiers, or protected health information.</p></div>
              <div className="field-group"><label className="acknowledgement" htmlFor="synthetic-only"><input id="synthetic-only" type="checkbox" {...form.register("synthetic_only")} disabled={busy} aria-invalid={Boolean(form.formState.errors.synthetic_only)} aria-describedby={form.formState.errors.synthetic_only ? "synthetic-error" : undefined} /><span>I confirm that every document contains synthetic data only.</span></label>{form.formState.errors.synthetic_only && <p id="synthetic-error" className="field-error" role="alert"><AlertCircle size={16} aria-hidden="true" />{form.formState.errors.synthetic_only.message}</p>}</div>
            </div></section>
          </div>
          {upload.isError && <div className="inline-alert upload-error" role="alert"><AlertCircle size={18} aria-hidden="true" /><div><strong>The upload wasn’t confirmed.</strong><p>{upload.error.message}</p><p>Your selected files and settings are still here. If the connection was interrupted, check the queue before retrying to avoid a duplicate packet.</p></div></div>}
          <div className="dialog-footer"><p role="status">{busy ? "Sending packet. Please keep this window open." : invalidFiles || files.length > maxFiles ? "Resolve the file errors before uploading." : "Files are sent only when you upload."}</p><div className="inline"><Dialog.Close asChild><Button variant="secondary" disabled={busy}>Close</Button></Dialog.Close><Button type="submit" disabled={busy} aria-busy={busy}>{busy ? <LoaderCircle size={17} className="busy-icon" aria-hidden="true" /> : <Upload size={17} aria-hidden="true" />}{busy ? "Uploading packet…" : "Upload packet"}</Button></div></div>
          <p className="sr-only" aria-live="polite" aria-atomic="true">{announcement}</p>
        </form>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
