import { useState, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ClerkProvider, SignIn, TaskChooseOrganization, useAuth } from "@clerk/react";
import { OwlvoiceLogo } from "../components/brand/OwlvoiceLogo";
import { LoadingState } from "../components/common/ui";
import { CLERK_PUBLISHABLE_KEY, signInEnabled } from "./clerk";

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

/** Wraps the app: sign-in, workspace selection, and a data cache per workspace. */
export function AuthGate({ children }: { children: ReactNode }) {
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
    </div>
  );
}
