import { OrganizationSwitcher, UserButton } from "@clerk/react";
import { clerkActive } from "./clerk";

/** Workspace switcher and account menu (shown only when signed in with Clerk, not in the demo). */
export function AccountControls() {
  if (!clerkActive) {
    return null;
  }
  return (
    <div className="flex items-center justify-between gap-2 border-t border-white/10 px-3 py-3">
      <OrganizationSwitcher
        hidePersonal
        afterSelectOrganizationUrl="/"
        afterCreateOrganizationUrl="/"
        appearance={{
          // Light text on the dark sidebar (the popover itself keeps Clerk's light theme).
          elements: {
            organizationSwitcherTrigger: {
              color: "white",
              "&:hover": { backgroundColor: "rgba(255, 255, 255, 0.05)", color: "white" },
            },
            organizationPreviewMainIdentifier__organizationSwitcherTrigger: { color: "white" },
            organizationSwitcherTriggerIcon: { color: "rgba(255, 255, 255, 0.7)" },
          },
        }}
      />
      <UserButton />
    </div>
  );
}