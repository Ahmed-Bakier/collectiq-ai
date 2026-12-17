/// <reference types="vite/client" />

interface ImportMetaEnv {
  // Clerk publishable key (pk_test_... / pk_live_...). Public by design; empty = sign-in off.
  readonly VITE_CLERK_PUBLISHABLE_KEY?: string;
  // The public website (e.g. https://getowlvoice.com): demo and sign-in screens link back to it.
  readonly VITE_LANDING_URL?: string;
}
