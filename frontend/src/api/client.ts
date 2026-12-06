// Minimal typed API client. All requests go to the CollectIQ backend (/api),
// never directly to PayPal or the AI provider.

import { getToken } from "@clerk/react";
import { signInEnabled } from "../auth/clerk";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly paypalDebugId: string | null;

  constructor(status: number, code: string, message: string, paypalDebugId: string | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.paypalDebugId = paypalDebugId;
  }
}

interface ErrorBody {
  error?: { code?: string; message?: string; paypal_debug_id?: string | null };
}

/** The signed-in user's session token for the active workspace (null when sign-in is off). */
async function sessionToken(): Promise<string | null> {
  if (!signInEnabled) {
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
    throw new ApiError(0, "network_error", "Cannot reach the CollectIQ server. Is the backend running?");
  }

  if (!response.ok) {
    let body: ErrorBody = {};
    try {
      body = (await response.json()) as ErrorBody;
    } catch {
      // Non-JSON error body: fall back to a generic message.
    }
    throw new ApiError(
      response.status,
      body.error?.code ?? "http_error",
      body.error?.message ?? `Request failed (HTTP ${response.status}).`,
      body.error?.paypal_debug_id ?? null,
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
