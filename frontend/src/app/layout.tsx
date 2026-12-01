import type { Metadata } from "next";

import { AppShell } from "@/components/app-shell";
import { AuthProvider } from "@/components/auth-context";

import "./globals.css";

export const metadata: Metadata = {
  title: "DataOps Hub — Observabilidade & Qualidade de Dados",
  description:
    "Plataforma DataOps Hub para monitoramento de pipelines, qualidade de dados (Pandera), incidentes e assistente operacional.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="pt-BR">
      <body>
        <AuthProvider>
          <AppShell>{children}</AppShell>
        </AuthProvider>
      </body>
    </html>
  );
}
