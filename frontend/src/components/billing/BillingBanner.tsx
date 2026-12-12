import { Link, useLocation } from "react-router";
import { useBilling } from "../../api/hooks";
import type { BillingInfo } from "../../api/types";
import { formatDate } from "../../lib/format";

// The trial banner appears in the trial's last days only.
const TRIAL_WARNING_DAYS = 3;

interface Banner {
  tone: "warning" | "danger";
  text: string;
  cta: string;
}

function billingBanner(billing: BillingInfo): Banner | null {
  switch (billing.status) {
    case "trialing": {
      const days = billing.trial_days_left ?? 0;
      if (days > TRIAL_WARNING_DAYS) return null;
      const when = days <= 1 ? "today" : `in ${days} days`;
      return { tone: "warning", text: `Your free trial ends ${when}. Choose a plan to keep Owlvoice working.`, cta: "Choose a plan" };
    }
    case "past_due":
      return {
        tone: "warning",
        text: "Your last subscription payment failed. PayPal will retry; update your payment method in PayPal to avoid interruption.",
        cta: "View billing",
      };
    case "read_only":
      return {
        tone: "danger",
        text:
          billing.subscription_status === null
            ? "Your free trial has ended. Your data is safe, but Owlvoice is paused until you choose a plan."
            : "Your subscription is not active. Your data is safe, but Owlvoice is paused until you subscribe again.",
        cta: "Choose a plan",
      };
    case "cancelling":
      return {
        tone: "warning",
        text: `Your subscription is cancelled. Owlvoice keeps working until ${formatDate(billing.current_period_end)}.`,
        cta: "Resubscribe",
      };
    default:
      return null;
  }
}

const TONES: Record<Banner["tone"], string> = {
  warning: "border-warning/30 bg-warning-soft text-warning-ink",
  danger: "border-danger/20 bg-danger-soft text-danger-ink",
};

/** A banner across the app when the trial is ending, a payment failed or the workspace is read-only. */
export function BillingBanner() {
  const { data } = useBilling();
  const { pathname } = useLocation();
  const banner = data ? billingBanner(data) : null;
  if (!banner || pathname === "/billing") return null;

  return (
    <div
      role="status"
      className={`mb-6 flex flex-col gap-3 rounded-xl border px-4 py-3 text-sm sm:flex-row sm:items-center sm:justify-between ${TONES[banner.tone]}`}
    >
      <p className="font-medium">{banner.text}</p>
      <Link
        to="/billing"
        className="inline-flex shrink-0 items-center justify-center rounded-lg bg-inverse px-3 py-1.5 text-xs font-semibold text-white hover:bg-inverse/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
      >
        {banner.cta}
      </Link>
    </div>
  );
}
