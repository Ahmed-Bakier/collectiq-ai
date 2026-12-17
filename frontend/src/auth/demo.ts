// Instant demo: a visitor who asked for a demo on the website opens the app with
// #demo=<token> in the address. The token is signed by the Owlvoice server and lets
// the visitor into the shared Sandbox demo workspace without a Clerk account.
//
// The token is kept in sessionStorage (this tab only, gone when the tab closes) and
// removed from the address bar at once, so copying the URL never shares it.
// This module runs before anything else reads the address (see main.tsx).

const TOKEN_KEY = "owlvoice-demo-token";
const EXPIRED_KEY = "owlvoice-demo-expired";
const TOKEN_PATTERN = /^ovdemo\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/;

/** The public website (getowlvoice.com). Empty = no links to it. */
export const LANDING_URL: string = (import.meta.env.VITE_LANDING_URL ?? "").trim().replace(/\/+$/, "");

function tabStorage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null; // Storage blocked: the demo still works until the page is reloaded.
  }
}

function read(key: string): string | null {
  try {
    return tabStorage()?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

function write(key: string, value: string | null): void {
  try {
    if (value === null) {
      tabStorage()?.removeItem(key);
    } else {
      tabStorage()?.setItem(key, value);
    }
  } catch {
    // Nothing to do: storage is optional.
  }
}

/** The token from #demo=..., removed from the address bar. */
function takeTokenFromAddress(): string | null {
  const match = /^#demo=([^&#]+)$/.exec(window.location.hash);
  if (!match) {
    return null;
  }
  window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
  let token: string;
  try {
    token = decodeURIComponent(match[1]);
  } catch {
    return null;
  }
  return TOKEN_PATTERN.test(token) ? token : null;
}

/** When the token stops working (ms since epoch), read from its payload; null if unreadable. */
export function tokenExpiresAt(token: string): number | null {
  try {
    const payload = token.split(".")[1];
    const json = atob(payload.replace(/-/g, "+").replace(/_/g, "/"));
    const exp: unknown = JSON.parse(json).exp;
    return typeof exp === "number" ? exp * 1000 : null;
  } catch {
    return null;
  }
}

function startingToken(): string | null {
  const fromAddress = takeTokenFromAddress();
  if (fromAddress) {
    write(TOKEN_KEY, fromAddress);
    write(EXPIRED_KEY, null);
  }
  const token = fromAddress ?? read(TOKEN_KEY);
  if (token === null || !TOKEN_PATTERN.test(token)) {
    return null;
  }
  const expiresAt = tokenExpiresAt(token);
  if (expiresAt !== null && expiresAt <= Date.now()) {
    write(TOKEN_KEY, null);
    write(EXPIRED_KEY, "1");
    return null;
  }
  return token;
}

/** The demo token for this tab, or null outside the demo. Fixed for the page's lifetime. */
export const demoToken: string | null = startingToken();
export const demoMode = demoToken !== null;
/** True when this tab's demo link ran out (shown once, instead of the sign-in screen). */
export const demoExpired = !demoMode && read(EXPIRED_KEY) === "1";
export const demoExpiresAt: number | null = demoToken ? tokenExpiresAt(demoToken) : null;

/** Leave the demo: to the website (or sign-in) on exit, to the "expired" screen when the link ran out. */
export function endDemo(reason: "exit" | "expired"): void {
  write(TOKEN_KEY, null);
  write(EXPIRED_KEY, reason === "expired" ? "1" : null);
  window.location.replace(reason === "exit" && LANDING_URL ? `${LANDING_URL}/` : "/");
}

/** From the "expired" screen to the normal sign-in screen. */
export function dismissDemoExpired(): void {
  write(EXPIRED_KEY, null);
  window.location.replace("/");
}

/** Links to the website: the demo request form and the waitlist. */
export const REQUEST_DEMO_URL = LANDING_URL ? `${LANDING_URL}/#request-demo` : "";
export const WAITLIST_URL = LANDING_URL ? `${LANDING_URL}/#join` : "";
