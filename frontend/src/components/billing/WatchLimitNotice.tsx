import { Link } from "react-router";
import type { InvoiceAnalysisResponse } from "../../api/types";

/** "Watching 150 of 210 open invoices" when the plan's open-invoice limit leaves some out. */
export function WatchLimitNotice({ data }: { data: InvoiceAnalysisResponse }) {
  if (!data.open_invoice_limit || data.unwatched_open_invoices <= 0) return null;
  const total = data.summary.open_count + data.unwatched_open_invoices;

  return (
    <p
      role="status"
      className="mb-4 flex flex-col gap-2 rounded-xl border border-brand/20 bg-brand-soft/50 px-4 py-3 text-sm text-ink sm:flex-row sm:items-center sm:justify-between"
    >
      <span>
        Watching <strong>{data.summary.open_count}</strong> of <strong>{total}</strong> open invoices: your plan
        includes {data.open_invoice_limit}. The ones due last are left out.
      </span>
      <Link to="/billing" className="shrink-0 text-sm font-semibold text-brand-ink underline-offset-2 hover:underline">
        Upgrade to watch all
      </Link>
    </p>
  );
}
