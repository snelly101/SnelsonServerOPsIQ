import { Construction } from "lucide-react";
import { PageHeader } from "@/components/ui/misc";

/** Rendered for navigation items whose page has not been built yet. Replace in src/routes.tsx. */
export function NotBuiltYet({ title }: { title: string }) {
  return (
    <>
      <PageHeader title={title} />
      <div className="rounded-md border border-dashed border-border-strong bg-surface px-6 py-14 text-center" data-placeholder>
        <Construction className="mx-auto size-7 text-fg-subtle mb-2.5" strokeWidth={1.5} aria-hidden />
        <p className="text-sm font-medium">Not built yet</p>
        <p className="mt-1 text-xs text-fg-muted max-w-md mx-auto">The “{title}” page is part of the S.A.M. navigation but its interface has not been implemented in this build. No data is shown here.</p>
      </div>
    </>
  );
}

export function NotFound() {
  return (
    <div className="px-6 py-16 text-center">
      <p className="text-sm font-medium">Page not found</p>
      <p className="mt-1 text-xs text-fg-muted">The address does not match any S.A.M. page.</p>
    </div>
  );
}
