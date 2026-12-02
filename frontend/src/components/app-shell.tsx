"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  AlertTriangle,
  Bot,
  Database,
  ExternalLink,
  GitBranch,
  LogIn,
  LogOut,
  ShieldCheck,
  Sparkles,
} from "lucide-react";

import { useAuth } from "@/components/auth-context";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { API_DOCS_URL } from "@/lib/api";
import { cn } from "@/lib/utils";

const NAV_ITEMS = [
  { href: "/", label: "Overview", icon: Activity },
  { href: "/sources", label: "Fontes", icon: Database },
  { href: "/pipelines", label: "Pipelines", icon: GitBranch },
  { href: "/incidents", label: "Incidentes", icon: AlertTriangle },
  { href: "/assistant", label: "Assistente IA", icon: Bot },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { mode, user, loading, logout } = useAuth();
  const [loggingOut, setLoggingOut] = React.useState(false);

  const handleLogout = async () => {
    setLoggingOut(true);
    try {
      await logout();
    } finally {
      setLoggingOut(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      {/* Persistent Demo / Admin Mode Banner */}
      <div
        className={cn(
          "border-b px-4 py-2 text-xs sm:px-6",
          mode === "admin"
            ? "border-emerald-200 bg-emerald-50 text-emerald-900"
            : "border-amber-200 bg-amber-50 text-amber-950"
        )}
      >
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            {mode === "admin" ? (
              <>
                <ShieldCheck className="h-4 w-4 text-emerald-700" />
                <Badge variant="success">Modo Admin</Badge>
                <span>
                  Autenticado como <strong>{user?.email}</strong> — ações administrativas habilitadas.
                </span>
              </>
            ) : (
              <>
                <Sparkles className="h-4 w-4 text-amber-700" />
                <Badge variant="warning">Modo Demo</Badge>
                <span>
                  Visualização pública somente leitura sobre dados determinísticos de demonstração.
                </span>
              </>
            )}
          </div>

          <div className="flex items-center gap-2">
            <a
              href={API_DOCS_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              API /docs
              <ExternalLink className="h-3 w-3" />
            </a>

            {!loading && mode === "admin" ? (
              <Button
                variant="outline"
                size="sm"
                onClick={handleLogout}
                disabled={loggingOut}
              >
                <LogOut className="h-3.5 w-3.5" />
                {loggingOut ? "Saindo..." : "Sair"}
              </Button>
            ) : (
              <Link
                href="/login"
                className="inline-flex h-8 items-center gap-1.5 rounded-md bg-slate-900 px-3 text-xs font-medium text-white hover:bg-slate-800"
              >
                <LogIn className="h-3.5 w-3.5" />
                Login Admin
              </Link>
            )}
          </div>
        </div>
      </div>

      {/* Main Shell Layout */}
      <div className="mx-auto flex max-w-7xl flex-col md:flex-row">
        {/* Sidebar Navigation */}
        <aside className="w-full border-b border-slate-200 bg-white md:min-h-[calc(100vh-41px)] md:w-64 md:border-b-0 md:border-r">
          <div className="flex items-center justify-between border-b border-slate-100 px-5 py-4">
            <Link href="/" className="flex items-center gap-2.5">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-900 text-xs font-bold text-white">
                DH
              </div>
              <div>
                <p className="text-sm font-bold tracking-tight text-slate-900">DataOps Hub</p>
                <p className="text-[11px] text-slate-500">Observabilidade &amp; Qualidade</p>
              </div>
            </Link>
          </div>

          <nav className="flex gap-1 overflow-x-auto p-3 md:flex-col">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const isActive =
                item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);

              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={cn(
                    "flex items-center gap-2.5 whitespace-nowrap rounded-lg px-3 py-2 text-sm font-medium transition-colors",
                    isActive
                      ? "bg-slate-900 text-white"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                  )}
                >
                  <Icon className="h-4 w-4 shrink-0" />
                  {item.label}
                </Link>
              );
            })}
          </nav>

          <div className="hidden border-t border-slate-100 p-4 md:block">
            <div className="rounded-lg bg-slate-50 p-3 text-xs text-slate-600">
              <p className="font-semibold text-slate-800">MVP Completo (Slices 1–5)</p>
              <p className="mt-1 leading-relaxed">
                Pipelines Pandera, quarentena rastreável, incidentes, relatórios JSON/CSV e
                Assistente IA read-only (<code>google-genai</code> / <code>mock</code>).
              </p>
            </div>
          </div>
        </aside>

        {/* Page Content */}
        <main className="flex-1 p-5 sm:p-8">{children}</main>
      </div>
    </div>
  );
}
