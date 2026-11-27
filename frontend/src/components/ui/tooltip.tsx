import * as T from "@radix-ui/react-tooltip";
import type { ReactNode } from "react";

export const TooltipProvider = T.Provider;

export function Tooltip({ content, children, side = "top" }: { content: ReactNode; children: ReactNode; side?: "top" | "bottom" | "left" | "right" }) {
  if (!content) return <>{children}</>;
  return (
    <T.Root>
      <T.Trigger asChild>{children}</T.Trigger>
      <T.Portal>
        <T.Content side={side} sideOffset={5} className="z-[60] max-w-xs rounded border border-border bg-raised px-2 py-1.5 text-xs leading-snug text-fg shadow-pop animate-fade-in">
          {content}
        </T.Content>
      </T.Portal>
    </T.Root>
  );
}
