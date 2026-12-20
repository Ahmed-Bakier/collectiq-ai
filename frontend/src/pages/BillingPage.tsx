import { useEffect, useRef, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router";
import { useOrganization } from "@clerk/react";
import { Check, CreditCard, RefreshCw } from "lucide-react";
import { errorMessage } from "../api/client";
import {
  useBilling,
  useCancelSubscription,
  useInvoiceAnalysis,
  useSubscribe,
  useSyncBilling,
  useWorkspaceSettings,
} from "../api/hooks";
import type { BillingInfo, BillingInterval, BillingStatus, PlanOffer } from "../api/types";
import { clerkActive } from "../auth/clerk";
import { LANDING_URL, demoMode } from "../auth/demo";
import { Card, CardTitle, ErrorState, LoadingState, PageHeader } from "../components/common/ui";
import { formatDate } from "../lib/format";

const STATUS_STYLES: Record<BillingStatus, { label: string; className: string }> = {
  internal: { label: "Internal", className: "bg-neutral-100 text-neutral-600 ring-neutral-200" },
  trialing: { label: "Free trial", className: "bg-brand-soft text-brand-ink ring-brand/20" },
  active: { label: "Active", className: "bg-success-soft text-success-ink ring-success/20" },
  past_due: { label: "Payment failed", className: "bg-warning-soft text-warning-ink ring-warning/20" },
  cancelling: { label: "Cancelled", className: "bg-warning-soft text-warning-ink ring-warning/20" },
  read_only: { label: "Paused", className: "bg-danger-soft text-danger-ink ring-danger/20" },
};

const PAYING: BillingStatus[] = ["active", "past_due"];

export function BillingPage() {
  const billing = useBilling();
  const settings = useWorkspaceSettings();
  const isAdmin = settings.data?.can_manage ?? false;

  return (
    <div>
      <PageHeader
        title="Billing"
        description="Your plan, what you used this month, and your subscription. Payments are handled by PayPal."
      />
      <ReturnFromPayPal />
      {billing.isPending && <LoadingState label="Loading billing…" />}
      {billing.isError && <ErrorState message={errorMessage(billing.error)} onRetry={() => billing.refetch()} />}
      {billing.data && (
        <div className="space-y-6">
          <div className="grid gap-6 lg:grid-cols-2">
            <CurrentPlan billing={billing.data} isAdmin={isAdmin} />
            <Usage billing={billing.data} />
          </div>
          {billing.data.status === "internal" ? (
            <InternalNote />
          ) : (
            <Plans billing={billing.data} isAdmin={isAdmin} />
          )}
        </div>
      )}
    </div>
  );
}

// PayPal may need a few seconds to activate a subscription after approval: ask again a few times.
const CONFIRM_RETRIES = 4;
const CONFIRM_DELAY_MS = 4000;

/** After PayPal sends the admin back: apply the subscription, then clean the URL. */
function ReturnFromPayPal() {
  const [params, setParams] = useSearchParams();
  // Read once on arrival: the URL is cleaned right after.
  const [arrival] = useState(() => ({
    status: params.get("status"),
    subscriptionId: params.get("subscription_id") ?? undefined,
  }));
  const outcome = arrival.status === "returned" || arrival.status === "cancelled" ? arrival.status : null;
  const sync = useSyncBilling();
  const { mutate } = sync;
  const [attempts, setAttempts] = useState(0);
  const handled = useRef(false);

  useEffect(() => {
    if (handled.current || outcome === null) return;
    handled.current = true;
    if (outcome === "returned") {
      mutate(arrival.subscriptionId, { onSettled: () => setAttempts((count) => count + 1) });
    }
    setParams({}, { replace: true });
  }, [outcome, arrival, mutate, setParams]);

  const stillConfirming = outcome === "returned" && sync.data !== undefined && !PAYING.includes(sync.data.status);
  useEffect(() => {
    if (!stillConfirming || attempts >= CONFIRM_RETRIES) return;
    const timer = window.setTimeout(
      () => mutate(arrival.subscriptionId, { onSettled: () => setAttempts((count) => count + 1) }),
      CONFIRM_DELAY_MS,
    );
    return () => window.clearTimeout(timer);
  }, [stillConfirming, attempts, arrival, mutate]);

  if (outcome === "cancelled") {
    return <Notice tone="neutral">You left PayPal before subscribing. Nothing was charged.</Notice>;
  }
  if (outcome !== "returned") return null;
  if (sync.isPending && attempts === 0) return <LoadingState label="Confirming your subscription with PayPal…" />;
  if (sync.isError) return <ErrorState message={errorMessage(sync.error)} />;
  if (sync.data && PAYING.includes(sync.data.status)) {
    return <Notice tone="success">Thank you! {sync.data.plan_name} is active.</Notice>;
  }
  if (sync.isPending || attempts < CONFIRM_RETRIES) {
    return <Notice tone="neutral">PayPal is still confirming your subscription…</Notice>;
  }
  return (
    <Notice tone="neutral">
      PayPal has not confirmed the subscription yet. It usually takes under a minute: reload this page shortly.
    </Notice>
  );
}

function Notice({ tone, children }: { tone: "success" | "neutral"; children: ReactNode }) {
  const style = tone === "success" ? "border-success/30 bg-success-soft text-success-ink" : "border-line bg-card text-ink";
  return (
    <p role="status" className={`mb-6 rounded-xl border px-4 py-3 text-sm font-medium ${style}`}>
      {children}
    </p>
  );
}

function CurrentPlan({ billing, isAdmin }: { billing: BillingInfo; isAdmin: boolean }) {
  const status = STATUS_STYLES[billing.status];
  const sync = useSyncBilling();
  const cancel = useCancelSubscription();
  const [confirming, setConfirming] = useState(false);
  const paying = PAYING.includes(billing.status);

  return (
    <Card>
      <CardTitle title="Current plan" />
      <div className="space-y-4 px-5 py-4">
        <div className="flex items-center gap-3">
          <span aria-hidden className="grid size-10 place-items-center rounded-lg bg-brand-soft text-brand-ink">
            <CreditCard className="size-5" />
          </span>
          <div>
            <p className="text-lg font-semibold text-ink">
              {billing.plan_name}
              {billing.billing_interval && (
                <span className="ml-1.5 text-sm font-normal text-muted">({billing.billing_interval})</span>
              )}
            </p>
            <span
              className={`mt-0.5 inline-flex rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${status.className}`}
            >
              {status.label}
            </span>
          </div>
        </div>
        <p className="text-sm text-muted">{planSummary(billing)}</p>

        {isAdmin && billing.subscription_status && (
          <div className="flex flex-wrap items-center gap-2 border-t border-line pt-4">
            <button
              type="button"
              onClick={() => sync.mutate(undefined)}
              disabled={sync.isPending}
              className="inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-1.5 text-sm font-medium text-ink hover:bg-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus disabled:opacity-50"
            >
              <RefreshCw className={`size-4 ${sync.isPending ? "animate-spin" : ""}`} aria-hidden />
              Refresh from PayPal
            </button>
            {paying && !confirming && (
              <button
                type="button"
                onClick={() => setConfirming(true)}
                className="rounded-lg px-3 py-1.5 text-sm font-medium text-danger-ink hover:bg-danger-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-danger/40"
              >
                Cancel subscription
              </button>
            )}
          </div>
        )}
        {isAdmin && paying && confirming && (
          <div role="group" aria-label="Confirm cancellation" className="rounded-lg border border-danger/20 bg-danger-soft/40 p-3 text-sm">
            <p className="text-ink">
              Stop renewing? {billing.plan_name} keeps working until {formatDate(billing.current_period_end)}, then the
              workspace is paused.
            </p>
            <div className="mt-3 flex gap-2">
              <button
                type="button"
                onClick={() => cancel.mutate(undefined, { onSettled: () => setConfirming(false) })}
                disabled={cancel.isPending}
                className="rounded-lg bg-danger px-3 py-1.5 font-semibold text-white hover:bg-danger/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-danger/40 disabled:opacity-50"
              >
                {cancel.isPending ? "Cancelling…" : "Yes, cancel"}
              </button>
              <button
                type="button"
                onClick={() => setConfirming(false)}
                className="rounded-lg px-3 py-1.5 font-medium text-ink hover:bg-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
              >
                Keep it
              </button>
            </div>
          </div>
        )}
        {(sync.isError || cancel.isError) && (
          <p role="alert" className="text-sm text-danger-ink">
            {errorMessage(sync.error ?? cancel.error)}
          </p>
        )}
      </div>
    </Card>
  );
}

function planSummary(billing: BillingInfo): string {
  switch (billing.status) {
    case "trialing": {
      const days = billing.trial_days_left ?? 0;
      return `Free trial: ${days} ${days === 1 ? "day" : "days"} left (ends ${formatDate(billing.trial_ends_at)}). No card needed during the trial.`;
    }
    case "active":
      return `Renews on ${formatDate(billing.current_period_end)}. Billed by PayPal.`;
    case "past_due":
      return "Your last payment failed. PayPal will retry it; Owlvoice keeps working for a few days meanwhile.";
    case "cancelling":
      return `Cancelled. Owlvoice keeps working until ${formatDate(billing.current_period_end)}, then the workspace is paused.`;
    case "read_only":
      return "Paused: your data is safe and visible, but AI, Autopilot and actions are off until you choose a plan.";
    default:
      return "No limits, no billing.";
  }
}

function InternalNote() {
  if (!demoMode) {
    return <p className="text-sm text-muted">This is Owlvoice's own workspace: it has no limits and is never billed.</p>;
  }
  return (
    <p className="text-sm text-muted">
      The demo workspace has no limits and is never billed.
      {LANDING_URL && (
        <>
          {" "}
          <a
            href={`${LANDING_URL}/#pricing`}
            className="font-medium text-brand-ink underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
          >
            See plans for your own workspace
          </a>
          .
        </>
      )}
    </p>
  );
}

function Usage({ billing }: { billing: BillingInfo }) {
  const analysis = useInvoiceAnalysis();
  const watched = analysis.data ? analysis.data.summary.open_count + analysis.data.unwatched_open_invoices : null;

  return (
    <Card>
      <CardTitle title="This month" subtitle={`AI actions reset on ${formatDate(billing.usage.ai_actions_reset_on)}.`} />
      <div className="space-y-5 px-5 py-4">
        <Meter label="AI actions" used={billing.usage.ai_actions_used} limit={billing.usage.ai_actions_limit} />
        <Meter label="Open invoices" used={watched} limit={billing.limits.max_open_invoices} />
        {clerkActive ? (
          <MembersMeter limit={billing.limits.max_members} />
        ) : (
          <Meter label="Team members" used={null} limit={billing.limits.max_members} />
        )}
      </div>
    </Card>
  );
}

function MembersMeter({ limit }: { limit: number | null }) {
  const { organization } = useOrganization();
  return <Meter label="Team members" used={organization?.membersCount ?? null} limit={limit} />;
}

function Meter({ label, used, limit }: { label: string; used: number | null; limit: number | null }) {
  const over = used !== null && limit !== null && used > limit;
  const percent = used !== null && limit ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  const value = used === null ? "—" : limit === null ? `${used} · unlimited` : `${used} of ${limit.toLocaleString("en-US")}`;

  return (
    <div>
      <div className="flex items-baseline justify-between text-sm">
        <span className="font-medium text-ink">{label}</span>
        <span className={over ? "font-semibold text-danger-ink" : "text-muted"}>{value}</span>
      </div>
      {limit !== null && (
        <div
          role="progressbar"
          aria-label={label}
          aria-valuemin={0}
          aria-valuemax={limit}
          aria-valuenow={used ?? 0}
          className="mt-2 h-2 overflow-hidden rounded-full bg-subtle"
        >
          <div
            className={`h-full rounded-full ${percent >= 100 ? "bg-danger" : percent >= 80 ? "bg-warning" : "bg-brand"}`}
            style={{ width: `${percent}%` }}
          />
        </div>
      )}
      {over && <p className="mt-1 text-xs text-danger-ink">Over your plan's limit.</p>}
    </div>
  );
}

function Plans({ billing, isAdmin }: { billing: BillingInfo; isAdmin: boolean }) {
  const [interval, setBillingInterval] = useState<BillingInterval>(billing.billing_interval ?? "monthly");
  const subscribe = useSubscribe();

  return (
    <section aria-labelledby="plans-heading">
      <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <h2 id="plans-heading" className="text-lg font-semibold text-ink">
          Plans
        </h2>
        <div role="group" aria-label="Billing interval" className="inline-flex rounded-lg border border-line bg-card p-1">
          {(["monthly", "yearly"] as const).map((option) => (
            <button
              key={option}
              type="button"
              aria-pressed={interval === option}
              onClick={() => setBillingInterval(option)}
              className={`rounded-md px-3 py-1.5 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus ${
                interval === option ? "bg-inverse text-white" : "text-ink hover:bg-subtle"
              }`}
            >
              {option === "monthly" ? "Monthly" : "Yearly"}
              {option === "yearly" && (
                <span className={`ml-1.5 text-xs ${interval === option ? "text-white/80" : "text-success"}`}>
                  save 20%
                </span>
              )}
            </button>
          ))}
        </div>
      </div>

      <div className="grid gap-6 md:grid-cols-2">
        {billing.plans.map((offer) => (
          <PlanCard
            key={offer.id}
            offer={offer}
            interval={interval}
            billing={billing}
            disabled={!isAdmin || !billing.can_subscribe || subscribe.isPending}
            pending={subscribe.isPending && subscribe.variables?.plan === offer.id}
            onChoose={() =>
              subscribe.mutate(
                { plan: offer.id, interval },
                { onSuccess: ({ approval_url }) => window.location.assign(approval_url) },
              )
            }
          />
        ))}
      </div>

      {subscribe.isError && (
        <p role="alert" className="mt-4 text-sm text-danger-ink">
          {errorMessage(subscribe.error)}
        </p>
      )}
      <p className="mt-4 text-xs text-muted">
        Prices in USD. You approve the subscription on PayPal and can cancel anytime; your plan keeps working until the
        end of the paid period.
        {!billing.can_subscribe && " Subscriptions are not open yet."}
        {billing.can_subscribe && !isAdmin && " Only workspace admins can change the plan."}
      </p>
    </section>
  );
}

function PlanCard({
  offer,
  interval,
  billing,
  disabled,
  pending,
  onChoose,
}: {
  offer: PlanOffer;
  interval: BillingInterval;
  billing: BillingInfo;
  disabled: boolean;
  pending: boolean;
  onChoose: () => void;
}) {
  const paying = PAYING.includes(billing.status);
  const current = paying && billing.plan === offer.id && billing.billing_interval === interval;
  const price = interval === "monthly" ? offer.price_monthly_usd : offer.price_yearly_usd;
  const label = current ? "Current plan" : paying ? `Switch to ${offer.name}` : `Choose ${offer.name}`;
  const features = [
    `Up to ${offer.limits.max_members} team members`,
    `${offer.limits.max_open_invoices?.toLocaleString("en-US")} open invoices watched`,
    `${offer.limits.ai_actions_per_month?.toLocaleString("en-US")} AI actions a month`,
    "Autopilot, AI Assistant and payment checks",
    ...(offer.limits.activity_export ? ["Activity Log export"] : []),
  ];

  return (
    <Card className={current ? "ring-2 ring-brand" : ""}>
      <div className="space-y-4 p-5">
        <div className="flex items-start justify-between gap-3">
          <h3 className="text-base font-semibold text-ink">{offer.name}</h3>
          {current && (
            <span className="rounded-full bg-brand px-2 py-0.5 text-xs font-semibold text-on-brand">Your plan</span>
          )}
        </div>
        <p>
          <span className="text-3xl font-semibold tracking-tight text-ink">${price}</span>
          <span className="ml-1 text-sm text-muted">/{interval === "monthly" ? "month" : "year"}</span>
          {interval === "yearly" && (
            <span className="ml-2 text-xs text-muted">(${(price / 12).toFixed(2)}/month)</span>
          )}
        </p>
        <ul className="space-y-2 text-sm text-ink">
          {features.map((feature) => (
            <li key={feature} className="flex items-start gap-2">
              <Check className="mt-0.5 size-4 shrink-0 text-success" aria-hidden />
              {feature}
            </li>
          ))}
        </ul>
        <button
          type="button"
          onClick={onChoose}
          disabled={disabled || current}
          className="w-full rounded-lg bg-brand px-4 py-2 text-sm font-semibold text-on-brand shadow-sm transition-colors hover:bg-brand-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {pending ? "Opening PayPal…" : label}
        </button>
        {!paying && billing.new_subscription_starts_at && (
          <p className="text-center text-xs text-muted">
            No charge until {formatDate(billing.new_subscription_starts_at)}
            {billing.status === "trialing" ? ", when your trial ends." : ", when your paid period ends."}
          </p>
        )}
      </div>
    </Card>
  );
}
