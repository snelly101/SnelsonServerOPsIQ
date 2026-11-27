import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import type { Summary } from "./types";

/** Shared, cached queries used across the shell and pages. */
export function useSummary() {
  return useQuery<Summary>({ queryKey: ["/dashboard/summary"], queryFn: () => api.get("/dashboard/summary"), refetchInterval: 60_000, staleTime: 20_000 });
}
export function useMeta() {
  return useQuery<any>({ queryKey: ["/meta"], queryFn: () => api.get("/meta"), staleTime: Infinity });
}
export function useUsers() {
  return useQuery<{ id: string; display_name: string; role: string; is_active: boolean }[]>({ queryKey: ["/users"], queryFn: () => api.get("/users"), staleTime: 5 * 60_000 });
}
export function useIntegrationNames(): Record<string, string> {
  const meta = useMeta();
  const out: Record<string, string> = {};
  for (const t of meta.data?.integration_types ?? []) out[t.type_key] = t.display_name;
  return out;
}
