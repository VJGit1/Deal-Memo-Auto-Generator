import { motion } from "framer-motion";
import { useEffect, useState } from "react";
import { usePipeline } from "../context/PipelineContext";
import { MetricCards } from "../components/MetricCards";
import { PdfSourceViewer } from "../components/PdfSourceViewer";
import {
  CONFIDENCE_THRESHOLD,
  type Claim,
  type ClaimStatus,
  type EvidenceChunk,
  type FinancialEvidence,
  type MemoSection,
  type SectionReviewState,
} from "../types";

function financialLocation(evidence: FinancialEvidence): string {
  const { source, doc_name, page_number } = evidence;
  if (source?.sheet) return [doc_name, source.sheet, source.cell].filter(Boolean).join(" · ");
  if (doc_name.toLowerCase().endsWith(".pdf")) return `${doc_name} · PDF page ${page_number}`;
  if (!source) return `${doc_name} · page ${page_number}`;
  return [doc_name, source.cell ?? (source.line ? `line ${source.line}` : null)].filter(Boolean).join(" · ");
}

function financialScale(evidence: FinancialEvidence): string | undefined {
  const units: Record<number, string> = { 1_000: "Thousands", 1_000_000: "Millions", 1_000_000_000: "Billions" };
  if (evidence.unit === "percentage") return "Percent";
  return evidence.scale && evidence.scale > 1
    ? units[evidence.scale] ?? `×${evidence.scale.toLocaleString()}`
    : undefined;
}

function financialBasis(evidence: FinancialEvidence): string {
  const basis = [evidence.reporting_status, evidence.basis].filter(Boolean).join(" · ");
  return basis ? basis[0].toUpperCase() + basis.slice(1) : "Not stated";
}

function claimQuotes(claim: Claim, evidence: EvidenceChunk[]): string {
  const byId = Object.fromEntries(evidence.map((e) => [e.id, e]));
  const quotes = claim.citation_ids
    .map((id) => byId[id])
    .filter(Boolean)
    .map((e) => `[${e.doc} p.${e.page}] “${e.quote.slice(0, 180)}${e.quote.length > 180 ? "…" : ""}”`);
  return quotes.length ? quotes.join("\n\n") : "No cited quotes";
}

function ClaimChip({ claim, evidence }: { claim: Claim; evidence: EvidenceChunk[] }) {
  const label: Record<ClaimStatus, string> = {
    supported: "Supported",
    unsupported: "Unsupported",
    contradicted: "Contradicted",
    insufficient: "Insufficient",
  };
  return (
    <span className={`claim-chip claim-${claim.status}`} title={claimQuotes(claim, evidence)}>
      <span className="claim-chip-status">{label[claim.status]}</span>
      <span className="claim-chip-text">{claim.text}</span>
    </span>
  );
}

function SectionEditor({
  sec,
  index,
  review,
  disabled,
  onSave,
  onReverify,
  onApprove,
}: {
  sec: MemoSection;
  index: number;
  review?: SectionReviewState;
  disabled: boolean;
  onSave: (content: string, claims: Claim[]) => Promise<void>;
  onReverify: () => Promise<void>;
  onApprove: (overrideReason?: string) => Promise<void>;
}) {
  const high = sec.confidence_score >= CONFIDENCE_THRESHOLD;
  const [content, setContent] = useState(sec.content);
  const [claims, setClaims] = useState<Claim[]>(sec.claims ?? []);
  const [overrideReason, setOverrideReason] = useState("");
  const [dirty, setDirty] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  useEffect(() => {
    setContent(sec.content);
    setClaims(sec.claims ?? []);
    setDirty(false);
  }, [sec.content, sec.claims, sec.confidence_score, sec.title]);

  const evidence = sec.evidence_chunks ?? [];
  const rate = sec.verification_summary?.supported_claim_rate;
  const approved = Boolean(review?.approved);
  const needsReview = !high && !approved;

  const updateClaimText = (id: string, text: string) => {
    setClaims((prev) => prev.map((c) => (c.id === id ? { ...c, text } : c)));
    setDirty(true);
  };

  const handleSave = async () => {
    setLocalError(null);
    try {
      await onSave(content, claims);
      setDirty(false);
    } catch (e) {
      setLocalError(e instanceof Error ? e.message : "Save failed");
    }
  };

  const handleReverify = async () => {
    setLocalError(null);
    try {
      if (dirty) await onSave(content, claims);
      await onReverify();
      setDirty(false);
    } catch (e) {
      setLocalError(e instanceof Error ? e.message : "Re-verify failed");
    }
  };

  const handleApprove = async (withOverride: boolean) => {
    setLocalError(null);
    try {
      if (dirty) await onSave(content, claims);
      const reason = withOverride ? overrideReason.trim() : undefined;
      if (withOverride && !reason) {
        setLocalError("Override requires a reason");
        return;
      }
      await onApprove(reason);
      setDirty(false);
    } catch (e) {
      setLocalError(e instanceof Error ? e.message : "Approve failed");
    }
  };

  return (
    <motion.div
      className={`section-card ${needsReview ? "section-needs-review" : ""} ${approved ? "section-approved" : ""}`}
      initial={{ opacity: 0, y: 16 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay: index * 0.08 }}
    >
      <div className="section-card-header">
        <strong>{sec.title}</strong>
        <span className={`ribbon ${high ? "ribbon-high" : "ribbon-low"}`}>
          {high ? "Verified" : "Review Required"} · {(sec.confidence_score * 100).toFixed(0)}%
          {rate != null ? ` · claims ${(rate * 100).toFixed(0)}%` : ""}
        </span>
        {approved && (
          <span className="ribbon ribbon-approved">
            Approved{review?.override_reason ? " · override" : ""}
          </span>
        )}
      </div>

      <label className="field-label" htmlFor={`sec-content-${index}`}>
        Section content
      </label>
      <textarea
        id={`sec-content-${index}`}
        className="section-textarea"
        value={content}
        disabled={disabled}
        onChange={(e) => {
          setContent(e.target.value);
          setDirty(true);
        }}
        rows={6}
      />

      {claims.length > 0 && (
        <div className="claim-edit-list">
          <div className="field-label">Claims</div>
          {claims.map((c) => (
            <div key={c.id} className="claim-edit-row">
              <span className={`claim-chip claim-${c.status}`} title={claimQuotes(c, evidence)}>
                <span className="claim-chip-status">{c.status}</span>
              </span>
              <input
                className="claim-edit-input"
                value={c.text}
                disabled={disabled}
                onChange={(e) => updateClaimText(c.id, e.target.value)}
              />
            </div>
          ))}
        </div>
      )}

      <div className="hitl-actions">
        <button type="button" className="hitl-btn" disabled={disabled || !dirty} onClick={handleSave}>
          Save
        </button>
        <button type="button" className="hitl-btn" disabled={disabled} onClick={handleReverify}>
          Re-verify
        </button>
        <button
          type="button"
          className="hitl-btn hitl-btn-primary"
          disabled={disabled || approved}
          onClick={() => handleApprove(false)}
        >
          Approve
        </button>
      </div>

      {!high && (
        <div className="override-row">
          <input
            className="override-input"
            placeholder="Override reason (optional with Approve; required for Override)"
            value={overrideReason}
            disabled={disabled || approved}
            onChange={(e) => setOverrideReason(e.target.value)}
          />
          <button
            type="button"
            className="hitl-btn hitl-btn-amber"
            disabled={disabled || approved}
            onClick={() => handleApprove(true)}
          >
            Override
          </button>
        </div>
      )}

      {localError && <p className="hitl-inline-error">{localError}</p>}

      <div className="citation-row">
        {sec.citations.map((c, i) => (
          <span key={i} className="citation-chip">
            {c.doc} p.{c.page}
          </span>
        ))}
      </div>
    </motion.div>
  );
}

export function ReviewPage() {
  const { result, busy, error, saveSection, reverify, approve } = usePipeline();
  const [tab, setTab] = useState<"sections" | "financial" | "flags" | "coverage">("sections");
  const [traceIdx, setTraceIdx] = useState(0);
  const [figureIndex, setFigureIndex] = useState(0);
  const [pdfOpen, setPdfOpen] = useState(false);

  if (!result) {
    return <p style={{ color: "var(--muted)" }}>No memo generated yet.</p>;
  }

  const { memo, stats } = result;
  const threshold = result.confidence_threshold ?? CONFIDENCE_THRESHOLD;
  const pending = result.pending_sections ?? memo.sections
    .filter((s) => s.confidence_score < threshold)
    .filter((s) => !result.review_state?.sections?.[s.title]?.approved)
    .map((s) => s.title);
  const allEvidence = memo.sections.flatMap((s) => s.financial_evidence);
  const traceSec = memo.sections[traceIdx];
  const traceClaims = traceSec?.claims ?? [];
  const traceChunks = traceSec?.evidence_chunks ?? [];
  const financialReview = memo.financial_review ?? [];
  const activeFigure = allEvidence[figureIndex] ?? allEvidence[0];
  const activePreview = result.source_previews?.[allEvidence.indexOf(activeFigure)];
  const sourceRow = activeFigure?.source && activeFigure.source.line == null
    ? activeFigure.source_quote.split(" | ").map((cell) => cell.trim()).filter(Boolean)
    : [];
  const reviewGroups = new Map<string, typeof financialReview>();
  for (const item of financialReview) {
    const group = reviewGroups.get(item.reason) ?? [];
    group.push(item);
    reviewGroups.set(item.reason, group);
  }

  return (
    <div className="review-page">
      <header className="review-heading">
        <h2>{memo.company_name}</h2>
        <span className={`review-status ${pending.length ? "is-attention" : "is-ready"}`}>
          {pending.length ? `${pending.length} ${pending.length === 1 ? "section needs" : "sections need"} review` : "Ready to export"}
        </span>
      </header>
      {pending.length > 0 && <p className="review-pending">{pending.join(" · ")}</p>}

      {error && <div className="error-box">{error}</div>}

      <MetricCards stats={stats} />

      <div className="tabs">
        {(["sections", "financial", "flags", "coverage"] as const).map((t) => (
          <button key={t} className={`tab ${tab === t ? "active" : ""}`} aria-pressed={tab === t} onClick={() => setTab(t)}>
            {{ sections: "Memo Sections", financial: "Financial Evidence", flags: "Flags", coverage: "Document Coverage" }[t]}
          </button>
        ))}
      </div>

      {tab === "sections" && (
        <div className="split">
          <div>
            {memo.sections.map((sec, i) => (
              <SectionEditor
                key={sec.title}
                sec={sec}
                index={i}
                review={result.review_state?.sections?.[sec.title]}
                disabled={busy}
                onSave={(content, claims) => saveSection(sec.title, content, claims)}
                onReverify={() => reverify(sec.title)}
                onApprove={(reason) =>
                  approve([{ title: sec.title, override_reason: reason ?? null }])
                }
              />
            ))}
          </div>
          <div className="trace-panel">
            <h4 style={{ color: "var(--gold)" }}>Source Traceability</h4>
            <select
              value={traceIdx}
              onChange={(e) => setTraceIdx(Number(e.target.value))}
              style={{
                width: "100%",
                margin: "0.75rem 0",
                background: "var(--bg)",
                color: "var(--text)",
                border: "1px solid rgba(212,175,55,0.3)",
                padding: "0.5rem",
                borderRadius: "6px",
              }}
            >
              {memo.sections.map((s, i) => (
                <option key={s.title} value={i}>
                  {s.title}
                </option>
              ))}
            </select>
            {traceSec && (
              <>
                <p style={{ color: "var(--muted)", fontSize: "0.85rem" }}>{traceSec.title}</p>
                {traceClaims.length > 0 &&
                  traceClaims.map((c) => (
                    <div key={c.id} style={{ marginBottom: "0.75rem" }}>
                      <ClaimChip claim={c} evidence={traceChunks} />
                      {c.citation_ids.map((eid) => {
                        const ev = traceChunks.find((e) => e.id === eid);
                        if (!ev) return null;
                        return (
                          <div key={eid}>
                            <span className="citation-chip">
                              {ev.doc} p.{ev.page}
                            </span>
                            <div className="quote-block">&ldquo;{ev.quote.slice(0, 300)}&rdquo;</div>
                          </div>
                        );
                      })}
                    </div>
                  ))}
                {!traceClaims.length &&
                  traceSec.financial_evidence.slice(0, 5).map((ev, i) => (
                    <div key={i}>
                      <span className="citation-chip">
                      {financialLocation(ev)}
                      </span>
                      <div className="quote-block">&ldquo;{ev.source_quote.slice(0, 300)}&rdquo;</div>
                    </div>
                  ))}
              </>
            )}
          </div>
        </div>
      )}

      {tab === "financial" && (
        <section className="review-stack" aria-label="Financial evidence">
        {!activeFigure && <p>No figures passed the source checks.</p>}
        {activeFigure && (
        <div className="financial-workspace">
          <div className="financial-table-wrap">
          <table className="fin-table evidence-table">
          <thead>
            <tr>
              <th>Metric</th>
              <th>Amount</th>
              <th>Period</th>
              <th>Basis</th>
              <th>Source</th>
            </tr>
          </thead>
          <tbody>
            {allEvidence.map((ev, i) => (
              <tr key={i} className={ev === activeFigure ? "is-selected" : undefined}>
                <td>{ev.metric_name}</td>
                <td className="evidence-amount">
                  {ev.value}
                  <small>{financialScale(ev) ?? (ev.currency ? "Scale not stated" : "")}</small>
                </td>
                <td>{ev.fiscal_year}</td>
                <td>{financialBasis(ev)}</td>
                <td>
                  <button className="evidence-source-button" type="button" aria-pressed={ev === activeFigure}
                    aria-label={`Show source for ${ev.metric_name}, ${ev.fiscal_year}: ${financialLocation(ev)}`}
                    onClick={() => {
                      setFigureIndex(i);
                      setPdfOpen(ev.doc_name.toLowerCase().endsWith(".pdf"));
                    }}>
                    {ev.doc_name.toLowerCase().endsWith(".pdf") ? `Page ${ev.page_number}` : "View source"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
          </table>
          </div>
          <aside className="evidence-preview" aria-live="polite" aria-label="Selected figure source">
            <p className="evidence-location">{financialLocation(activeFigure)}</p>
            {pdfOpen && activeFigure.doc_name.toLowerCase().endsWith(".pdf") && (
              <PdfSourceViewer
                key={`${result.job_id}-${activeFigure.doc_name}-${activeFigure.page_number}`}
                jobId={result.job_id}
                preview={activePreview}
                pageNumber={activeFigure.page_number}
                onClose={() => setPdfOpen(false)}
              />
            )}
            <h3>{activeFigure.metric_name}</h3>
            <p className="evidence-preview-value">{activeFigure.value} <span>{activeFigure.fiscal_year}</span></p>
            {activeFigure.source ? (
              <dl className="evidence-fields">
                {activeFigure.unit !== "percentage" && <><dt>Currency</dt><dd>{activeFigure.currency === "$" ? "$ (currency code not stated)" : activeFigure.currency ?? "Not stated"}</dd></>}
                <dt>Units</dt><dd>{financialScale(activeFigure) ?? "Not stated"}</dd>
                <dt>Basis</dt><dd>{financialBasis(activeFigure)}</dd>
                <dt>Source header</dt><dd>{[activeFigure.source.period_label, activeFigure.source.reporting_header].filter(Boolean).join(" · ")}</dd>
              </dl>
            ) : <p className="evidence-metadata">Legacy citation</p>}
            {sourceRow.length > 1 ? (
              <>
                <ul className="evidence-source-row" aria-label="Non-empty cells in source row">
                  {sourceRow.map((cell, index) => <li key={index}>{cell}</li>)}
                </ul>
                <details><summary>Verbatim source row</summary><blockquote>{activeFigure.source_quote}</blockquote></details>
              </>
            ) : <blockquote>{activeFigure.source_quote}</blockquote>}
            {activeFigure.source?.context && activeFigure.source.context !== activeFigure.source_quote && (
              <details><summary>Source context</summary><p>{activeFigure.source.context}</p></details>
            )}
          </aside>
        </div>
        )}
        {financialReview.length > 0 && (
          <details className="review-disclosure">
            <summary>{financialReview.length} financial {financialReview.length === 1 ? "item needs" : "items need"} review</summary>
            {Array.from(reviewGroups, ([reason, items]) => (
              <details className="review-reason" key={reason}>
                <summary>{reason} <span>{items.length}</span></summary>
                <ul>
                  {items.map((item, index) => (
                    <li key={index}>
                      <strong>{[item.metric, item.value].filter(Boolean).join(" · ") || "Source excerpt"}</strong>
                      <span>{[item.document, item.sheet ?? (item.document.toLowerCase().endsWith(".pdf") ? `Page ${item.page}` : null)].filter(Boolean).join(" · ")}</span>
                    </li>
                  ))}
                </ul>
              </details>
            ))}
          </details>
        )}
        </section>
      )}

      {tab === "coverage" && (
        <div className="review-stack">
          {!memo.document_coverage?.length && <p>Coverage was not recorded for this run.</p>}
          {memo.document_coverage?.map((source) => (
            <div className="coverage-document" key={source.document}>
              <div className="coverage-summary">
                <strong>{source.document}</strong>
                <span className={`review-status ${source.read.length === source.available.length && source.read.length > 0 ? "is-ready" : "is-attention"}`}>
                  {source.read.length}/{source.available.length} {source.unit}{source.available.length === 1 ? "" : "s"} read
                </span>
              </div>
              {(source.unreadable.length > 0 || source.warnings.length > 0 || source.skipped.length > 0) && (
                <details className="coverage-issues">
                  <summary>Coverage notes</summary>
                  {source.unreadable.length > 0 && <p>Unreadable {source.unreadable.join(", ")}</p>}
                  {source.skipped.length > 0 && <p>Skipped {source.skipped.join(", ")}</p>}
                  {source.warnings.map((warning, index) => <p key={index}>{warning}</p>)}
                </details>
              )}
            </div>
          ))}
        </div>
      )}

      {tab === "flags" && (
        <div>
          {memo.flags.length === 0 ? (
            <p>{new Set(allEvidence.map((figure) => figure.doc_name)).size < 2
              ? "Cross-document comparison needs figures from at least two sources."
              : "No discrepancies flagged among comparable figures."}</p>
          ) : (
            memo.flags.map((f, i) => (
              <div key={i} className="flag-card">
                {f}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}
