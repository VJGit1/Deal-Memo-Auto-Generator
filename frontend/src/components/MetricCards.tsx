import { motion } from "framer-motion";
import type { FinancialSummary, PipelineStats } from "../types";

export function MetricCards({ stats, financial }: { stats: PipelineStats; financial?: FinancialSummary }) {
  const claimRate =
    stats.supported_claim_rate != null
      ? `${(stats.supported_claim_rate * 100).toFixed(0)}%`
      : "—";

  const comparison = stats.doc_count < 2
    ? `Not run (${stats.doc_count === 1 ? "1 source" : "no second source"})`
    : stats.flag_count;

  const items = [
    { label: "Documents", value: stats.doc_count },
    { label: "Chunks Indexed", value: stats.chunk_count },
    { label: "Sections", value: stats.section_count },
    { label: "Cross-document check", value: comparison, warn: stats.doc_count >= 2 && stats.flag_count > 0 },
    { label: "Memo claims grounded", value: claimRate },
    ...(financial
      ? [{
          label: "Financial figures verified",
          value: financial.open_items ? `${financial.verified} · ${financial.open_items} open` : financial.verified,
          warn: financial.open_items > 0 || financial.verified === 0,
        }]
      : []),
  ];

  return (
    <div className="metrics">
      {items.map((item, i) => (
        <motion.div
          key={item.label}
          className="metric-card"
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ delay: i * 0.08 }}
        >
          <div className="metric-value" style={"warn" in item && item.warn ? { color: "#f6d286" } : undefined}>
            {item.value}
          </div>
          <div className="metric-label">{item.label}</div>
        </motion.div>
      ))}
    </div>
  );
}
