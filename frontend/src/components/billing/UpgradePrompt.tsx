import { CreditCard } from "lucide-react";
import { Link } from "react-router";
import type { ApiError } from "../../api/client";

/** Shown instead of a generic error when the workspace's plan blocks the request (HTTP 402). */
export function UpgradePrompt({ error, compact = false }: { error: ApiError; compact?: boolean }) {
  const limitReached = error.code === "plan_limit_reached";
  const title = limitReached ? "Plan limit reached" : "Owlvoice is paused";

  return (
    <div
      role="alert"
      className={`flex flex-col items-start gap-3 rounded-xl border border-brand/20 bg-brand-soft/50 sm:flex-row sm:items-center ${
        compact ? "p-3" : "p-5"
      }`}
    >
      {!compact && (
        <div aria-hidden className="grid size-10 shrink-0 place-items-center rounded-lg bg-brand-soft text-brand-ink">
          <CreditCard className="size-5" />
        </div>
      )}
      <div className={`flex-1 ${compact ? "text-xs" : "text-sm"}`}>
        <p className="font-semibold text-ink">{title}</p>
        <p className="mt-0.5 text-muted">{error.message}</p>
      </div>
      <Link
        to="/billing"
        className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-brand px-3.5 py-2 text-sm font-semibold text-on-brand hover:bg-brand-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
      >
        See plans
      </Link>
    </div>
  );
}
