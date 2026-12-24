import { useCallback, useEffect, useRef, useState } from "react";
import type { SourcePreview } from "../types";

const highlightLabels = {
  value: "Cited value",
  passage: "Cited passage",
  row: "Row label",
  period: "Period header",
  region: "Unresolved region",
};

export function PdfSourceViewer({ jobId, preview, pageNumber, sourceKind, onClose }: {
  jobId: string;
  preview?: SourcePreview;
  pageNumber: number;
  sourceKind?: "table" | "chart" | "prose" | null;
  onClose: () => void;
}) {
  const [zoomed, setZoomed] = useState(false);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const viewport = useRef<HTMLDivElement>(null);
  const image = useRef<HTMLImageElement>(null);
  const primary = preview?.highlights.find(({ kind }) => kind === "value" || kind === "passage" || kind === "region");

  const revealCitation = useCallback(() => {
    const scroller = viewport.current;
    const page = image.current;
    if (!scroller || !page || !primary?.box || !page.naturalWidth) return;
    const [left, top, right, bottom] = primary.box;
    scroller.scrollTo({
      left: (left + right) * page.clientWidth / 2 - scroller.clientWidth / 2,
      top: (top + bottom) * page.clientHeight / 2 - scroller.clientHeight / 2,
    });
  }, [primary]);

  useEffect(() => {
    revealCitation();
  }, [revealCitation, zoomed, loadState]);

  const unavailable = !preview || loadState === "error";
  const labels = sourceKind === "chart"
    ? { ...highlightLabels, row: "Chart title", period: "Year label" }
    : highlightLabels;
  return (
    <section className="pdf-source-viewer" aria-label={`Source PDF page ${pageNumber}`}>
      <div className="pdf-source-toolbar">
        <strong>PDF page {pageNumber}</strong>
        <div>
          {!unavailable && (
            <button type="button" className="evidence-source-button" onClick={() => setZoomed(!zoomed)}>
              {zoomed ? "Fit width" : "Zoom in"}
            </button>
          )}
          <button type="button" className="evidence-source-button" onClick={onClose}>Close PDF</button>
        </div>
      </div>
      {unavailable ? (
        <p className="evidence-metadata">This PDF preview is unavailable. The source excerpt is below.</p>
      ) : (
        <>
          {loadState === "loading" && <p className="evidence-metadata" role="status">Loading source page…</p>}
          <div className="pdf-source-viewport" ref={viewport}>
            <div className="pdf-source-page" style={{ width: zoomed ? "175%" : "100%" }}>
              <img
                ref={image}
                src={`/api/pipeline/${encodeURIComponent(jobId)}/source-page/${preview.page_id}`}
                alt={`Original PDF page ${pageNumber}`}
                onLoad={() => setLoadState("ready")}
                onError={() => setLoadState("error")}
              />
              {loadState === "ready" && preview.highlights.map(({ kind, box }, index) => {
                const [left, top, right, bottom] = box;
                return <span
                  key={`${kind}-${index}`}
                  aria-hidden="true"
                  className={`pdf-source-mark pdf-source-mark-${kind}`}
                  style={{ left: `${left * 100}%`, top: `${top * 100}%`, width: `${(right - left) * 100}%`, height: `${(bottom - top) * 100}%` }}
                />;
              })}
            </div>
          </div>
          {loadState === "ready" && (
            <p className="evidence-metadata">
              {preview.highlights.length ? preview.highlights.map(({ kind }) => labels[kind]).join(" · ") : "Source page only. No verified highlight coordinates."}
            </p>
          )}
        </>
      )}
    </section>
  );
}
