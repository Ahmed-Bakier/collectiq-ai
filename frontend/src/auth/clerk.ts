import { demoMode } from "./demo";

// Sign-in configuration. Without a publishable key, sign-in is off (local development):
// the backend then serves every request from the default workspace.

export const CLERK_PUBLISHABLE_KEY: string = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY ?? "";

export const signInEnabled = CLERK_PUBLISHABLE_KEY.trim().length > 0;

// Clerk is loaded only outside the instant demo (a demo visitor has no Clerk account).
export const clerkActive = signInEnabled && !demoMode;
