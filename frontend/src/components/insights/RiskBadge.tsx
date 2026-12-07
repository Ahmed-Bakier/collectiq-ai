import type { RiskLevel } from "../../api/types";

const BADGE = "inline-flex shrink-0 items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset";

const RISK_STYLES: Record<RiskLevel, { label: string; className: string }> = {
  high: { label: "High risk", className: "bg-danger-soft text-danger-ink ring-danger/20" },
  medium: { label: "Medium risk", className: "bg-warning-soft text-warning-ink ring-warning/20" },
  low: { label: "Low risk", className: "bg-success-soft text-success-ink ring-success/20" },
  new: { label: "New client", className: "bg-neutral-100 text-neutral-600 ring-neutral-200" },
};

export function RiskBadge({ level }: { level: RiskLevel }) {
  const style = RISK_STYLES[level];
  return <span className={`${BADGE} ${style.className}`}>{style.label}</span>;
}
