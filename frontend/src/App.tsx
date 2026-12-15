import { AppShell } from "./components/shell/AppShell";
import { ErrorState } from "./components/ui/empty-state";
import { AuthProvider, useMe } from "./lib/auth";
import { useTheme } from "./lib/theme";
import { api, setCsrfToken } from "./lib/api";
import { ForcedPasswordChange } from "./pages/ChangePassword";
import { Login } from "./pages/Login";
import { AppRoutes } from "./routes";

function Themed({ children }: { children: React.ReactNode }) {
  useTheme();
  return <>{children}</>;
}

export function App() {
  const me = useMe();
  if (me.isLoading) {
    return <div className="h-screen flex items-center justify-center text-sm text-fg-muted" role="status">Loading S.A.M.…</div>;
  }
  if (me.isError) {
    return <div className="h-screen flex items-center justify-center"><ErrorState error={me.error} retry={() => me.refetch()} /></div>;
  }
  if (!me.data) return <Themed><Login /></Themed>;
  if (me.data.must_change_password) {
    const signOut = async () => {
      await api.post("/auth/logout").catch(() => undefined);
      setCsrfToken("");
      window.location.assign("/");
    };
    return <Themed><ForcedPasswordChange email={me.data.email} onSignOut={() => void signOut()} /></Themed>;
  }
  return (
    <AuthProvider me={me.data}>
      <Themed>
        <AppShell><AppRoutes /></AppShell>
      </Themed>
    </AuthProvider>
  );
}
