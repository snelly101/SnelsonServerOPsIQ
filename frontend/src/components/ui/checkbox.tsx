import * as P from "@radix-ui/react-checkbox";
import { Check, Minus } from "lucide-react";
import { cn } from "@/lib/utils";

export function Checkbox({ className, checked, ...props }: P.CheckboxProps) {
  return (
    <P.Root
      checked={checked}
      className={cn(
        "size-4 shrink-0 rounded-[4px] border border-border-strong bg-surface inline-flex items-center justify-center data-[state=checked]:bg-accent data-[state=checked]:border-accent data-[state=indeterminate]:bg-accent data-[state=indeterminate]:border-accent text-accent-fg",
        className,
      )}
      {...props}
    >
      <P.Indicator>{checked === "indeterminate" ? <Minus className="size-3" strokeWidth={3} /> : <Check className="size-3" strokeWidth={3} />}</P.Indicator>
    </P.Root>
  );
}
