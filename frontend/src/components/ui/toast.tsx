import { CheckCircle2, CircleAlert, X } from "lucide-react";
import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";

interface ToastItem { id: number; kind: "success" | "error"; message: string }
const Ctx = createContext<{ success: (m: string) => void; error: (m: string) => void } | null>(null);

export function useToast() {
  const c = useContext(Ctx);
  if (!c) throw new Error("useToast outside ToastProvider");
  return c;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const push = useCallback((kind: ToastItem["kind"], message: string) => {
    const id = Date.now() + Math.random();
    setItems((x) => [...x.slice(-3), { id, kind, message }]);
    setTimeout(() => setItems((x) => x.filter((i) => i.id !== id)), kind === "error" ? 8000 : 4000);
  }, []);
  const [api] = useState(() => ({ success: (m: string) => push("success", m), error: (m: string) => push("error", m) }));
  return (
    <Ctx.Provider value={api}>
      {children}
      <div className="fixed bottom-4 right-4 z-[70] flex flex-col gap-2 w-[min(360px,calc(100vw-2rem))]" role="region" aria-label="Notifications">
        {items.map((t) => (
          <div key={t.id} role={t.kind === "error" ? "alert" : "status"}
            className={cn("flex items-start gap-2 rounded-md border bg-raised px-3 py-2 text-sm shadow-pop animate-slide-in", t.kind === "error" ? "border-crit/40" : "border-border")}>
            {t.kind === "error" ? <CircleAlert className="size-4 mt-0.5 text-crit shrink-0" /> : <CheckCircle2 className="size-4 mt-0.5 text-ok shrink-0" />}
            <span className="flex-1 min-w-0 break-words">{t.message}</span>
            <button className="text-fg-subtle hover:text-fg" aria-label="Dismiss" onClick={() => setItems((x) => x.filter((i) => i.id !== t.id))}><X className="size-3.5" /></button>
          </div>
        ))}
      </div>
    </Ctx.Provider>
  );
}
