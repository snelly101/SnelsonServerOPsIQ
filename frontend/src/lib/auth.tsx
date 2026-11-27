import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, type ReactNode } from "react";
import { api, ApiError, onUnauthenticated, setCsrfToken } from "./api";
import type { AuthConfig, Me } from "./types";

interface AuthCtx {
  me: Me;
  can: (permission: string) => boolean;
  signOut: () => Promise<void>;
  /** Merge a patch into the user's persisted preferences (theme, table layouts, sidebar…). */
  setPref: (key: string, value: unknown) => void;
}
const Ctx = createContext<AuthCtx | null>(null);

export function useAuth(): AuthCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error("useAuth outside AuthProvider");
  return c;
}
export function useAuthOptional() {
  return useContext(Ctx);
}

export function useAuthConfig() {
  return useQuery<AuthConfig>({ queryKey: ["auth-config"], queryFn: () => api.get("/auth/config"), staleTime: Infinity, retry: 1 });
}

export function useMe() {
  return useQuery<Me | null>({
    queryKey: ["me"],
    queryFn: async () => {
      try {
        const me = await api.get<Me>("/auth/me");
        setCsrfToken(me.csrf_token);
        return me;
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return null;
        throw e;
      }
    },
    staleTime: 5 * 60_000,
    retry: false,
  });
}

let prefTimer: ReturnType<typeof setTimeout> | undefined;

export function AuthProvider({ me, children }: { me: Me; children: ReactNode }) {
  const qc = useQueryClient();
  useEffect(() => onUnauthenticated(() => qc.setQueryData(["me"], null)), [qc]);

  const setPref = useCallback(
    (key: string, value: unknown) => {
      const cur = qc.getQueryData<Me>(["me"]);
      if (!cur) return;
      const preferences = { ...cur.preferences, [key]: value };
      qc.setQueryData(["me"], { ...cur, preferences });
      clearTimeout(prefTimer);
      // debounce: column drags etc. produce many updates
      prefTimer = setTimeout(() => {
        const latest = qc.getQueryData<Me>(["me"]);
        if (latest) api.put("/me/preferences", { preferences: latest.preferences }).catch(() => undefined);
      }, 600);
    },
    [qc],
  );

  const value = useMemo<AuthCtx>(
    () => ({
      me,
      can: (p) => me.permissions.includes(p),
      setPref,
      signOut: async () => {
        try {
          await api.post("/auth/logout");
        } finally {
          setCsrfToken("");
          qc.clear();
          window.location.assign("/");
        }
      },
    }),
    [me, qc, setPref],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
