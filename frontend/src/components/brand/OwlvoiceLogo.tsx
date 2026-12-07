/** The Owlvoice owl mark: orange head, open eyes, small beak. */
export function OwlMark({ className = "size-9" }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" className={className} aria-hidden focusable="false">
      <path
        fill="#FF754A"
        d="M32 60 C19 60 9 50 9 34 C9 26 11 20.5 13.5 17 L9 3 L23 10.5 C26 9 29 8 32 8 C35 8 38 9 41 10.5 L55 3 L50.5 17 C53 20.5 55 26 55 34 C55 50 45 60 32 60 Z"
      />
      <path
        fill="#FDFDFD"
        d="M12.5 33 a9.5 9.5 0 1 0 19 0 a9.5 9.5 0 1 0 -19 0 Z M32.5 33 a9.5 9.5 0 1 0 19 0 a9.5 9.5 0 1 0 -19 0 Z M32 40 L35.5 45 L32 50.5 L28.5 45 Z"
      />
      <path fill="#121212" d="M19 33.5 a4 4 0 1 0 8 0 a4 4 0 1 0 -8 0 Z M39 33.5 a4 4 0 1 0 8 0 a4 4 0 1 0 -8 0 Z" />
    </svg>
  );
}

/** Mark plus the "owlvoice" wordmark. The wordmark takes the current text color. */
export function OwlvoiceLogo({ tagline, size = "md" }: { tagline?: string; size?: "md" | "lg" }) {
  const large = size === "lg";
  return (
    <div className="flex items-center gap-2.5">
      <OwlMark className={large ? "size-10" : "size-9"} />
      <div>
        <p className={`font-bold leading-tight tracking-tight ${large ? "text-2xl" : "text-xl"}`}>owlvoice</p>
        {tagline && <p className="text-xs opacity-60">{tagline}</p>}
      </div>
    </div>
  );
}
