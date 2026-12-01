"use client";

import * as React from "react";

import { fetchAuthMe, logoutAdmin, type UserPublic } from "@/lib/api";

interface AuthContextValue {
  mode: "demo" | "admin";
  user: UserPublic | null;
  loading: boolean;
  refreshAuth: () => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = React.createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [mode, setMode] = React.useState<"demo" | "admin">("demo");
  const [user, setUser] = React.useState<UserPublic | null>(null);
  const [loading, setLoading] = React.useState<boolean>(true);

  const refreshAuth = React.useCallback(async () => {
    try {
      const data = await fetchAuthMe();
      setMode(data.mode);
      setUser(data.user);
    } catch {
      setMode("demo");
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void refreshAuth();
  }, [refreshAuth]);

  const logout = React.useCallback(async () => {
    try {
      await logoutAdmin();
    } finally {
      setMode("demo");
      setUser(null);
    }
  }, []);

  const value = React.useMemo(
    () => ({ mode, user, loading, refreshAuth, logout }),
    [mode, user, loading, refreshAuth, logout]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = React.useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth deve ser usado dentro de AuthProvider.");
  }
  return ctx;
}
