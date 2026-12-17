import { FlaskConical, LogOut } from "lucide-react";
import { WAITLIST_URL, demoExpiresAt, demoMode, endDemo } from "../../auth/demo";

/** Shown on every page of the instant demo: what this space is, and the ways out. */
export function DemoBanner() {
  if (!demoMode) {
    return null;
  }
  const until = demoExpiresAt
    ? new Date(demoExpiresAt).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" })
    : null;

  return (
    <section
      aria-label="Demo"
      className="mb-6 flex flex-col gap-3 rounded-xl border border-ai/30 bg-ai-soft px-4 py-3 text-ai-ink sm:flex-row sm:items-center sm:justify-between"
    >
      <div className="flex min-w-0 items-start gap-3">
        <FlaskConical className="mt-0.5 size-5 shrink-0" aria-hidden />
        <div className="min-w-0 text-sm">
          <p className="font-semibold">You're exploring the Owlvoice demo</p>
          <p className="mt-0.5 text-ai-ink/80">
            PayPal Sandbox data, shared with other visitors and reset daily. No real money moves.
            {until && ` Your link works until ${until}.`}
          </p>
        </div>
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        {WAITLIST_URL && (
          <a
            href={WAITLIST_URL}
            className="rounded-lg bg-brand px-3 py-1.5 text-sm font-semibold text-on-brand transition-colors hover:bg-brand-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2"
          >
            Join the waitlist
          </a>
        )}
        <button
          type="button"
          onClick={() => endDemo("exit")}
          className="inline-flex items-center gap-1.5 rounded-lg border border-ai/30 px-3 py-1.5 text-sm font-medium transition-colors hover:bg-white/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
        >
          <LogOut className="size-4" aria-hidden />
          Exit demo
        </button>
      </div>
    </section>
  );
}
