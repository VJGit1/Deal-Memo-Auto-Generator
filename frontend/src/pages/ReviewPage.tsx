import { motion } from "framer-motion";
import { useEffect, useRef, useState } from "react";
import { usePipeline } from "../context/PipelineContext";
import { PdfSourceViewer } from "../components/PdfSourceViewer";
import { editFinancialEvidence } from "../api";
import {
  CONFIDENCE_THRESHOLD,
  type Claim,
  type ClaimStatus,
  type EvidenceChunk,
  type FinancialEvidence,
  type FinancialReviewItem,
  type MemoSection,
  type SectionReviewState,
} from "../types";

const financialCheckLabels: Record<string, string> = {
  "The proposed metric does not match the selected row label.": "Metric label mismatch",
  "The selected cell does not contain a financial value.": "No amount in selected cell",
  "The proposed quote could not be uniquely anchored at that source line.": "Quote location unclear",
  "The passage must unambiguously associate one amount with one period.": "Amount and period could not be paired",
  "The proposed metric is absent from the passage.": "Metric missing from passage",
  "The proposed table cell is outside the supplied source.": "Cell outside source table",
  "The proposed quote starts on a different source line.": "Quote starts on another line",
};

function financialLocation(evidence: FinancialEvidence): string {
  const { source, doc_name, page_number } = evidence;
  if (source?.sheet) return [doc_name, source.sheet, source.cell].filter(Boolean).join(" · ");
  if (doc_name.toLowerCase().endsWith(".pdf")) return `${doc_name} · PDF page ${page_number}`;
  if (!source) return `${doc_name} · page ${page_number}`;
  return [doc_name, source.cell ?? (source.line ? `line ${source.line}` : null)].filter(Boolean).join(" · ");
}

function groupFinancialFigures(evidence: FinancialEvidence[]) {
  const figures = new Map<string, { figure: FinancialEvidence; sources: { evidence: FinancialEvidence; index: number }[] }>();
  evidence.forEach((figure, index) => {
    const key = JSON.stringify([
      figure.metric_name.trim().toLowerCase(), String(figure.value).replace(/\s+/g, "").toLowerCase(),
      figure.fiscal_year.trim().toUpperCase(), figure.currency ?? null, figure.scale ?? null,
      figure.unit ?? null, figure.basis ?? null, figure.reporting_status ?? null, figure.entity ?? null,
      figure.validation_status ?? "verified",
    ]);
    const group = figures.get(key) ?? { figure, sources: [] };
    if (!group.sources.some((source) => financialLocation(source.evidence) === financialLocation(figure)
      && source.evidence.source?.kind === figure.source?.kind)) {
      group.sources.push({ evidence: figure, index });
    }
    figures.set(key, group);
  });
  return Array.from(figures, ([key, group]) => ({ key, ...group }));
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
          {high ? "Claims grounded" : "Review Required"} · {(sec.confidence_score * 100).toFixed(0)}%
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
  const { result, busy, error, saveSection, reverify, approve, refreshResult, acknowledgeFinancialItems } = usePipeline();
  const [ackReason, setAckReason] = useState("");
  const [tab, setTab] = useState<"sections" | "financial" | "flags">("sections");
  const [traceIdx, setTraceIdx] = useState(0);
  const [figureIndex, setFigureIndex] = useState(0);
  const [pdfOpen, setPdfOpen] = useState(false);
  const evidencePreview = useRef<HTMLElement>(null);
  const [reasonFilter, setReasonFilter] = useState("");
  const [visibleCandidates, setVisibleCandidates] = useState(12);
  const [activeIssue, setActiveIssue] = useState<FinancialReviewItem | null>(null);
  const [savingEvidence, setSavingEvidence] = useState(false);
  const [evidenceError, setEvidenceError] = useState("");

  if (!result) {
    return <p style={{ color: "var(--muted)" }}>No memo generated yet.</p>;
  }

  const { memo } = result;
  const threshold = result.confidence_threshold ?? CONFIDENCE_THRESHOLD;
  const pending = result.pending_sections ?? memo.sections
    .filter((s) => s.confidence_score < threshold)
    .filter((s) => !result.review_state?.sections?.[s.title]?.approved)
    .map((s) => s.title);
  const allEvidence = memo.sections.flatMap((s) => s.financial_evidence);
  const financialFigures = groupFinancialFigures(allEvidence);
  const sourceIssues = (memo.document_coverage ?? []).filter((source) =>
    source.unreadable.length > 0 || source.skipped.length > 0 || source.warnings.length > 0
  );
  const traceSec = memo.sections[traceIdx];
  const traceClaims = traceSec?.claims ?? [];
  const traceChunks = traceSec?.evidence_chunks ?? [];
  const financialReview = memo.financial_review ?? [];
  const financialSources = new Set(allEvidence.map((figure) => figure.doc_name)).size;
  const fin = result.financial_summary;
  const financeNeedsAttention = fin ? fin.level !== "ok" : allEvidence.length === 0 || financialReview.length > 0;
  const exportBlockers = result.export_blockers ?? [];
  const claimCounts = memo.sections.reduce((counts, section) => ({
    supported: counts.supported + (section.verification_summary?.supported
      ?? section.claims?.filter((claim) => claim.status === "supported").length ?? 0),
    total: counts.total + (section.verification_summary?.total_claims ?? section.claims?.length ?? 0),
  }), { supported: 0, total: 0 });
  const activeFigure = allEvidence[figureIndex] ?? allEvidence[0];
  const activePreview = result.source_previews?.[activeFigure?.observation_id ?? String(allEvidence.indexOf(activeFigure))];
  const financialBlockers = Object.entries(result.financial_blockers ?? {});
  const sourceRow = activeFigure?.source && activeFigure.source.line == null && activeFigure.source.kind !== "chart"
    ? activeFigure.source_quote.split(" | ").map((cell) => cell.trim()).filter(Boolean)
    : [];
  const reasonCounts = new Map<string, number>();
  for (const item of financialReview) {
    reasonCounts.set(item.reason, (reasonCounts.get(item.reason) ?? 0) + 1);
  }
  const candidates = reasonFilter ? financialReview.filter((item) => item.reason === reasonFilter) : financialReview;
  const reviewViews = {
    sections: "Memo sections",
    financial: "Financial evidence",
    flags: "Discrepancies",
  } as const;

  return (
    <div className="review-page">
      <header className="review-heading">
        <div>
          <h1>{memo.company_name}</h1>
          {pending.length > 0 && <p className="review-pending">{pending.join(" · ")}</p>}
        </div>
        <span className={`review-status ${exportBlockers.length || pending.length || financeNeedsAttention ? "is-attention" : "is-ready"}`}>
          {pending.length > 0 ? `${pending.length} ${pending.length === 1 ? "section needs" : "sections need"} review`
            : result.export_allowed === false ? "Export blocked"
            : fin?.open_items ? "Export allowed · financial items acknowledged"
            : financeNeedsAttention ? "No verified financial figures" : "Ready to export"}
        </span>
      </header>

      {error && <div className="error-box">{error}</div>}

      <div className="review-workspace">
        <aside className="review-sidebar">
          <nav className="review-tabs" aria-label="Review views">
            {(["sections", "financial", "flags"] as const).map((view) => (
              <button key={view} className="review-tab" aria-pressed={tab === view} onClick={() => setTab(view)}>
                {reviewViews[view]}
              </button>
            ))}
          </nav>
          <dl className="review-facts">
            <div title="Memo claims supported by cited excerpts"><dt>Memo claims supported</dt><dd>{claimCounts.total ? `${claimCounts.supported}/${claimCounts.total}` : "—"}</dd></div>
            <div><dt>Verified figures</dt><dd>{fin ? fin.verified : financialFigures.filter(({ figure }) =>
              figure.validation_status !== "unresolved" && figure.validation_status !== "rejected").length}</dd></div>
            <div title="Unresolved figures plus source regions that never became verified figures">
              <dt>Unresolved financial items</dt><dd>{fin ? fin.open_items : financialReview.length}</dd></div>
            {fin && fin.rejected > 0 && <div><dt>Rejected figures</dt><dd>{fin.rejected}</dd></div>}
          </dl>
          {exportBlockers.length > 0 && (
            <div className="review-notice review-notice-warning">
              <h3>Blocking export</h3>
              <ul>{exportBlockers.map((reason) => <li key={reason}>{reason}</li>)}</ul>
            </div>
          )}
          {fin && fin.open_items > 0 && !fin.acknowledged && (
            <form
              className="review-notice"
              onSubmit={(event) => {
                event.preventDefault();
                void acknowledgeFinancialItems(ackReason.trim()).then(() => setAckReason(""), () => undefined);
              }}
            >
              <h3>Accept unresolved items</h3>
              <label>
                Reason
                <textarea value={ackReason} onChange={(e) => setAckReason(e.target.value)} maxLength={1000} required />
              </label>
              <button type="submit" className="hitl-btn" disabled={busy || !ackReason.trim()}>
                Export with {fin.open_items} unresolved
              </button>
            </form>
          )}
          {fin?.acknowledged && fin.acknowledgment && (
            <p className="review-pending">Unresolved items acknowledged: {fin.acknowledgment.reason}</p>
          )}
          <details className="review-job-id">
            <summary>Job ID</summary>
            <code>{result.job_id}</code>
          </details>
        </aside>
        <main className="review-content">
          <h2>{reviewViews[tab]}</h2>
          {financialBlockers.length > 0 && (
            <details className="review-notice coverage-issues">
              <summary>Financial statements blocking export ({financialBlockers.length} sections)</summary>
              {financialBlockers.map(([title, statements]) => (
                <div key={title}>
                  <p><strong>{title}</strong></p>
                  {statements.map((statement, index) => <p key={index}>{statement}</p>)}
                </div>
              ))}
            </details>
          )}
          {sourceIssues.length > 0 && (
            <details className="coverage-issues review-notice">
              <summary>Source parsing issues ({sourceIssues.length})</summary>
              {sourceIssues.map((source) => (
                <div key={source.document}>
                  <p><strong>{source.document}</strong></p>
                  {source.unreadable.length > 0 && <p>Unreadable {source.unit}s · {source.unreadable.join(", ")}</p>}
                  {source.skipped.length > 0 && <p>Skipped {source.unit}s · {source.skipped.join(", ")}</p>}
                  {source.warnings.map((warning, index) => <p key={index}>{warning}</p>)}
                </div>
              ))}
            </details>
          )}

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
        {!activeFigure && (
          <div className={`review-notice ${financialReview.length ? "review-notice-warning" : ""}`}>
            <h3>{financialReview.length ? "No figures verified" : "No financial figures found"}</h3>
            <p>{financialReview.length
              ? `${financialReview.length} candidates failed source checks. They are excluded from the financial evidence table and discrepancy checks.`
              : "This run returned no source-verified figures for the memo's financial evidence table."}</p>
          </div>
        )}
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
              <th>Sources</th>
            </tr>
          </thead>
          <tbody>
            {financialFigures.map(({ key, figure: ev, sources }) => (
              <tr key={key} className={sources.some((source) => source.evidence === activeFigure) ? "is-selected" : undefined}>
                <td>{ev.metric_name}{ev.entity && <small className="evidence-entity">{ev.entity}</small>}
                  {ev.validation_status && ev.validation_status !== "verified" && (
                    <small className="evidence-entity">{ev.validation_status} · excluded from export</small>
                  )}</td>
                <td className="evidence-amount">
                  {ev.value}
                  {!/\d\s*(?:[kmbt]|mm|bn|thousand|million|billion)\s*\)?$/i.test(String(ev.value)) && (
                    <small>{financialScale(ev) ?? (ev.currency ? "Scale not stated" : "")}</small>
                  )}
                </td>
                <td>{ev.fiscal_year}</td>
                <td>{financialBasis(ev)}</td>
                <td>
                  <div className="evidence-source-buttons">
                    {sources.map(({ evidence, index }) => {
                      const isPdf = evidence.doc_name.toLowerCase().endsWith(".pdf");
                      const location = financialLocation(evidence);
                      const chart = evidence.source?.kind === "chart";
                      return (
                        <button key={index} className="evidence-source-button" type="button" aria-pressed={evidence === activeFigure}
                          aria-label={`Show source for ${ev.metric_name}, ${ev.fiscal_year}: ${location}`}
                          title={location}
                          onClick={() => {
                            setFigureIndex(index);
                            setEvidenceError("");
                            setPdfOpen(isPdf);
                            if (window.matchMedia("(max-width: 1100px)").matches) {
                              evidencePreview.current?.scrollIntoView({ block: "start" });
                            }
                          }}>
                          {isPdf ? `${chart ? "Chart · " : ""}Page ${evidence.page_number}` : evidence.source?.cell ?? "View source"}
                        </button>
                      );
                    })}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
          </table>
          </div>
          <aside ref={evidencePreview} className="evidence-preview" aria-live="polite" aria-label="Selected figure source">
            <p className="evidence-location">
              {financialLocation(activeFigure)}{activeFigure.source?.kind === "chart" && " · Chart"}
            </p>
            {pdfOpen && activeFigure.doc_name.toLowerCase().endsWith(".pdf") && (
              <PdfSourceViewer
                key={`${result.job_id}-${activeFigure.doc_name}-${activeFigure.page_number}`}
                jobId={result.job_id}
                preview={activePreview}
                pageNumber={activeFigure.page_number}
                sourceKind={activeFigure.source?.kind}
                onClose={() => setPdfOpen(false)}
              />
            )}
            <h3>{activeFigure.metric_name}</h3>
            {activeFigure.entity && <p className="evidence-entity">{activeFigure.entity}</p>}
            <p className="evidence-preview-value">{activeFigure.value} <span>{activeFigure.fiscal_year}</span></p>
            {activeFigure.source ? (
              <dl className="evidence-fields">
                {activeFigure.unit !== "percentage" && <><dt>Currency</dt><dd>{activeFigure.currency === "$" ? "$ (currency code not stated)" : activeFigure.currency ?? "Not stated"}</dd></>}
                <dt>Units</dt><dd>{financialScale(activeFigure) ?? "Not stated"}</dd>
                <dt>Basis</dt><dd>{financialBasis(activeFigure)}</dd>
                {activeFigure.extraction_method && <><dt>Extraction</dt><dd>{activeFigure.extraction_method}</dd></>}
                {activeFigure.validation_status && <><dt>Status</dt><dd>{activeFigure.validation_status}</dd></>}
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
            {activeFigure.review_note && <p className="review-pending">{activeFigure.review_note}</p>}
            {activeFigure.observation_id && (
              <details key={activeFigure.observation_id} open={activeFigure.validation_status === "unresolved"}>
                <summary>Review this figure</summary>
                <form className="evidence-edit" onSubmit={async (event) => {
                  event.preventDefault();
                  const fields = new FormData(event.currentTarget);
                  setSavingEvidence(true);
                  setEvidenceError("");
                  try {
                    await editFinancialEvidence(result.job_id, activeFigure.observation_id!, {
                      action: String(fields.get("action")),
                      reason: String(fields.get("reason")),
                      value: String(fields.get("value") ?? "").trim() || null,
                    });
                    await refreshResult();
                  } catch (cause) {
                    setEvidenceError(cause instanceof Error ? cause.message : "Evidence update failed.");
                  } finally {
                    setSavingEvidence(false);
                  }
                }}>
                  <label>Decision <select name="action" defaultValue={activeFigure.validation_status === "unresolved" ? "restore" : "correct"}>
                    <option value="correct">Propose a correction</option>
                    <option value="reject">Reject printed figure</option>
                    <option value="restore">Confirm figure as printed</option>
                  </select></label>
                  <label>Proposed value <input name="value" maxLength={100} /></label>
                  <label>Reason <textarea name="reason" maxLength={1000} required /></label>
                  <p>A different amount stays unresolved until it has its own verified source.</p>
                  <button className="hitl-btn" disabled={savingEvidence || busy}>Save decision</button>
                  {evidenceError && <p role="alert">{evidenceError}</p>}
                </form>
              </details>
            )}
          </aside>
        </div>
        )}
        {financialReview.length > 0 && (
          <div className="candidate-panel">
            <div className="candidate-toolbar">
              <h3>Unresolved regions and proposals <span>{financialReview.length}</span></h3>
              <label>
                Source check
                <select value={reasonFilter} onChange={(e) => {
                  setReasonFilter(e.target.value);
                  setVisibleCandidates(12);
                }}>
                  <option value="">All source checks ({financialReview.length})</option>
                  {Array.from(reasonCounts).sort((a, b) => b[1] - a[1]).map(([reason, count]) => (
                    <option key={reason} value={reason}>{financialCheckLabels[reason] ?? reason} ({count})</option>
                  ))}
                </select>
              </label>
            </div>
            <div className="candidate-table-wrap">
              <table className="fin-table candidate-table">
                <thead><tr><th>Metric</th><th>Proposed value</th><th>Source</th><th>Why it failed</th></tr></thead>
                <tbody>
                  {candidates.slice(0, visibleCandidates).map((item, index) => (
                    <tr key={index}>
                      <td>{item.metric || "Source excerpt"}</td>
                      <td>{item.value || "—"}{item.fiscal_year && <small>{item.fiscal_year}</small>}</td>
                      <td>{item.document}{(item.sheet || item.document.toLowerCase().endsWith(".pdf")) && (
                        <small>{item.sheet || `Page ${item.page}`}</small>
                      )}{item.region_id && result.source_previews?.[item.region_id] && (
                        <button type="button" className="evidence-source-button" onClick={() => setActiveIssue(item)}>
                          Inspect {item.kind ?? "region"}
                        </button>
                      )}</td>
                      <td title={item.reason}>{financialCheckLabels[item.reason] ?? item.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {activeIssue?.region_id && (
              <div className="evidence-preview" aria-label="Unresolved source">
                <PdfSourceViewer key={activeIssue.region_id} jobId={result.job_id}
                  pageNumber={activeIssue.page} preview={result.source_previews?.[activeIssue.region_id]}
                  onClose={() => setActiveIssue(null)} />
              </div>
            )}
            <div className="candidate-footer">
              <span>Showing {Math.min(visibleCandidates, candidates.length)} of {candidates.length}</span>
              {candidates.length > visibleCandidates && (
                <button type="button" className="hitl-btn" onClick={() => setVisibleCandidates((count) => count + 12)}>
                  Show more
                </button>
              )}
            </div>
          </div>
        )}
        </section>
      )}

      {tab === "flags" && (
        <div className="review-stack">
          {memo.flags.length === 0 ? (
            <div className="review-notice">
              <h3>{financialSources < 2 || memo.financial_comparison_pairs === 0 ? "Comparison not run" : "No discrepancies flagged"}</h3>
              <p>{financialSources === 0
                ? `This run has zero source-verified figures. Cross-document checks require matching figures from two documents.`
                : financialSources === 1
                  ? "Verified figures came from one document. Add an independent document with figures for the same metric and period to compare them."
                  : memo.financial_comparison_pairs === 0
                    ? "No figures qualified as comparable across these documents. Compare metrics, periods, reporting bases, and currency."
                    : "Discrepancy checks apply to matching metrics, periods, and reporting bases from separate documents."}</p>
              {financialSources === 0 && (
                <button type="button" className="hitl-btn" onClick={() => setTab("financial")}>View financial evidence</button>
              )}
            </div>
          ) : (
            memo.flags.map((f, i) => (
              <div key={i} className="flag-card">
                {f}
              </div>
            ))
          )}
        </div>
      )}
        </main>
      </div>
    </div>
  );
}
