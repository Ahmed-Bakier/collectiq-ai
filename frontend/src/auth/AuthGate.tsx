import { useState, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ClerkProvider, SignIn, TaskChooseOrganization, useAuth } from "@clerk/react";
import { LoadingState } from "../components/common/ui";
import { CLERK_PUBLISHABLE_KEY, signInEnabled } from "./clerk";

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
    <ClerkProvider publishableKey={CLERK_PUBLISHABLE_KEY} afterSignOutUrl="/">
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
      <div className="flex items-center gap-2.5">
        <div aria-hidden className="grid size-9 place-items-center rounded-lg bg-accent text-sm font-bold text-white">
          CQ
        </div>
        <p className="text-lg font-semibold">CollectIQ AI</p>
      </div>
      {children}
    </div>
  );
}
