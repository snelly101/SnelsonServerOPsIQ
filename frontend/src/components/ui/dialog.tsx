import * as D from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

const overlay = "fixed inset-0 z-40 bg-black/45 animate-fade-in";

export function Dialog({ open, onOpenChange, title, description, children, footer, size = "md" }: {
  open: boolean; onOpenChange: (o: boolean) => void; title: string; description?: ReactNode; children: ReactNode; footer?: ReactNode; size?: "sm" | "md" | "lg";
}) {
  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Overlay className={overlay} />
        <D.Content
          className={cn(
            "fixed z-50 left-1/2 top-[12vh] -translate-x-1/2 w-[calc(100vw-2rem)] max-h-[80vh] flex flex-col rounded-lg border border-border bg-raised shadow-pop animate-fade-in",
            { sm: "max-w-sm", md: "max-w-lg", lg: "max-w-2xl" }[size],
          )}
        >
          <div className="flex items-start justify-between gap-4 px-4 pt-4 pb-3 border-b">
            <div>
              <D.Title className="text-base font-semibold">{title}</D.Title>
              {description ? <D.Description className="mt-0.5 text-xs text-fg-muted">{description}</D.Description> : <D.Description className="sr-only">{title}</D.Description>}
            </div>
            <D.Close className="rounded p-1 text-fg-subtle hover:bg-muted hover:text-fg" aria-label="Close"><X className="size-4" /></D.Close>
          </div>
          <div className="px-4 py-3 overflow-y-auto">{children}</div>
          {footer && <div className="flex justify-end gap-2 px-4 py-3 border-t bg-muted/40 rounded-b-lg">{footer}</div>}
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}

/** Right-hand side panel for contextual detail without leaving the page. */
export function Sheet({ open, onOpenChange, title, subtitle, children, width = "max-w-xl" }: {
  open: boolean; onOpenChange: (o: boolean) => void; title: ReactNode; subtitle?: ReactNode; children: ReactNode; width?: string;
}) {
  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Overlay className={overlay} />
        <D.Content className={cn("fixed z-50 inset-y-0 right-0 w-full flex flex-col border-l border-border bg-surface shadow-pop animate-slide-in", width)}>
          <div className="flex items-start justify-between gap-4 px-4 py-3 border-b">
            <div className="min-w-0">
              <D.Title className="text-base font-semibold truncate">{title}</D.Title>
              <D.Description asChild><div className="mt-0.5 text-xs text-fg-muted">{subtitle ?? <span className="sr-only">Details</span>}</div></D.Description>
            </div>
            <D.Close className="rounded p-1 text-fg-subtle hover:bg-muted hover:text-fg" aria-label="Close panel"><X className="size-4" /></D.Close>
          </div>
          <div className="flex-1 overflow-y-auto px-4 py-3">{children}</div>
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}
