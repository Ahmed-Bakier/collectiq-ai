import { useState } from "react";
import { errorMessage } from "../api/client";
import { useAuditEvents } from "../api/hooks";
import type { AuditEvent } from "../api/types";
import { Card, EmptyState, ErrorState, LoadingState, PageHeader } from "../components/common/ui";
import { formatDateTime } from "../lib/format";

type ActorFilter = "all" | AuditEvent["actor"];

const ACTOR_STYLES: Record<AuditEvent["actor"], string> = {
  user: "bg-brand-soft text-brand-ink ring-brand/20",
  agent: "bg-ai-soft text-ai-ink ring-ai/20",
  system: "bg-neutral-100 text-neutral-600 ring-neutral-200",
};

// Where Owlvoice learned about a payment or cancellation.
const SOURCE_LABELS: Record<string, string> = {
  webhook: "PayPal webhook",
  payment_check: "the payment check",
};

const EVENT_LABELS: Record<string, string> = {
  agent_run_requested: "Request received",
  agent_tool_call: "Tool call",
  action_proposed: "Action proposed",
  action_superseded: "Action superseded",
  action_revised: "Message revised",
  action_expired: "Approval expired",
  agent_run_completed: "Agent run completed",
  action_approved: "Approved",
  action_rejected: "Rejected",
  execution_started: "Execution started",
  execution_blocked: "Execution blocked",
  execution_succeeded: "Executed",
  execution_failed: "Execution failed",
  execution_outcome_unknown: "Outcome unknown",
  verification_completed: "Verified with PayPal",
  autopilot_run_completed: "Autopilot run",
  autopilot_settings_changed: "Autopilot settings changed",
  ai_output_blocked: "AI message blocked",
  payment_received: "Payment received",
  webhook_received: "PayPal event",
  paypal_connected: "PayPal connected",
  paypal_disconnected: "PayPal disconnected",
  payment_notifications_enabled: "Payment notifications on",
  payment_notifications_failed: "Payment notifications failed",
  workspace_settings_changed: "Workspace settings changed",
  invoice_cancelled: "Invoice cancelled",
  payment_check_failed: "Payment check failed",
  subscription_activated: "Subscription active",
  subscription_changed: "Subscription changed",
  subscription_cancelled: "Subscription cancelled",
  subscription_payment_failed: "Subscription payment failed",
  subscription_payment_received: "Subscription payment",
  subscription_ended: "Subscription ended",
};

const EVENT_TONES: Record<string, string> = {
  execution_succeeded: "text-success",
  verification_completed: "text-success",
  execution_failed: "text-danger",
  execution_blocked: "text-danger",
  execution_outcome_unknown: "text-warning",
  payment_notifications_enabled: "text-success",
  payment_notifications_failed: "text-danger",
  payment_check_failed: "text-danger",
  subscription_activated: "text-success",
  subscription_payment_received: "text-success",
  subscription_payment_failed: "text-danger",
  subscription_ended: "text-danger",
  action_approved: "text-brand-ink",
  action_rejected: "text-muted",
};

export function ActivityPage() {
  const audit = useAuditEvents(200);
  const [actor, setActor] = useState<ActorFilter>("all");
  const events = (audit.data?.items ?? []).filter((event) => actor === "all" || event.actor === actor);

  return (
    <div>
      <PageHeader
        title="Activity Log"
        description="Append-only audit trail: what the agent proposed, what you decided and what PayPal confirmed."
        actions={
          <label className="flex items-center gap-2 text-sm text-muted">
            Actor
            <select
              value={actor}
              onChange={(event) => setActor(event.target.value as ActorFilter)}
              className="rounded-lg border border-neutral-200 bg-white px-2 py-1.5 text-sm text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
            >
              <option value="all">All</option>
              <option value="user">User</option>
              <option value="agent">Agent</option>
              <option value="system">System</option>
            </select>
          </label>
        }
      />

      {audit.isPending && <LoadingState label="Loading activity…" />}
      {audit.isError && <ErrorState message={errorMessage(audit.error)} onRetry={() => audit.refetch()} />}
      {audit.data && (
        <Card className="overflow-hidden">
          {events.length === 0 ? (
            <EmptyState title="No activity yet" description="Agent runs, approvals and executions appear here." />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="bg-neutral-50 text-xs uppercase tracking-wide text-muted">
                  <tr>
                    <th scope="col" className="px-4 py-3 font-medium">Time</th>
                    <th scope="col" className="px-4 py-3 font-medium">Actor</th>
                    <th scope="col" className="px-4 py-3 font-medium">Event</th>
                    <th scope="col" className="px-4 py-3 font-medium">Details</th>
                    <th scope="col" className="px-4 py-3 font-medium">Invoice</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-neutral-100">
                  {events.map((event) => (
                    <tr key={event.id} className="align-top">
                      <td className="whitespace-nowrap px-4 py-3 text-xs tabular-nums text-muted">
                        {formatDateTime(event.created_at)}
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium capitalize ring-1 ring-inset ${ACTOR_STYLES[event.actor]}`}
                        >
                          {event.actor}
                        </span>
                      </td>
                      <td className={`whitespace-nowrap px-4 py-3 font-medium ${EVENT_TONES[event.event_type] ?? "text-ink"}`}>
                        {EVENT_LABELS[event.event_type] ?? event.event_type}
                      </td>
                      <td className="px-4 py-3 text-ink">
                        {event.message}
                        {!event.event_type.startsWith("subscription_") && SOURCE_LABELS[String(event.details?.source)] && (
                          <span className="mt-0.5 block text-xs text-muted">
                            Found by {SOURCE_LABELS[String(event.details.source)]}
                          </span>
                        )}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 font-mono text-xs text-muted">
                        {event.invoice_id ?? "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}
    </div>
  );
}
