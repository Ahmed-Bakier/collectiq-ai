import { useMemo, useState } from "react";
import { Globe2 } from "lucide-react";
import { errorMessage } from "../../api/client";
import { useUpdateWorkspaceSettings, useWorkspaceSettings } from "../../api/hooks";
import type { WorkspaceSettings } from "../../api/types";
import { demoMode } from "../../auth/demo";
import { Card, ErrorState, LoadingState } from "../common/ui";

const PRIMARY_BUTTON =
  "inline-flex items-center gap-1.5 rounded-lg bg-brand px-3.5 py-2 text-sm font-semibold text-on-brand hover:bg-brand-hover disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus";
const LINK_BUTTON =
  "font-medium text-brand-ink underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus rounded";

// US zones first: the customers Owlvoice is built for.
const US_TIMEZONES: { zone: string; label: string }[] = [
  { zone: "America/New_York", label: "Eastern" },
  { zone: "America/Chicago", label: "Central" },
  { zone: "America/Denver", label: "Mountain" },
  { zone: "America/Phoenix", label: "Arizona" },
  { zone: "America/Los_Angeles", label: "Pacific" },
  { zone: "America/Anchorage", label: "Alaska" },
  { zone: "Pacific/Honolulu", label: "Hawaii" },
];
const US_ZONES = new Set(US_TIMEZONES.map(({ zone }) => zone));

function allTimezones(): string[] {
  try {
    return Intl.supportedValuesOf("timeZone");
  } catch {
    return []; // Older browsers: the US list and the saved zone are still offered.
  }
}

function browserTimezone(): string | null {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone ?? null;
  } catch {
    return null;
  }
}

/** "Mon, Dec 7, 4:34 AM" in the given zone, so the choice is easy to check. */
function nowIn(timezone: string): string {
  try {
    return new Intl.DateTimeFormat("en-US", {
      timeZone: timezone,
      weekday: "short",
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    }).format(new Date());
  } catch {
    return "";
  }
}

/** The workspace's timezone: it decides when an invoice is due, overdue, and what "today" is. */
export function WorkspaceSettingsCard() {
  const settings = useWorkspaceSettings();
  // Kept here: the form below starts over after a save, the save result must survive it.
  const update = useUpdateWorkspaceSettings();

  return (
    <Card className="p-5">
      <div className="flex items-center gap-3">
        <div aria-hidden className="grid size-10 place-items-center rounded-lg bg-brand-soft text-brand-ink">
          <Globe2 className="size-5" />
        </div>
        <div>
          <h2 className="font-semibold text-ink">Workspace</h2>
          <p className="text-sm text-muted">Where your business is: due dates and overdue days follow this timezone</p>
        </div>
      </div>

      {settings.isPending && <LoadingState label="Loading workspace settings…" />}
      {settings.isError && (
        <div className="mt-4">
          <ErrorState message={errorMessage(settings.error)} onRetry={() => settings.refetch()} />
        </div>
      )}
      {settings.data && <TimezoneForm key={settings.data.timezone} settings={settings.data} update={update} />}
    </Card>
  );
}

function TimezoneForm({
  settings,
  update,
}: {
  settings: WorkspaceSettings;
  update: ReturnType<typeof useUpdateWorkspaceSettings>;
}) {
  const [timezone, setTimezone] = useState(settings.timezone);
  const others = useMemo(() => {
    const zones = allTimezones().filter((zone) => !US_ZONES.has(zone));
    // Keep the saved zone selectable even if this browser does not list it.
    if (!US_ZONES.has(settings.timezone) && !zones.includes(settings.timezone)) zones.unshift(settings.timezone);
    return zones;
  }, [settings.timezone]);
  const browser = browserTimezone();
  const changed = timezone !== settings.timezone;

  if (!settings.can_manage) {
    return (
      <div className="mt-5 text-sm">
        <p className="text-xs font-medium uppercase tracking-wide text-muted">Timezone</p>
        <p className="mt-1 font-medium text-ink">{settings.timezone}</p>
        <p className="mt-1 text-muted">Now: {nowIn(settings.timezone)}</p>
        <p className="mt-3 text-muted">
          {demoMode
            ? "The demo's timezone is shared by every visitor, so it can't be changed here."
            : "Only workspace admins can change the timezone."}
        </p>
      </div>
    );
  }

  return (
    <form
      className="mt-5 space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (changed) update.mutate({ timezone });
      }}
    >
      <label className="block text-sm">
        <span className="font-medium text-ink">Timezone</span>
        <select
          value={timezone}
          onChange={(event) => setTimezone(event.target.value)}
          className="mt-1 w-full rounded-lg border border-line bg-card px-3 py-2 text-sm text-ink focus:border-focus focus:outline-none focus:ring-2 focus:ring-focus/30"
        >
          <optgroup label="United States">
            {US_TIMEZONES.map(({ zone, label }) => (
              <option key={zone} value={zone}>
                {label} ({zone})
              </option>
            ))}
          </optgroup>
          {others.length > 0 && (
            <optgroup label="All timezones">
              {others.map((zone) => (
                <option key={zone} value={zone}>
                  {zone}
                </option>
              ))}
            </optgroup>
          )}
        </select>
        <span className="mt-1 block text-xs text-muted">Now there: {nowIn(timezone)}</span>
      </label>

      {browser && browser !== timezone && (
        <p className="text-sm text-muted">
          Your browser is set to {browser}.{" "}
          <button type="button" onClick={() => setTimezone(browser)} className={LINK_BUTTON}>
            Use it
          </button>
        </p>
      )}

      {update.isError && <ErrorState message={errorMessage(update.error)} />}
      {update.isSuccess && !changed && (
        <p role="status" className="text-sm text-success">
          Saved. Due dates now follow {settings.timezone}.
        </p>
      )}

      <button type="submit" disabled={!changed || update.isPending} className={PRIMARY_BUTTON}>
        {update.isPending ? "Saving…" : "Save timezone"}
      </button>
    </form>
  );
}
