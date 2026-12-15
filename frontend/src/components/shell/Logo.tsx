export function Logo({ collapsed }: { collapsed?: boolean }) {
  return (
    <div className="flex items-center gap-2.5 min-w-0">
      <svg viewBox="0 0 32 32" className="size-7 shrink-0" aria-hidden>
        <rect width="32" height="32" rx="7" className="fill-accent/15" />
        <path d="M7 17.5h4.2l2.3-6 4 11 2.6-7h4.9" fill="none" className="stroke-[#5b9bff]" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      {!collapsed && (
        <div className="min-w-0 leading-tight">
          <div className="text-sm font-semibold text-white truncate">SnelsonServer <span className="text-[#7fb0ff]">S.A.M.</span></div>
          <div className="text-2xs text-sidebar-muted truncate">IT Operations &amp; Infrastructure Assurance</div>
        </div>
      )}
    </div>
  );
}
