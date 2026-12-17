// Minimal typed API client. All requests go to the Owlvoice backend (/api),
// never directly to PayPal or the AI provider.

import { getToken } from "@clerk/react";
import { clerkActive } from "../auth/clerk";
import { demoMode, demoToken, endDemo } from "../auth/demo";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly paypalDebugId: string | null;
  // Optional, safe-to-display data, e.g. a plan limit and its reset date.
  readonly details: Record<string, unknown> | null;

  constructor(
    status: number,
    code: string,
    message: string,
    paypalDebugId: string | null = null,
    details: Record<string, unknown> | null = null,
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.paypalDebugId = paypalDebugId;
    this.details = details;
  }
}

interface ErrorBody {
  error?: { code?: string; message?: string; paypal_debug_id?: string | null; details?: Record<string, unknown> };
}

/** The demo token, or the signed-in user's session token for the active workspace (null when sign-in is off). */
async function sessionToken(): Promise<string | null> {
  if (demoToken) {
    return demoToken;
  }
  if (!clerkActive) {
    return null;
  }
  try {
    return await getToken();
  } catch {
    throw new ApiError(0, "auth_unavailable", "Cannot reach the sign-in service. Check your connection and try again.");
  }
}

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (!headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const token = await sessionToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  let response: Response;
  try {
    response = await fetch(`/api${path}`, { ...init, headers });
  } catch {
    throw new ApiError(0, "network_error", "Cannot reach the Owlvoice server. Is the backend running?");
  }

  if (!response.ok) {
    let body: ErrorBody = {};
    try {
      body = (await response.json()) as ErrorBody;
    } catch {
      // Non-JSON error body: fall back to a generic message.
    }
    if (demoMode && response.status === 401 && body.error?.code === "demo_expired") {
      endDemo("expired"); // The link ran out: show the "expired" screen instead of failing page by page.
    }
    throw new ApiError(
      response.status,
      body.error?.code ?? "http_error",
      body.error?.message ?? `Request failed (HTTP ${response.status}).`,
      body.error?.paypal_debug_id ?? null,
      body.error?.details ?? null,
    );
  }

  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Unexpected error.";
}

/** True when the request failed because this workspace must (re)connect its PayPal account. */
export function needsPayPalConnection(error: unknown): boolean {
  return (
    error instanceof ApiError && (error.code === "paypal_not_connected" || error.code === "paypal_reconnect_required")
  );
}

/** True when the request failed because of the workspace's plan (trial ended, or a limit reached). */
export function needsUpgrade(error: unknown): error is ApiError {
  return error instanceof ApiError && (error.code === "subscription_required" || error.code === "plan_limit_reached");
}
