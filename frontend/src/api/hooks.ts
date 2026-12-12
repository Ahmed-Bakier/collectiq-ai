import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "./client";
import type {
  ActionRecord,
  AgentRunResponse,
  AutopilotRunResponse,
  AutopilotSettings,
  AutopilotSettingsUpdate,
  ApprovalStatus,
  AuditEvent,
  BillingInfo,
  ConnectPayPalRequest,
  InsightsResponse,
  InvoiceAnalysisResponse,
  MessageCheckResult,
  PaymentLinkResponse,
  PayPalConnection,
  PayPalStatus,
  PaymentCheckRun,
  PaymentCheckStatus,
  SafetyReport,
  SubscribeRequest,
  WorkspaceSettings,
} from "./types";

export function useInvoiceAnalysis() {
  return useQuery({
    queryKey: ["invoice-analysis"],
    queryFn: () => apiFetch<InvoiceAnalysisResponse>("/invoices/analysis"),
    staleTime: 30_000,
  });
}

export function usePayPalStatus() {
  return useQuery({
    queryKey: ["paypal-status"],
    queryFn: () => apiFetch<PayPalStatus>("/integrations/paypal/status"),
    refetchInterval: 60_000,
  });
}

export function usePayPalConnection() {
  return useQuery({
    queryKey: ["paypal-connection"],
    queryFn: () => apiFetch<PayPalConnection>("/integrations/paypal/connection"),
  });
}

// Connecting or disconnecting PayPal changes every PayPal-backed view: refresh them all.
export function useConnectPayPal() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (credentials: ConnectPayPalRequest) =>
      apiFetch<PayPalConnection>("/integrations/paypal/connection", {
        method: "PUT",
        body: JSON.stringify(credentials),
      }),
    onSuccess: () => queryClient.invalidateQueries(),
  });
}

export function useDisconnectPayPal() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<void>("/integrations/paypal/connection", { method: "DELETE" }),
    onSuccess: () => queryClient.invalidateQueries(),
  });
}

// Registers the workspace's PayPal webhook again; creates nothing if PayPal already has it.
export function useSetUpPaymentNotifications() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<PayPalConnection>("/integrations/paypal/webhook", { method: "POST" }),
    onSuccess: (connection) => {
      queryClient.setQueryData(["paypal-connection"], connection);
      void queryClient.invalidateQueries({ queryKey: ["audit"] });
    },
  });
}

export function useActions(approvalStatus?: ApprovalStatus) {
  const query = approvalStatus ? `?approval_status=${approvalStatus}` : "";
  return useQuery({
    queryKey: ["actions", approvalStatus ?? "all"],
    queryFn: () => apiFetch<{ items: ActionRecord[] }>(`/actions${query}`),
    refetchInterval: 15_000,
  });
}

export function useAction(actionId: string) {
  return useQuery({
    queryKey: ["action", actionId],
    queryFn: () => apiFetch<ActionRecord>(`/actions/${actionId}`),
  });
}

export function useAuditEvents(limit = 200) {
  return useQuery({
    queryKey: ["audit", limit],
    queryFn: () => apiFetch<{ items: AuditEvent[] }>(`/audit?limit=${limit}`),
    refetchInterval: 10_000,
  });
}

export function useAgentRun() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (message: string) =>
      apiFetch<AgentRunResponse>("/agent/runs", { method: "POST", body: JSON.stringify({ message }) }),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["actions"] });
      void queryClient.invalidateQueries({ queryKey: ["audit"] });
    },
  });
}

// Approve / reject / execute: the backend enforces every rule; the UI only reflects results.
function useActionMutation<TVariables>(request: (variables: TVariables) => Promise<ActionRecord>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: request,
    onSuccess: (action) => {
      queryClient.setQueryData(["action", action.id], action);
    },
    onSettled: () => {
      for (const key of ["action", "actions", "audit", "invoice-analysis"]) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
    },
  });
}

export function useApproveAction() {
  return useActionMutation(({ id, parametersHash }: { id: string; parametersHash: string }) =>
    apiFetch<ActionRecord>(`/actions/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ parameters_hash: parametersHash }),
    }),
  );
}

export function useRejectAction() {
  return useActionMutation(({ id, reason }: { id: string; reason?: string }) =>
    apiFetch<ActionRecord>(`/actions/${id}/reject`, {
      method: "POST",
      body: JSON.stringify({ reason: reason ?? null }),
    }),
  );
}

export function useExecuteAction() {
  return useActionMutation((id: string) => apiFetch<ActionRecord>(`/actions/${id}/execute`, { method: "POST" }));
}

export type MessageTone = "friendly" | "firm" | "final_notice";

// Editing creates a NEW action version on the backend; it needs its own approval.
export function useReviseAction() {
  return useActionMutation(({ id, message }: { id: string; message: string }) =>
    apiFetch<ActionRecord>(`/actions/${id}/revise`, {
      method: "POST",
      body: JSON.stringify({ message_to_client: message }),
    }),
  );
}

export function useRedraftAction() {
  return useActionMutation(({ id, tone, language }: { id: string; tone: MessageTone; language: string }) =>
    apiFetch<ActionRecord>(`/actions/${id}/redraft`, {
      method: "POST",
      body: JSON.stringify({ tone, language }),
    }),
  );
}

// ---------- Collection Autopilot ----------

export function useAutopilotSettings() {
  return useQuery({
    queryKey: ["autopilot-settings"],
    queryFn: () => apiFetch<AutopilotSettings>("/autopilot/settings"),
  });
}

export function useUpdateAutopilotSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (update: AutopilotSettingsUpdate) =>
      apiFetch<AutopilotSettings>("/autopilot/settings", { method: "PUT", body: JSON.stringify(update) }),
    onSuccess: (settings) => {
      queryClient.setQueryData(["autopilot-settings"], settings);
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["audit"] });
    },
  });
}

// Runs the playbook now. Proposals still need approval unless the strict auto-approve policy applies.
export function useRunAutopilot() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<AutopilotRunResponse>("/autopilot/run", { method: "POST" }),
    onSettled: () => {
      for (const key of ["actions", "action", "audit", "invoice-analysis", "autopilot-settings"]) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
    },
  });
}

// ---------- Client payment intelligence (read-only) ----------

export function useInsights() {
  return useQuery({
    queryKey: ["insights"],
    queryFn: () => apiFetch<InsightsResponse>("/insights"),
    staleTime: 60_000,
  });
}

// ---------- Safety ----------

export function useSafetyReport() {
  return useQuery({
    queryKey: ["safety"],
    queryFn: () => apiFetch<SafetyReport>("/safety"),
    refetchInterval: 15_000,
  });
}

export function useCheckMessage() {
  return useMutation({
    mutationFn: (text: string) =>
      apiFetch<MessageCheckResult>("/safety/check-message", { method: "POST", body: JSON.stringify({ text }) }),
  });
}

// ---------- Payment links (read-only) ----------

export function usePaymentLink(invoiceId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["payment-link", invoiceId],
    queryFn: () => apiFetch<PaymentLinkResponse>(`/invoices/${invoiceId}/payment-link`),
    enabled,
    staleTime: 5 * 60_000,
    retry: false,
  });
}

export function useWorkspaceSettings() {
  return useQuery({
    queryKey: ["workspace-settings"],
    queryFn: () => apiFetch<WorkspaceSettings>("/workspace/settings"),
  });
}

// A new timezone changes "today" everywhere: refresh every view.
export function useUpdateWorkspaceSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (update: { timezone: string }) =>
      apiFetch<WorkspaceSettings>("/workspace/settings", { method: "PUT", body: JSON.stringify(update) }),
    onSuccess: (settings) => {
      queryClient.setQueryData(["workspace-settings"], settings);
      void queryClient.invalidateQueries();
    },
  });
}

export function usePaymentCheck() {
  return useQuery({
    queryKey: ["payment-check"],
    queryFn: () => apiFetch<PaymentCheckStatus>("/payments/check"),
  });
}

// Compares the invoices with PayPal now; payments it finds change every view.
export function useRunPaymentCheck() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<PaymentCheckRun>("/payments/check", { method: "POST" }),
    onSuccess: (run) => {
      queryClient.setQueryData(["payment-check"], run);
      void queryClient.invalidateQueries({ predicate: (query) => query.queryKey[0] !== "payment-check" });
    },
  });
}

// ---------- Billing ----------

export function useBilling() {
  return useQuery({
    queryKey: ["billing"],
    queryFn: () => apiFetch<BillingInfo>("/billing"),
    staleTime: 60_000,
    refetchInterval: 5 * 60_000,
  });
}

// Returns PayPal's approval link; the page then sends the admin to PayPal.
export function useSubscribe() {
  return useMutation({
    mutationFn: (request: SubscribeRequest) =>
      apiFetch<{ approval_url: string }>("/billing/subscribe", { method: "POST", body: JSON.stringify(request) }),
  });
}

// A new plan or status changes what every view may do: refresh them all.
export function useSyncBilling() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (subscriptionId?: string) =>
      apiFetch<BillingInfo>("/billing/sync", {
        method: "POST",
        body: JSON.stringify({ subscription_id: subscriptionId ?? null }),
      }),
    onSuccess: (billing) => {
      queryClient.setQueryData(["billing"], billing);
      void queryClient.invalidateQueries({ predicate: (query) => query.queryKey[0] !== "billing" });
    },
  });
}

export function useCancelSubscription() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<BillingInfo>("/billing/cancel", { method: "POST" }),
    onSuccess: (billing) => {
      queryClient.setQueryData(["billing"], billing);
      void queryClient.invalidateQueries({ queryKey: ["audit"] });
    },
  });
}
