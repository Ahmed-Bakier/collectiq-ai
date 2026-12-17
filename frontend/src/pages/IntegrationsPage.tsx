import { useState, type FormEvent, type ReactNode } from "react";
import { BellRing, ExternalLink, KeyRound, Plug, RefreshCw } from "lucide-react";
import { errorMessage, needsUpgrade } from "../api/client";
import { UpgradePrompt } from "../components/billing/UpgradePrompt";
import {
  useConnectPayPal,
  useDisconnectPayPal,
  usePayPalConnection,
  usePayPalStatus,
  usePaymentCheck,
  useRunPaymentCheck,
  useSetUpPaymentNotifications,
} from "../api/hooks";
import type { PaymentCheckRun, PaymentNotificationStatus, PayPalConnection, PayPalStatus } from "../api/types";
import { Card, ConnectionBadge, ErrorState, LoadingState, PageHeader } from "../components/common/ui";
import { WorkspaceSettingsCard } from "../components/settings/WorkspaceSettingsCard";
import { demoMode } from "../auth/demo";
import { formatDateTime } from "../lib/format";

const PRIMARY_BUTTON =
  "inline-flex items-center gap-1.5 rounded-lg bg-brand px-3.5 py-2 text-sm font-semibold text-on-brand hover:bg-brand-hover disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus";
const SECONDARY_BUTTON =
  "inline-flex items-center gap-2 rounded-lg border border-neutral-200 px-3 py-1.5 text-sm font-medium text-ink hover:bg-neutral-50 disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus";
const DANGER_BUTTON =
  "inline-flex items-center gap-2 rounded-lg border border-danger/30 px-3 py-1.5 text-sm font-medium text-danger hover:bg-danger/5 disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-danger/40";

export function IntegrationsPage() {
  return (
    <div>
      <PageHeader
        title="Integrations"
        description="PayPal connection and workspace settings. Credentials stay on the server and are never sent to the browser."
      />
      <div className="max-w-2xl space-y-6">
        <PayPalStatusCard />
        <PayPalConnectionCard />
        <WorkspaceSettingsCard />
      </div>
    </div>
  );
}

// ---------- Live status ----------

function PayPalStatusCard() {
  const paypal = usePayPalStatus();

  return (
    <Card className="p-5">
      <div className="flex items-start justify-between gap-4">
        <div className="flex items-center gap-3">
          <div aria-hidden className="grid size-10 place-items-center rounded-lg bg-brand-soft text-brand-ink">
            <Plug className="size-5" />
          </div>
          <div>
            <h2 className="font-semibold text-ink">PayPal Invoicing API</h2>
            <p className="text-sm text-muted">Source of truth for invoice data and status</p>
          </div>
        </div>
        {paypal.data && <ConnectionBadge connected={paypal.data.connected} />}
      </div>

      {paypal.isPending && <LoadingState label="Checking PayPal connection…" />}
      {paypal.isError && <div className="mt-4"><ErrorState message={errorMessage(paypal.error)} /></div>}

      {paypal.data && (
        <dl className="mt-5 grid grid-cols-1 gap-4 text-sm sm:grid-cols-2">
          <Field label="Environment" value={<span className="uppercase">{paypal.data.environment}</span>} />
          <Field label="PayPal app" value={sourceLabel(paypal.data)} />
          <Field label="PayPal app ID" value={paypal.data.app_id ?? "—"} />
          <Field label="Last checked" value={formatDateTime(paypal.data.checked_at)} />
        </dl>
      )}

      {paypal.data?.error && (
        <div role="alert" className="mt-4 rounded-lg border border-danger/20 bg-danger/5 p-3 text-sm text-danger">
          <p className="font-medium">{paypal.data.error}</p>
          <p className="mt-1 text-danger/80">{statusHint(paypal.data)}</p>
        </div>
      )}

      <button
        type="button"
        onClick={() => paypal.refetch()}
        disabled={paypal.isFetching}
        className={`mt-5 ${SECONDARY_BUTTON}`}
      >
        <RefreshCw className={`size-4 ${paypal.isFetching ? "animate-spin" : ""}`} aria-hidden />
        Check again
      </button>
    </Card>
  );
}

function sourceLabel(status: PayPalStatus): string {
  if (status.source === "workspace") return "Your PayPal app";
  if (status.source === "platform") return "Owlvoice demo app";
  return "Not connected";
}

function statusHint(status: PayPalStatus): string {
  if (status.source === "platform") {
    return "Check PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET in backend/.env, then restart the backend.";
  }
  return "Connect your PayPal app below.";
}

// ---------- The workspace's own PayPal app ----------

function PayPalConnectionCard() {
  const connection = usePayPalConnection();

  return (
    <Card className="p-5">
      <div className="flex items-center gap-3">
        <div aria-hidden className="grid size-10 place-items-center rounded-lg bg-brand-soft text-brand-ink">
          <KeyRound className="size-5" />
        </div>
        <div>
          <h2 className="font-semibold text-ink">Your PayPal account</h2>
          <p className="text-sm text-muted">Connect the PayPal app Owlvoice uses for this workspace</p>
        </div>
      </div>

      {connection.isPending && <LoadingState label="Loading PayPal connection…" />}
      {connection.isError && (
        <div className="mt-4">
          <ErrorState message={errorMessage(connection.error)} onRetry={() => connection.refetch()} />
        </div>
      )}
      {connection.data && <ConnectionBody connection={connection.data} />}
    </Card>
  );
}

function ConnectionBody({ connection }: { connection: PayPalConnection }) {
  const [replacing, setReplacing] = useState(false);

  if (connection.connected) {
    return (
      <div className="mt-5">
        <dl className="grid grid-cols-1 gap-4 text-sm sm:grid-cols-2">
          <Field label="Client ID" value={<span className="font-mono">{connection.client_id_hint}</span>} />
          <Field label="PayPal app ID" value={connection.app_id ?? "—"} />
          <Field label="Environment" value={<span className="uppercase">{connection.environment}</span>} />
          <Field label="Connected" value={connection.updated_at ? formatDateTime(connection.updated_at) : "—"} />
        </dl>
        <PaymentNotifications connection={connection} />
        {connection.can_manage ? (
          replacing ? (
            <ConnectForm onDone={() => setReplacing(false)} onCancel={() => setReplacing(false)} />
          ) : (
            <div className="mt-5 flex flex-wrap gap-2">
              <button type="button" onClick={() => setReplacing(true)} className={SECONDARY_BUTTON}>
                Replace credentials
              </button>
              <DisconnectButton />
            </div>
          )
        ) : (
          <AdminOnlyNote />
        )}
      </div>
    );
  }

  return (
    <div className="mt-5">
      <p className="text-sm text-muted">
        {connection.platform_available
          ? "This workspace uses the Owlvoice demo PayPal Sandbox app. Connect your own Sandbox app to work with your PayPal account."
          : "Connect a PayPal Sandbox app so Owlvoice can read your invoices and send reminders."}
      </p>
      <PaymentNotifications connection={connection} />
      {connection.can_manage ? <ConnectForm /> : <AdminOnlyNote />}
    </div>
  );
}

// ---------- Payment notifications (PayPal webhook) ----------

const NOTIFICATION_BADGES: Record<PaymentNotificationStatus, { label: string; className: string }> = {
  active: { label: "On", className: "bg-success-soft text-success-ink ring-success/20" },
  failed: { label: "Setup failed", className: "bg-danger-soft text-danger-ink ring-danger/20" },
  not_set_up: { label: "Not set up", className: "bg-warning-soft text-warning-ink ring-warning/20" },
  unavailable: { label: "Not available here", className: "bg-neutral-100 text-neutral-600 ring-neutral-200" },
};

function PaymentNotifications({ connection }: { connection: PayPalConnection }) {
  const setUp = useSetUpPaymentNotifications();
  const status = connection.payment_notifications;
  if (status === null) return null;

  const badge = NOTIFICATION_BADGES[status];
  // Only a workspace's own PayPal app can be set up from here; the demo app is set up on the server.
  const canRetry = connection.connected && connection.can_manage && (status === "failed" || status === "not_set_up");

  return (
    <section aria-labelledby="payment-notifications" className="mt-5 rounded-xl border border-line bg-subtle p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="payment-notifications" className="flex items-center gap-2 text-sm font-semibold text-ink">
          <BellRing className="size-4 text-brand-ink" aria-hidden />
          Payment notifications
        </h3>
        <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${badge.className}`}>
          {badge.label}
        </span>
      </div>
      <p className="mt-2 text-sm text-muted">
        Owlvoice learns about payments instantly and withdraws reminders that are no longer needed.
      </p>
      <p className="mt-2 text-sm text-ink">{notificationHint(connection, status)}</p>

      {status === "failed" && connection.payment_notifications_error && (
        <p role="alert" className="mt-2 text-sm text-danger-ink">
          {connection.payment_notifications_error}
        </p>
      )}

      {canRetry && (
        <button
          type="button"
          onClick={() => setUp.mutate()}
          disabled={setUp.isPending}
          className={`mt-3 ${SECONDARY_BUTTON}`}
        >
          <RefreshCw className={`size-4 ${setUp.isPending ? "animate-spin" : ""}`} aria-hidden />
          {setUp.isPending ? "Setting up…" : status === "failed" ? "Set up again" : "Set up"}
        </button>
      )}
      {setUp.isError && <p className="mt-2 text-sm text-danger-ink">{errorMessage(setUp.error)}</p>}
      <PaymentCheck />
    </section>
  );
}

// ---------- Payment check (covers invoices that send no webhook) ----------

function PaymentCheck() {
  const status = usePaymentCheck();
  const run = useRunPaymentCheck();
  const data = run.data ?? status.data;

  return (
    <div className="mt-4 border-t border-line pt-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-sm">
          <p className="font-medium text-ink">Payment check</p>
          <p className="mt-1 text-muted">
            {data && data.interval_minutes > 0
              ? `Owlvoice also checks PayPal every ${data.interval_minutes} minutes, so invoices created on PayPal.com are covered.`
              : "Owlvoice checks PayPal when you click Check now, so invoices created on PayPal.com are covered."}
          </p>
          <p className="mt-1 text-xs text-muted">
            {data?.checked_at ? `Last check: ${formatDateTime(data.checked_at)}` : "Not checked yet"}
          </p>
        </div>
        <button
          type="button"
          onClick={() => run.mutate()}
          disabled={run.isPending}
          className={SECONDARY_BUTTON}
        >
          <RefreshCw className={`size-4 ${run.isPending ? "animate-spin" : ""}`} aria-hidden />
          {run.isPending ? "Checking…" : "Check now"}
        </button>
      </div>

      {data?.error && (
        <p role="alert" className="mt-2 text-sm text-danger-ink">
          {data.error}
        </p>
      )}
      {run.isSuccess && run.data.checked !== null && (
        <p role="status" className="mt-2 text-sm text-success">
          {checkSummary(run.data)}
        </p>
      )}
      {run.isError &&
        (needsUpgrade(run.error) ? (
          <div className="mt-2">
            <UpgradePrompt error={run.error} compact />
          </div>
        ) : (
          <p className="mt-2 text-sm text-danger-ink">{errorMessage(run.error)}</p>
        ))}
    </div>
  );
}

function checkSummary(run: PaymentCheckRun): string {
  const found: string[] = [];
  if (run.payments) found.push(`${run.payments} new ${run.payments === 1 ? "payment" : "payments"}`);
  if (run.cancellations) found.push(`${run.cancellations} cancelled`);
  if (run.withdrawn) found.push(`${run.withdrawn} reminder${run.withdrawn === 1 ? "" : "s"} withdrawn`);
  const invoices = `${run.checked} invoice${run.checked === 1 ? "" : "s"}`;
  return found.length > 0 ? `Checked ${invoices}: ${found.join(", ")}.` : `Checked ${invoices}: nothing new.`;
}

function notificationHint(connection: PayPalConnection, status: PaymentNotificationStatus): string {
  switch (status) {
    case "active":
      return "PayPal tells Owlvoice when an invoice is paid or cancelled.";
    case "failed":
      return "PayPal did not accept the setup. Your PayPal connection still works.";
    case "unavailable":
      return "This server has no public https address (PUBLIC_BASE_URL), so PayPal cannot reach it. Paid invoices still show as paid, because Owlvoice reads invoices live from PayPal.";
    case "not_set_up":
      return connection.connected
        ? "PayPal does not report payments to Owlvoice yet."
        : "The demo PayPal app has no webhook yet. Set PAYPAL_WEBHOOK_ID on the server.";
  }
}

function ConnectForm({ onDone, onCancel }: { onDone?: () => void; onCancel?: () => void }) {
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const connect = useConnectPayPal();

  function submit(event: FormEvent) {
    event.preventDefault();
    connect.mutate(
      { client_id: clientId.trim(), client_secret: secret.trim() },
      {
        onSuccess: () => {
          // Forget the secret as soon as the server has it.
          setSecret("");
          setClientId("");
          onDone?.();
        },
      },
    );
  }

  return (
    <form onSubmit={submit} className="mt-4 space-y-4">
      <ol className="list-decimal space-y-1 pl-5 text-sm text-muted">
        <li>
          Open{" "}
          <a
            href="https://developer.paypal.com/dashboard/applications/sandbox"
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 font-medium text-brand-ink hover:underline"
          >
            PayPal Developer → Apps &amp; Credentials → Sandbox
            <ExternalLink className="size-3.5" aria-hidden />
          </a>
        </li>
        <li>Create an app (or open yours) and make sure Invoicing is turned on in its features.</li>
        <li>Copy its Client ID and Secret here. Owlvoice checks them with PayPal before saving.</li>
      </ol>

      <label className="block text-sm">
        <span className="font-medium text-ink">Client ID</span>
        <input
          value={clientId}
          onChange={(event) => setClientId(event.target.value)}
          required
          autoComplete="off"
          spellCheck={false}
          className="mt-1 w-full rounded-lg border border-neutral-200 px-3 py-2 font-mono text-sm focus:border-focus focus:outline-none focus:ring-2 focus:ring-focus/30"
        />
      </label>
      <label className="block text-sm">
        <span className="font-medium text-ink">Secret</span>
        <input
          type="password"
          value={secret}
          onChange={(event) => setSecret(event.target.value)}
          required
          autoComplete="new-password"
          spellCheck={false}
          className="mt-1 w-full rounded-lg border border-neutral-200 px-3 py-2 font-mono text-sm focus:border-focus focus:outline-none focus:ring-2 focus:ring-focus/30"
        />
        <span className="mt-1 block text-xs text-muted">Stored encrypted on the server. It is never shown again.</span>
      </label>

      {connect.isError && <ErrorState message={errorMessage(connect.error)} />}

      <div className="flex flex-wrap gap-2">
        <button type="submit" disabled={connect.isPending || !clientId || !secret} className={PRIMARY_BUTTON}>
          {connect.isPending ? "Checking with PayPal…" : "Check and connect"}
        </button>
        {onCancel && (
          <button type="button" onClick={onCancel} className={SECONDARY_BUTTON}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}

function DisconnectButton() {
  const [confirming, setConfirming] = useState(false);
  const disconnect = useDisconnectPayPal();

  if (!confirming) {
    return (
      <button type="button" onClick={() => setConfirming(true)} className={DANGER_BUTTON}>
        Disconnect
      </button>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <span className="text-danger">Owlvoice will stop working with this PayPal app.</span>
      <button
        type="button"
        onClick={() => disconnect.mutate(undefined, { onSettled: () => setConfirming(false) })}
        disabled={disconnect.isPending}
        className={DANGER_BUTTON}
      >
        {disconnect.isPending ? "Disconnecting…" : "Confirm disconnect"}
      </button>
      <button type="button" onClick={() => setConfirming(false)} className={SECONDARY_BUTTON}>
        Cancel
      </button>
      {disconnect.isError && <p className="w-full text-danger">{errorMessage(disconnect.error)}</p>}
    </div>
  );
}

function AdminOnlyNote() {
  return (
    <p className="mt-4 text-sm text-muted">
      {demoMode
        ? "The demo uses a shared PayPal Sandbox account. In your own workspace, you connect your PayPal account here."
        : "Only workspace admins can change the PayPal connection."}
    </p>
  );
}

function Field({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div>
      <dt className="text-xs font-medium uppercase tracking-wide text-muted">{label}</dt>
      <dd className="mt-1 font-medium text-ink">{value}</dd>
    </div>
  );
}
