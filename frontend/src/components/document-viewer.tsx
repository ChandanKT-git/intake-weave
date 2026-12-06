"use client";

import { useEffect, useRef, useState } from "react";
import { Document, Page, pdfjs } from "react-pdf";
import type { PDFPageProxy } from "pdfjs-dist";
import { Button } from "@/components/ui/button";
import { rotateBox, type Box, type DocumentView, type PageArtifact } from "@/lib/workbench-evidence";

pdfjs.GlobalWorkerOptions.workerSrc = new URL("pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url).toString();

type Props = { document: DocumentView; artifact?: PageArtifact; pageNumber: number; boxes: Box[] };

function Highlights({ boxes }: { boxes: Box[] }) {
  return <div className="wb-highlights" aria-hidden="true">{boxes.map((box, index) => <span key={index} className="wb-highlight" style={{ left: `${box.x0 * 100}%`, top: `${box.y0 * 100}%`, width: `${(box.x1 - box.x0) * 100}%`, height: `${(box.y1 - box.y0) * 100}%` }} />)}</div>;
}

export default function DocumentViewer({ document: source, artifact, pageNumber, boxes }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [zoom, setZoom] = useState(1);
  const [rotation, setRotation] = useState(0);
  const [proxy, setProxy] = useState<PDFPageProxy>();
  const [pageCount, setPageCount] = useState<number>();
  const [rendered, setRendered] = useState("");
  const [imageSize, setImageSize] = useState<{ width: number; height: number }>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const url = `/api/documents/${encodeURIComponent(source.version_id)}/original`;
  const isPdf = source.media_type === "application/pdf";
  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(1, Math.floor(entry.contentRect.width))));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const samePage = proxy?.pageNumber === pageNumber;
  const baseRotation = samePage ? proxy.rotate : artifact?.rotation ?? 0;
  const effectiveRotation = (baseRotation + rotation) % 360;
  const renderKey = `${source.version_id}:${pageNumber}:${width}:${zoom}:${effectiveRotation}:${attempt}`;
  const geometryMatches = isPdf
    ? samePage && artifact && proxy && Math.abs(proxy.view[2] - proxy.view[0] - artifact.width) < 0.1
      && Math.abs(proxy.view[3] - proxy.view[1] - artifact.height) < 0.1 && proxy.rotate === artifact.rotation
    : artifact && imageSize?.width === artifact.width && imageSize.height === artifact.height && artifact.rotation === 0;
  const shownBoxes = geometryMatches && (isPdf ? rendered === renderKey : !error)
    ? boxes.flatMap((box) => { const mapped = rotateBox(box, isPdf ? effectiveRotation : 0); return mapped ? [mapped] : []; }) : [];
  const loadError = (failure: Error) => setError(`The original could not be rendered. ${failure.message}`);
  return <div className="stack">
    <div className="wb-viewer-toolbar">
      <div className="inline"><Button variant="secondary" onClick={() => setZoom((value) => Math.max(0.5, value - 0.25))} disabled={zoom <= 0.5} aria-label="Zoom out">−</Button><output className="tabular" aria-label="Zoom level">{Math.round(zoom * 100)}%</output><Button variant="secondary" onClick={() => setZoom((value) => Math.min(3, value + 0.25))} disabled={zoom >= 3} aria-label="Zoom in">+</Button><Button variant="ghost" onClick={() => setZoom(1)}>Fit width</Button></div>
      {isPdf && <Button variant="ghost" onClick={() => setRotation((value) => (value + 90) % 360)}>Rotate 90°</Button>}
      <a className="button button--ghost" href={url} target="_blank" rel="noreferrer">Open original<span className="sr-only"> in new tab</span></a>
    </div>
    {error && <div className="inline-alert" role="alert"><div><p>{error}</p><p>Use the extracted text below, or retry the original.</p></div><Button variant="secondary" onClick={() => { setError(""); setRendered(""); setAttempt((value) => value + 1); }}>Retry original</Button></div>}
    {!!boxes.length && !geometryMatches && <p className="field-help">Highlight withheld until the original page dimensions and rotation match its source artifact.</p>}
    <div ref={container} className="wb-original-scroll" tabIndex={0} aria-label="Original document, scroll to inspect at higher zoom">
      {width > 0 && isPdf && <Document key={`${source.version_id}:${attempt}`} file={url} onLoadSuccess={({ numPages }) => setPageCount(numPages)} onLoadError={loadError} onSourceError={loadError} loading={<p className="wb-viewer-state" role="status">Loading original PDF…</p>} error={<p className="wb-viewer-state">Original PDF unavailable. Retry above.</p>}>
        {pageCount && pageNumber > pageCount ? <p className="wb-viewer-state" role="alert">Page {pageNumber} is outside this original ({pageCount} pages). No different page has been substituted.</p> : <div className="wb-page">
          <Page key={renderKey} pageNumber={pageNumber} width={width} scale={zoom} rotate={effectiveRotation} onLoadSuccess={setProxy} onLoadError={loadError} onRenderError={loadError} onRenderSuccess={() => setRendered(renderKey)} renderAnnotationLayer={false} renderTextLayer={false} loading={<p className="wb-viewer-state" role="status">Rendering page {pageNumber}…</p>} error={<p className="wb-viewer-state">Page unavailable. Retry above.</p>} />
          <Highlights boxes={shownBoxes} />
        </div>}
      </Document>}
      {width > 0 && !isPdf && <div className="wb-page" style={{ width: width * zoom }}>
        {/* Original pixels must not be resized or re-encoded by an image service. */}
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img key={`${source.version_id}:${attempt}`} src={url} alt={`Original ${source.name}, page ${pageNumber}`} className="wb-original-image" onLoad={(event) => setImageSize({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })} onError={() => setError("The original image could not be loaded. Check the API and retry.")} />
        <Highlights boxes={shownBoxes} />
      </div>}
    </div>
    <p className="field-help">Original version {source.version} / Page {pageNumber}{pageCount && isPdf ? ` of ${pageCount}` : ""}{shownBoxes.length ? " / Validated source region outlined" : " / No highlight displayed"}</p>
  </div>;
}
