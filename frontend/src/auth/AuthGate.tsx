import { useState, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ClerkProvider, SignIn, TaskChooseOrganization, useAuth } from "@clerk/react";
import { ArrowLeft, Clock } from "lucide-react";
import { OwlvoiceLogo } from "../components/brand/OwlvoiceLogo";
import { LoadingState } from "../components/common/ui";
import { CLERK_PUBLISHABLE_KEY, signInEnabled } from "./clerk";
import { LANDING_URL, REQUEST_DEMO_URL, demoExpired, demoMode, dismissDemoExpired } from "./demo";

// Owlvoice colors and font for Clerk's sign-in, workspace and account screens.
const CLERK_APPEARANCE = {
  variables: {
    colorPrimary: "#FF754A",
    colorPrimaryForeground: "#121212",
    colorForeground: "#121212",
    colorMutedForeground: "#6B6B6B",
    colorBackground: "#FDFDFD",
    colorRing: "#B03F1C",
    colorDanger: "#D13D3A",
    fontFamily: '"Plus Jakarta Sans", ui-sans-serif, system-ui, sans-serif',
    borderRadius: "0.75rem",
  },
  elements: {
    // Our own logo already sits above the card, so Clerk's copy would repeat it.
    logoBox: { display: "none" },
    // Orange text is too light on white; links use the darker brand ink.
    formFieldAction: { color: "#B03F1C" },
    footerActionLink: { color: "#B03F1C" },
  },
};

function newQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
  });
}

/** Wraps the app: sign-in (or the instant demo), workspace selection, and a data cache per workspace. */
export function AuthGate({ children }: { children: ReactNode }) {
  if (demoMode) {
    // A demo visitor: no Clerk at all; the server puts the demo token in the demo workspace.
    return <WorkspaceScope>{children}</WorkspaceScope>;
  }
  if (demoExpired) {
    return (
      <CenteredScreen>
        <DemoExpired />
      </CenteredScreen>
    );
  }
  if (!signInEnabled) {
    return <WorkspaceScope>{children}</WorkspaceScope>;
  }
  return (
    <ClerkProvider publishableKey={CLERK_PUBLISHABLE_KEY} afterSignOutUrl="/" appearance={CLERK_APPEARANCE}>
      <SignedInWithWorkspace>{children}</SignedInWithWorkspace>
    </ClerkProvider>
  );
}

function SignedInWithWorkspace({ children }: { children: ReactNode }) {
  // Pending sessions (signed in, no workspace chosen yet) count as signed in here,
  // so the user is asked to choose a workspace instead of signing in again.
  const { isLoaded, isSignedIn, orgId } = useAuth({ treatPendingAsSignedOut: false });

  if (!isLoaded) {
    return (
      <CenteredScreen>
        <LoadingState label="Loading…" />
      </CenteredScreen>
    );
  }
  if (!isSignedIn) {
    return (
      <CenteredScreen>
        <SignIn routing="hash" withSignUp />
      </CenteredScreen>
    );
  }
  if (!orgId) {
    return (
      <CenteredScreen>
        <TaskChooseOrganization redirectUrlComplete="/" />
      </CenteredScreen>
    );
  }
  // A new cache (and fresh app state) for each workspace: one business never sees
  // another business's data, even for a moment after switching.
  return <WorkspaceScope key={orgId}>{children}</WorkspaceScope>;
}

function WorkspaceScope({ children }: { children: ReactNode }) {
  const [queryClient] = useState(newQueryClient);
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}

function CenteredScreen({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-6 bg-surface px-4 py-10 font-sans text-ink">
      <OwlvoiceLogo size="lg" />
      <p className="-mt-3 text-sm text-muted">Your invoices, watched. Your clients, asked kindly.</p>
      {children}
      {LANDING_URL && (
        <a
          href={`${LANDING_URL}/`}
          className="inline-flex items-center gap-1.5 rounded-md text-sm font-medium text-brand-ink hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
        >
          <ArrowLeft className="size-4" aria-hidden />
          Back to the Owlvoice website
        </a>
      )}
    </div>
  );
}

function DemoExpired() {
  return (
    <section
      aria-labelledby="demo-expired-title"
      className="w-full max-w-md rounded-2xl border border-line bg-card p-6 text-center shadow-[0_1px_2px_rgba(18,18,18,0.04)]"
    >
      <span className="mx-auto flex size-10 items-center justify-center rounded-full bg-brand-soft text-brand-ink">
        <Clock className="size-5" aria-hidden />
      </span>
      <h1 id="demo-expired-title" className="mt-4 text-lg font-semibold text-ink">
        Your demo link has expired
      </h1>
      <p className="mt-2 text-sm text-muted">
        Demo links work for a couple of hours. Getting a new one takes a few seconds, with no sign-up.
      </p>
      <div className="mt-6 flex flex-col gap-2 sm:flex-row sm:justify-center">
        {REQUEST_DEMO_URL && (
          <a
            href={REQUEST_DEMO_URL}
            className="rounded-lg bg-brand px-4 py-2 text-sm font-semibold text-on-brand transition-colors hover:bg-brand-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2"
          >
            Get a new demo link
          </a>
        )}
        <button
          type="button"
          onClick={dismissDemoExpired}
          className="rounded-lg border border-line px-4 py-2 text-sm font-medium text-ink transition-colors hover:bg-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
        >
          Sign in instead
        </button>
      </div>
    </section>
  );
}
