import { Plug } from "lucide-react";
import { Link } from "react-router";
import { ApiError, errorMessage, needsPayPalConnection, needsUpgrade } from "../../api/client";
import { UpgradePrompt } from "../billing/UpgradePrompt";
import { ErrorState } from "./ui";

/** A failed request: a "Connect PayPal" or "See plans" prompt when that is the fix, otherwise the error. */
export function QueryError({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  if (needsUpgrade(error)) {
    return <UpgradePrompt error={error} />;
  }
  if (needsPayPalConnection(error)) {
    const reconnect = error instanceof ApiError && error.code === "paypal_reconnect_required";
    return <ConnectPayPalPrompt reconnect={reconnect} />;
  }
  return <ErrorState message={errorMessage(error)} onRetry={onRetry} />;
}

export function ConnectPayPalPrompt({ reconnect = false }: { reconnect?: boolean }) {
  return (
    <div className="flex flex-col items-start gap-4 rounded-xl border border-brand/20 bg-brand-soft/50 p-5 sm:flex-row sm:items-center">
      <div aria-hidden className="grid size-10 shrink-0 place-items-center rounded-lg bg-brand-soft text-brand-ink">
        <Plug className="size-5" />
      </div>
      <div className="flex-1 text-sm">
        <p className="font-semibold text-ink">{reconnect ? "Reconnect your PayPal account" : "Connect your PayPal account"}</p>
        <p className="mt-0.5 text-muted">
          {reconnect
            ? "The saved PayPal credentials can no longer be used. Connect your PayPal app again."
            : "Owlvoice reads your invoices and payment history from PayPal. Connect your PayPal Sandbox app to get started."}
        </p>
      </div>
      <Link
        to="/integrations"
        className="inline-flex items-center gap-1.5 rounded-lg bg-brand px-3.5 py-2 text-sm font-semibold text-on-brand hover:bg-brand-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
      >
        Connect PayPal
      </Link>
    </div>
  );
}
