import * as M from "@radix-ui/react-dropdown-menu";
import { Check } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export const DropdownMenu = M.Root;
export const DropdownMenuTrigger = M.Trigger;

export function DropdownMenuContent({ className, children, align = "end", ...props }: M.DropdownMenuContentProps) {
  return (
    <M.Portal>
      <M.Content align={align} sideOffset={4}
        className={cn("z-50 min-w-[180px] max-h-[70vh] overflow-y-auto rounded-md border border-border bg-raised p-1 shadow-pop animate-fade-in", className)} {...props}>
        {children}
      </M.Content>
    </M.Portal>
  );
}
const item = "flex items-center gap-2 rounded px-2 py-1.5 text-sm cursor-default select-none outline-none data-[highlighted]:bg-muted data-[disabled]:opacity-50 [&_svg]:size-3.5 [&_svg]:text-fg-subtle";

export function DropdownMenuItem({ className, ...props }: M.DropdownMenuItemProps) {
  return <M.Item className={cn(item, className)} {...props} />;
}
export function DropdownMenuCheckboxItem({ className, children, ...props }: M.DropdownMenuCheckboxItemProps) {
  return (
    <M.CheckboxItem className={cn(item, "pl-7 relative", className)} onSelect={(e) => e.preventDefault()} {...props}>
      <M.ItemIndicator className="absolute left-2"><Check /></M.ItemIndicator>
      {children}
    </M.CheckboxItem>
  );
}
export function DropdownMenuLabel({ children }: { children: ReactNode }) {
  return <M.Label className="px-2 py-1 label">{children}</M.Label>;
}
export function DropdownMenuSeparator() {
  return <M.Separator className="my-1 h-px bg-border" />;
}
