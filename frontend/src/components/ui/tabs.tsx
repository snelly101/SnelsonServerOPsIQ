import * as T from "@radix-ui/react-tabs";
import { cn } from "@/lib/utils";

export const Tabs = T.Root;
export function TabsList({ className, ...props }: T.TabsListProps) {
  return <T.List className={cn("flex gap-4 border-b border-border", className)} {...props} />;
}
export function TabsTrigger({ className, ...props }: T.TabsTriggerProps) {
  return (
    <T.Trigger
      className={cn("-mb-px border-b-2 border-transparent px-0.5 pb-2 pt-1 text-sm font-medium text-fg-muted hover:text-fg data-[state=active]:border-accent data-[state=active]:text-fg", className)}
      {...props}
    />
  );
}
export function TabsContent({ className, ...props }: T.TabsContentProps) {
  return <T.Content className={cn("pt-3 focus-visible:outline-none", className)} {...props} />;
}
