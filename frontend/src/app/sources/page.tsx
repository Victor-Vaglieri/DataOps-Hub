"use client";

import * as React from "react";
import Link from "next/link";
import {
  CheckCircle2,
  Database,
  FileSpreadsheet,
  Globe,
  KeyRound,
  Lock,
  LogIn,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  Upload,
  X,
} from "lucide-react";

import { useAuth } from "@/components/auth-context";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  createSource,
  deleteSource,
  fetchSources,
  testSourceConnection,
  updateSource,
  uploadSourceCsv,
  uploadSourceExcel,
  type DataSourceItem,
  type SourceTestResult,
  type SourceType,
} from "@/lib/api";

const MAX_UPLOAD_BYTES = 2 * 1024 * 1024;

interface CredentialPair {
  key: string;
  value: string;
}

interface SourceFormState {
  mode: "create" | "edit";
  sourceId: string | null;
  name: string;
  sourceType: SourceType;
  description: string;
  isActive: boolean;
  delimiter: string;
  encoding: string;
  sheetName: string;
  headerRow: number;
  url: string;
  method: "GET" | "HEAD";
  pgHost: string;
  pgPort: number;
  pgDatabase: string;
  pgSchema: string;
  pgTable: string;
  pgColumns: string;
  pgOrderBy: string;
  pgOrderDirection: "asc" | "desc";
  pgSslmode: "require" | "verify-ca" | "verify-full";
  pgStatementTimeoutMs: number;
  pgMaxRows: number;
  pgUsername: string;
  pgPassword: string;
  credentials: CredentialPair[];
}

function createInitialFormState(): SourceFormState {
  return {
    mode: "create",
    sourceId: null,
    name: "",
    sourceType: "csv",
    description: "",
    isActive: true,
    delimiter: ",",
    encoding: "utf-8",
    sheetName: "",
    headerRow: 1,
    url: "",
    method: "GET",
    pgHost: "",
    pgPort: 5432,
    pgDatabase: "",
    pgSchema: "public",
    pgTable: "",
    pgColumns: "",
    pgOrderBy: "",
    pgOrderDirection: "asc",
    pgSslmode: "require",
    pgStatementTimeoutMs: 15000,
    pgMaxRows: 50000,
    pgUsername: "",
    pgPassword: "",
    credentials: [],
  };
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatDateTime(iso: string | null): string {
  if (!iso) {
    return "Nunca testada";
  }
  try {
    return new Intl.DateTimeFormat("pt-BR", {
      dateStyle: "short",
      timeStyle: "short",
    }).format(new Date(iso));
  } catch {
    return iso;
  }
}

function testStatusBadgeVariant(
  status: string | null
): "success" | "danger" | "warning" | "secondary" {
  if (status === "ok") {
    return "success";
  }
  if (status === "blocked") {
    return "warning";
  }
  if (status === "error") {
    return "danger";
  }
  return "secondary";
}

function testStatusLabel(status: string | null): string {
  if (status === "ok") {
    return "Teste OK";
  }
  if (status === "blocked") {
    return "Bloqueado SSRF";
  }
  if (status === "error") {
    return "Falha no teste";
  }
  return "Não testada";
}

export default function SourcesPage() {
  const { mode } = useAuth();
  const isAdmin = mode === "admin";

  const [sources, setSources] = React.useState<DataSourceItem[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [pageError, setPageError] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);

  const [modalOpen, setModalOpen] = React.useState(false);
  const [form, setForm] = React.useState<SourceFormState>(createInitialFormState);
  const [formError, setFormError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);

  const [testingId, setTestingId] = React.useState<string | null>(null);
  const [uploadingId, setUploadingId] = React.useState<string | null>(null);
  const [deletingId, setDeletingId] = React.useState<string | null>(null);

  const [testResults, setTestResults] = React.useState<Record<string, SourceTestResult>>({});
  const [sourceErrors, setSourceErrors] = React.useState<Record<string, string>>({});

  const fileInputRefs = React.useRef<Record<string, HTMLInputElement | null>>({});

  const loadSources = React.useCallback(async () => {
    setLoading(true);
    setPageError(null);
    try {
      const response = await fetchSources();
      setSources(response.items);
    } catch (err) {
      setPageError(err instanceof Error ? err.message : "Erro ao carregar fontes de dados.");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void loadSources();
  }, [loadSources]);

  const openCreateModal = () => {
    setForm(createInitialFormState());
    setFormError(null);
    setModalOpen(true);
  };

  const openEditModal = (source: DataSourceItem) => {
    const config = source.config ?? {};
    const methodRaw = String(config.method ?? "GET").toUpperCase();
    const sourceType: SourceType =
      source.source_type === "rest"
        ? "rest"
        : source.source_type === "excel"
          ? "excel"
          : source.source_type === "postgres"
            ? "postgres"
            : "csv";
    const parsedHeaderRow = Number(config.header_row ?? 1);
    const parsedPgPort = Number(config.port ?? 5432);
    const parsedPgTimeout = Number(config.statement_timeout_ms ?? 15000);
    const parsedPgMaxRows = Number(config.max_rows ?? 50000);
    const sslmodeRaw = String(config.sslmode ?? "require").toLowerCase();
    const pgSslmode: "require" | "verify-ca" | "verify-full" =
      sslmodeRaw === "verify-ca"
        ? "verify-ca"
        : sslmodeRaw === "verify-full"
          ? "verify-full"
          : "require";
    const pgOrderDirection: "asc" | "desc" =
      String(config.order_direction ?? "asc").toLowerCase() === "desc" ? "desc" : "asc";
    const pgColumns = Array.isArray(config.columns)
      ? config.columns.map((col) => String(col)).join(", ")
      : "";

    setForm({
      mode: "edit",
      sourceId: source.id,
      name: source.name,
      sourceType,
      description: source.description ?? "",
      isActive: source.is_active,
      delimiter: String(config.delimiter ?? ","),
      encoding: String(config.encoding ?? "utf-8"),
      sheetName: typeof config.sheet_name === "string" ? config.sheet_name : "",
      headerRow:
        Number.isInteger(parsedHeaderRow) && parsedHeaderRow >= 1 ? parsedHeaderRow : 1,
      url: String(config.url ?? ""),
      method: methodRaw === "HEAD" ? "HEAD" : "GET",
      pgHost: String(config.host ?? ""),
      pgPort: [5432, 5433, 6432, 6543].includes(parsedPgPort) ? parsedPgPort : 5432,
      pgDatabase: String(config.database ?? ""),
      pgSchema: String(config.schema ?? "public"),
      pgTable: String(config.table ?? ""),
      pgColumns,
      pgOrderBy: typeof config.order_by === "string" ? config.order_by : "",
      pgOrderDirection,
      pgSslmode,
      pgStatementTimeoutMs:
        Number.isInteger(parsedPgTimeout) && parsedPgTimeout >= 1000 && parsedPgTimeout <= 30000
          ? parsedPgTimeout
          : 15000,
      pgMaxRows:
        Number.isInteger(parsedPgMaxRows) && parsedPgMaxRows >= 1 && parsedPgMaxRows <= 100000
          ? parsedPgMaxRows
          : 50000,
      pgUsername: "",
      pgPassword: "",
      credentials: [],
    });
    setFormError(null);
    setModalOpen(true);
  };

  const handleAddCredentialRow = () => {
    setForm((prev) => ({
      ...prev,
      credentials: [...prev.credentials, { key: "", value: "" }],
    }));
  };

  const handleCredentialChange = (index: number, field: "key" | "value", value: string) => {
    setForm((prev) => ({
      ...prev,
      credentials: prev.credentials.map((item, idx) =>
        idx === index ? { ...item, [field]: value } : item
      ),
    }));
  };

  const handleRemoveCredentialRow = (index: number) => {
    setForm((prev) => ({
      ...prev,
      credentials: prev.credentials.filter((_, idx) => idx !== index),
    }));
  };

  const handleSaveSource = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setFormError(null);
    setNotice(null);

    if (!form.name.trim()) {
      setFormError("Informe um nome para a fonte de dados.");
      return;
    }

    if (
      form.sourceType === "excel" &&
      (!Number.isInteger(form.headerRow) || form.headerRow < 1 || form.headerRow > 100)
    ) {
      setFormError("A linha de cabeçalho (header_row) deve ser um inteiro entre 1 e 100.");
      return;
    }

    if (form.sourceType === "rest" && !form.url.trim()) {
      setFormError("Informe a URL HTTPS do endpoint REST.");
      return;
    }

    const credentialsPayload: Record<string, string> = {};
    let config: Record<string, unknown>;

    if (form.sourceType === "postgres") {
      if (!form.pgHost.trim() || !form.pgDatabase.trim() || !form.pgTable.trim()) {
        setFormError("Informe host, database e tabela para a fonte PostgreSQL.");
        return;
      }
      if (![5432, 5433, 6432, 6543].includes(form.pgPort)) {
        setFormError("Porta PostgreSQL permitida: 5432, 5433, 6432 ou 6543.");
        return;
      }
      if (
        !Number.isInteger(form.pgStatementTimeoutMs) ||
        form.pgStatementTimeoutMs < 1000 ||
        form.pgStatementTimeoutMs > 30000
      ) {
        setFormError("Statement timeout deve ser um inteiro entre 1000 e 30000 ms.");
        return;
      }
      if (!Number.isInteger(form.pgMaxRows) || form.pgMaxRows < 1 || form.pgMaxRows > 100000) {
        setFormError("Limite de linhas (max_rows) deve ser um inteiro entre 1 e 100000.");
        return;
      }

      const pgUsername = form.pgUsername.trim();
      const pgPassword = form.pgPassword;
      if (form.mode === "create" && (!pgUsername || !pgPassword)) {
        setFormError("Usuário e senha PostgreSQL são obrigatórios na criação da fonte.");
        return;
      }
      if (form.mode === "edit" && Boolean(pgUsername) !== Boolean(pgPassword)) {
        setFormError(
          "Para rotacionar as credenciais PostgreSQL, preencha usuário e senha ou deixe ambos em branco."
        );
        return;
      }
      if (pgUsername && pgPassword) {
        credentialsPayload.username = pgUsername;
        credentialsPayload.password = pgPassword;
      }

      const parsedColumns = form.pgColumns
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean);

      config = {
        host: form.pgHost.trim(),
        port: form.pgPort,
        database: form.pgDatabase.trim(),
        schema: form.pgSchema.trim() || "public",
        table: form.pgTable.trim(),
        columns: parsedColumns.length > 0 ? parsedColumns : null,
        order_by: form.pgOrderBy.trim() || null,
        order_direction: form.pgOrderDirection,
        sslmode: form.pgSslmode,
        statement_timeout_ms: form.pgStatementTimeoutMs,
        max_rows: form.pgMaxRows,
      };
    } else {
      config =
        form.sourceType === "rest"
          ? {
              url: form.url.trim(),
              method: form.method,
            }
          : form.sourceType === "excel"
            ? {
                sheet_name: form.sheetName.trim() || null,
                header_row: form.headerRow,
              }
            : {
                delimiter: form.delimiter || ",",
                encoding: form.encoding || "utf-8",
              };

      for (const pair of form.credentials) {
        const k = pair.key.trim();
        const v = pair.value;
        if (k && v) {
          credentialsPayload[k] = v;
        }
      }
    }

    setSaving(true);
    try {
      if (form.mode === "create") {
        await createSource({
          name: form.name.trim(),
          source_type: form.sourceType,
          description: form.description.trim() || null,
          config,
          is_active: form.isActive,
          ...(Object.keys(credentialsPayload).length > 0
            ? { credentials: credentialsPayload }
            : {}),
        });
        setNotice(`Fonte "${form.name.trim()}" criada com sucesso.`);
      } else if (form.sourceId) {
        await updateSource(form.sourceId, {
          name: form.name.trim(),
          description: form.description.trim() || null,
          config,
          is_active: form.isActive,
          ...(Object.keys(credentialsPayload).length > 0
            ? { credentials: credentialsPayload }
            : {}),
        });
        setNotice(`Fonte "${form.name.trim()}" atualizada com sucesso.`);
      }
      setModalOpen(false);
      await loadSources();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Erro ao salvar fonte de dados.");
    } finally {
      setSaving(false);
    }
  };

  const handleUploadFile = async (source: DataSourceItem, file: File | null) => {
    if (!file) {
      return;
    }
    const isExcel = source.source_type === "excel";
    setNotice(null);
    setSourceErrors((prev) => {
      const next = { ...prev };
      delete next[source.id];
      return next;
    });

    if (file.size > MAX_UPLOAD_BYTES) {
      setSourceErrors((prev) => ({
        ...prev,
        [source.id]: `Arquivo "${file.name}" excede o limite máximo de 2 MB (${formatBytes(file.size)}).`,
      }));
      return;
    }

    setUploadingId(source.id);
    try {
      const uploaded = isExcel
        ? await uploadSourceExcel(source.id, file)
        : await uploadSourceCsv(source.id, file);
      setNotice(
        `${isExcel ? "Excel" : "CSV"} "${uploaded.filename}" (${formatBytes(uploaded.size_bytes)}, SHA-256 ${uploaded.sha256.slice(0, 12)}…) persistido no PostgreSQL.`
      );
      await loadSources();
    } catch (err) {
      setSourceErrors((prev) => ({
        ...prev,
        [source.id]:
          err instanceof Error
            ? err.message
            : isExcel
              ? "Falha ao enviar Excel."
              : "Falha ao enviar CSV.",
      }));
    } finally {
      setUploadingId(null);
      const input = fileInputRefs.current[source.id];
      if (input) {
        input.value = "";
      }
    }
  };

  const handleTestConnection = async (source: DataSourceItem) => {
    setTestingId(source.id);
    setNotice(null);
    setSourceErrors((prev) => {
      const next = { ...prev };
      delete next[source.id];
      return next;
    });
    try {
      const result = await testSourceConnection(source.id);
      setTestResults((prev) => ({ ...prev, [source.id]: result }));
      await loadSources();
    } catch (err) {
      setSourceErrors((prev) => ({
        ...prev,
        [source.id]: err instanceof Error ? err.message : "Falha ao testar conectividade da fonte.",
      }));
      await loadSources();
    } finally {
      setTestingId(null);
    }
  };

  const handleDeleteSource = async (source: DataSourceItem) => {
    if (source.is_demo_seed) {
      return;
    }
    const confirmed = window.confirm(
      `Excluir definitivamente a fonte "${source.name}"? Uploads CSV associados também serão removidos.`
    );
    if (!confirmed) {
      return;
    }

    setDeletingId(source.id);
    setNotice(null);
    setSourceErrors((prev) => {
      const next = { ...prev };
      delete next[source.id];
      return next;
    });
    try {
      await deleteSource(source.id);
      setNotice(`Fonte "${source.name}" removida com sucesso.`);
      await loadSources();
    } catch (err) {
      setSourceErrors((prev) => ({
        ...prev,
        [source.id]: err instanceof Error ? err.message : "Não foi possível excluir a fonte.",
      }));
    } finally {
      setDeletingId(null);
    }
  };

  const csvCount = sources.filter((s) => s.source_type === "csv").length;
  const excelCount = sources.filter((s) => s.source_type === "excel").length;
  const restCount = sources.filter((s) => s.source_type === "rest").length;
  const postgresCount = sources.filter((s) => s.source_type === "postgres").length;
  const encryptedCount = sources.filter((s) => s.has_credentials).length;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Fontes de Dados</h1>
          <p className="mt-1 text-sm text-slate-600">
            Conectores CSV e Excel (.xlsx) persistentes no PostgreSQL (limite 2 MB), REST e
            PostgreSQL Externo RO protegidos contra SSRF com credenciais criptografadas em repouso
            (AES-256-GCM).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => void loadSources()} disabled={loading}>
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            Atualizar
          </Button>
          {isAdmin ? (
            <Button size="sm" onClick={openCreateModal}>
              <Plus className="h-4 w-4" />
              Nova Fonte
            </Button>
          ) : (
            <Link
              href="/login"
              className="inline-flex h-8 items-center gap-1.5 rounded-md bg-slate-900 px-3 text-xs font-medium text-white hover:bg-slate-800"
            >
              <LogIn className="h-3.5 w-3.5" />
              Login Admin para Editar
            </Link>
          )}
        </div>
      </div>

      {/* Demo Read-only Notice */}
      {!isAdmin && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50/80 px-4 py-3 text-xs text-amber-950">
          <div className="flex items-center gap-2.5">
            <Lock className="h-4 w-4 shrink-0 text-amber-700" />
            <span>
              <strong>Modo Demo (Somente Leitura):</strong> você pode inspecionar todas as fontes,
              metadados de CSV e chaves cifradas. Para criar/editar fontes, enviar CSVs ou testar
              conexões, autentique-se como Administrador.
            </span>
          </div>
          <Link
            href="/login"
            className="inline-flex items-center gap-1 rounded-md border border-amber-300 bg-white px-2.5 py-1 font-medium text-amber-900 hover:bg-amber-100"
          >
            <LogIn className="h-3.5 w-3.5" />
            Entrar como Admin
          </Link>
        </div>
      )}

      {/* Summary KPIs */}
      <div className="grid gap-4 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-6">
        <Card>
          <CardContent className="flex items-center justify-between p-4">
            <div>
              <p className="text-xs font-medium text-slate-500">Total de Fontes</p>
              <p className="mt-1 text-2xl font-bold text-slate-900">{sources.length}</p>
            </div>
            <Database className="h-5 w-5 text-slate-400" />
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex items-center justify-between p-4">
            <div>
              <p className="text-xs font-medium text-slate-500">Conectores CSV</p>
              <p className="mt-1 text-2xl font-bold text-slate-900">{csvCount}</p>
            </div>
            <FileSpreadsheet className="h-5 w-5 text-emerald-600" />
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex items-center justify-between p-4">
            <div>
              <p className="text-xs font-medium text-slate-500">Conectores Excel</p>
              <p className="mt-1 text-2xl font-bold text-slate-900">{excelCount}</p>
            </div>
            <FileSpreadsheet className="h-5 w-5 text-teal-600" />
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex items-center justify-between p-4">
            <div>
              <p className="text-xs font-medium text-slate-500">Conectores REST</p>
              <p className="mt-1 text-2xl font-bold text-slate-900">{restCount}</p>
            </div>
            <Globe className="h-5 w-5 text-sky-600" />
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex items-center justify-between p-4">
            <div>
              <p className="text-xs font-medium text-slate-500">Conectores PostgreSQL</p>
              <p className="mt-1 text-2xl font-bold text-slate-900">{postgresCount}</p>
            </div>
            <Database className="h-5 w-5 text-violet-600" />
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex items-center justify-between p-4">
            <div>
              <p className="text-xs font-medium text-slate-500">Com AES-256-GCM</p>
              <p className="mt-1 text-2xl font-bold text-slate-900">{encryptedCount}</p>
            </div>
            <ShieldCheck className="h-5 w-5 text-indigo-600" />
          </CardContent>
        </Card>
      </div>

      {/* Global Alerts */}
      {pageError && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          {pageError}
        </div>
      )}
      {notice && (
        <div className="flex items-center justify-between rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 text-emerald-700" />
            <span>{notice}</span>
          </div>
          <button
            type="button"
            onClick={() => setNotice(null)}
            className="text-emerald-700 hover:text-emerald-900"
            aria-label="Fechar aviso"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* Sources List */}
      {loading ? (
        <div className="grid gap-4 lg:grid-cols-2">
          {[1, 2, 3].map((idx) => (
            <div key={idx} className="h-64 animate-pulse rounded-xl bg-slate-200/70" />
          ))}
        </div>
      ) : sources.length === 0 ? (
        <Card>
          <CardContent className="p-10 text-center text-sm text-slate-500">
            Nenhuma fonte cadastrada. Faça login como Admin ou execute o seed demo.
          </CardContent>
        </Card>
      ) : (
        <div className="grid gap-4 lg:grid-cols-2">
          {sources.map((source) => {
            const isCsv = source.source_type === "csv";
            const isExcel = source.source_type === "excel";
            const isFileSource = isCsv || isExcel;
            const isRest = source.source_type === "rest";
            const isPostgres = source.source_type === "postgres";
            const restUrl = typeof source.config?.url === "string" ? source.config.url : null;
            const pgHost = typeof source.config?.host === "string" ? source.config.host : "";
            const pgPort = Number(source.config?.port ?? 5432);
            const pgDb = typeof source.config?.database === "string" ? source.config.database : "";
            const pgSchema = typeof source.config?.schema === "string" ? source.config.schema : "public";
            const pgTable = typeof source.config?.table === "string" ? source.config.table : "";
            const pgSsl = typeof source.config?.sslmode === "string" ? source.config.sslmode : "require";
            const pgMaxRows = Number(source.config?.max_rows ?? 50000);
            const pgCols = Array.isArray(source.config?.columns) ? source.config.columns : null;
            const pgOrderBy =
              typeof source.config?.order_by === "string" && source.config.order_by.trim()
                ? `${source.config.order_by} ${String(source.config?.order_direction ?? "asc").toUpperCase()}`
                : null;
            const testResult = testResults[source.id];
            const sourceErr = sourceErrors[source.id];

            return (
              <Card key={source.id} className="flex flex-col justify-between">
                <CardHeader className="pb-3">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="flex items-center gap-2.5">
                      <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-slate-100 text-slate-700">
                        {isCsv ? (
                          <FileSpreadsheet className="h-5 w-5 text-emerald-700" />
                        ) : isExcel ? (
                          <FileSpreadsheet className="h-5 w-5 text-teal-700" />
                        ) : isPostgres ? (
                          <Database className="h-5 w-5 text-violet-700" />
                        ) : (
                          <Globe className="h-5 w-5 text-sky-700" />
                        )}
                      </div>
                      <div>
                        <CardTitle className="text-base">{source.name}</CardTitle>
                        <p className="mt-0.5 font-mono text-[11px] text-slate-500">{source.slug}</p>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={isRest || isPostgres ? "info" : "success"}>
                        {isPostgres ? "POSTGRES RO" : source.source_type.toUpperCase()}
                      </Badge>
                      {source.is_demo_seed && <Badge variant="warning">Demo Seed</Badge>}
                      <Badge variant={source.is_active ? "outline" : "secondary"}>
                        {source.is_active ? "Ativa" : "Inativa"}
                      </Badge>
                      <Badge variant={testStatusBadgeVariant(source.last_test_status)}>
                        {testStatusLabel(source.last_test_status)}
                      </Badge>
                    </div>
                  </div>
                  {source.description && (
                    <CardDescription className="pt-2">{source.description}</CardDescription>
                  )}
                </CardHeader>

                <CardContent className="space-y-4 text-xs">
                  {/* Connector details */}
                  <div className="space-y-2 rounded-lg border border-slate-100 bg-slate-50/70 p-3">
                    {isRest && (
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-medium text-slate-500">Endpoint REST</span>
                        <code className="max-w-full truncate rounded bg-white px-2 py-0.5 text-[11px] text-slate-800 ring-1 ring-slate-200">
                          {String(source.config?.method ?? "GET").toUpperCase()}{" "}
                          {restUrl ?? "Não configurado"}
                        </code>
                      </div>
                    )}

                    {isCsv && (
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-slate-500">Parâmetros CSV</span>
                        <span className="font-mono text-slate-800">
                          delimitador=&quot;{String(source.config?.delimiter ?? ",")}&quot; ·{" "}
                          {String(source.config?.encoding ?? "utf-8")}
                        </span>
                      </div>
                    )}

                    {isExcel && (
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-slate-500">Parâmetros Excel</span>
                        <span className="font-mono text-slate-800">
                          aba=
                          {typeof source.config?.sheet_name === "string" &&
                          source.config.sheet_name.trim()
                            ? `"${source.config.sheet_name}"`
                            : "(primeira aba)"}{" "}
                          · cabeçalho linha {String(source.config?.header_row ?? 1)}
                        </span>
                      </div>
                    )}

                    {isPostgres && (
                      <div className="space-y-1.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-medium text-slate-500">PostgreSQL RO</span>
                          <code className="max-w-full truncate rounded bg-white px-2 py-0.5 text-[11px] text-slate-800 ring-1 ring-slate-200">
                            {pgHost}:{pgPort}/{pgDb}
                          </code>
                        </div>
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-medium text-slate-500">Tabela &amp; Política</span>
                          <span className="font-mono text-slate-800">
                            {pgSchema}.{pgTable} · ssl={pgSsl} · máx {pgMaxRows} linhas
                            {pgCols ? ` · ${pgCols.length} cols` : ""}
                            {pgOrderBy ? ` · order=${pgOrderBy}` : ""}
                          </span>
                        </div>
                      </div>
                    )}

                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-slate-500">Último teste</span>
                      <span className="text-slate-700">{formatDateTime(source.last_tested_at)}</span>
                    </div>

                    {/* AES-256-GCM Credentials Metadata */}
                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200/70 pt-2">
                      <span className="flex items-center gap-1 font-medium text-slate-600">
                        <KeyRound className="h-3.5 w-3.5 text-indigo-600" />
                        Credenciais
                      </span>
                      {source.has_credentials ? (
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge variant="info" className="text-[10px]">
                            AES-256-GCM
                            {source.credentials_key_version
                              ? ` v${source.credentials_key_version}`
                              : ""}
                          </Badge>
                          {source.credential_keys.map((keyName) => (
                            <code
                              key={keyName}
                              className="rounded bg-indigo-50 px-1.5 py-0.5 font-mono text-[10px] text-indigo-800"
                            >
                              {keyName}
                            </code>
                          ))}
                        </div>
                      ) : (
                        <span className="text-slate-400">Nenhuma credencial armazenada</span>
                      )}
                    </div>
                  </div>

                  {/* Active CSV / Excel Upload Box */}
                  {isFileSource && (
                    <div className="rounded-lg border border-emerald-200/70 bg-emerald-50/40 p-3">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-emerald-950">
                          {isExcel ? "Excel (.xlsx) Ativo no PostgreSQL" : "CSV Ativo no PostgreSQL"}
                        </span>
                        <span className="text-[11px] text-emerald-700">
                          {isExcel ? "Limite 2 MB · OOXML (.xlsx)" : "Limite 2 MB · UTF-8"}
                        </span>
                      </div>
                      {source.active_csv_upload ? (
                        <div className="mt-2 grid gap-1 text-[11px] text-slate-700 sm:grid-cols-2">
                          <div>
                            <span className="text-slate-500">Arquivo: </span>
                            <strong className="text-slate-900">
                              {source.active_csv_upload.filename}
                            </strong>
                          </div>
                          <div>
                            <span className="text-slate-500">Tamanho: </span>
                            <strong>{formatBytes(source.active_csv_upload.size_bytes)}</strong> (
                            {source.active_csv_upload.row_count} linhas)
                          </div>
                          <div className="sm:col-span-2">
                            <span className="text-slate-500">SHA-256: </span>
                            <code className="rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-slate-800 ring-1 ring-emerald-200">
                              {source.active_csv_upload.sha256.slice(0, 16)}…
                            </code>
                            <span className="ml-2 text-slate-500">
                              enviado em {formatDateTime(source.active_csv_upload.uploaded_at)}
                            </span>
                          </div>
                        </div>
                      ) : (
                        <p className="mt-1.5 text-[11px] text-slate-500">
                          {isExcel
                            ? 'Nenhum arquivo Excel enviado ainda. Utilize "Upload Excel" no Modo Admin.'
                            : 'Nenhum arquivo CSV enviado ainda. Utilize "Upload CSV" no Modo Admin.'}
                        </p>
                      )}
                    </div>
                  )}

                  {/* Per-source inline error */}
                  {sourceErr && (
                    <div className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 p-2.5 text-rose-800">
                      <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
                      <span>{sourceErr}</span>
                    </div>
                  )}

                  {/* Per-source inline test diagnostics */}
                  {testResult && (
                    <div className="rounded-lg border border-sky-200 bg-sky-50/70 p-3 text-slate-800">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-sky-950">{testResult.message}</span>
                        <span className="font-mono text-[11px] text-sky-800">
                          {testResult.latency_ms} ms
                          {testResult.http_status ? ` · HTTP ${testResult.http_status}` : ""}
                        </span>
                      </div>
                      {testResult.schema_name && testResult.table_name && (
                        <p className="mt-1.5 text-[11px] text-slate-600">
                          Alvo inspecionado:{" "}
                          <code className="rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-violet-900 ring-1 ring-violet-200">
                            {testResult.schema_name}.{testResult.table_name}
                          </code>
                        </p>
                      )}
                      {testResult.sheet_names && testResult.sheet_names.length > 0 && (
                        <div className="mt-2">
                          <p className="text-[11px] text-slate-600">
                            Abas detectadas ({testResult.sheet_names.length})
                            {testResult.active_sheet ? ` · Ativa: ${testResult.active_sheet}` : ""}
                          </p>
                          <div className="mt-1 flex flex-wrap gap-1">
                            {testResult.sheet_names.map((sheet) => (
                              <code
                                key={sheet}
                                className={`rounded px-1.5 py-0.5 font-mono text-[10px] ring-1 ${
                                  sheet === testResult.active_sheet
                                    ? "bg-teal-100 font-semibold text-teal-900 ring-teal-300"
                                    : "bg-white text-slate-700 ring-sky-200"
                                }`}
                              >
                                {sheet}
                              </code>
                            ))}
                          </div>
                        </div>
                      )}
                      {testResult.columns.length > 0 && (
                        <div className="mt-2">
                          <p className="text-[11px] text-slate-600">
                            Colunas detectadas ({testResult.columns.length}) · Amostra:{" "}
                            {testResult.sample_row_count} linhas
                          </p>
                          <div className="mt-1 flex flex-wrap gap-1">
                            {testResult.columns.map((col) => (
                              <code
                                key={col}
                                className="rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-slate-800 ring-1 ring-sky-200"
                              >
                                {col}
                              </code>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  )}

                  {/* Action Controls */}
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={!isAdmin || testingId === source.id}
                        title={
                          isAdmin
                            ? "Executar teste leve de conectividade e schema"
                            : "Disponível apenas no Modo Admin"
                        }
                        onClick={() => void handleTestConnection(source)}
                      >
                        <Play className="h-3.5 w-3.5" />
                        {testingId === source.id ? "Testando..." : "Testar Conexão"}
                      </Button>

                      {isFileSource && (
                        <>
                          <input
                            ref={(el) => {
                              fileInputRefs.current[source.id] = el;
                            }}
                            type="file"
                            accept={
                              isExcel
                                ? ".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                                : ".csv,text/csv"
                            }
                            className="hidden"
                            onChange={(e) =>
                              void handleUploadFile(source, e.target.files?.[0] ?? null)
                            }
                          />
                          <Button
                            size="sm"
                            variant="secondary"
                            disabled={!isAdmin || uploadingId === source.id}
                            title={
                              isAdmin
                                ? isExcel
                                  ? "Enviar novo arquivo Excel .xlsx (máx. 2 MB)"
                                  : "Enviar novo arquivo CSV (máx. 2 MB)"
                                : "Disponível apenas no Modo Admin"
                            }
                            onClick={() => fileInputRefs.current[source.id]?.click()}
                          >
                            <Upload className="h-3.5 w-3.5" />
                            {uploadingId === source.id
                              ? "Enviando..."
                              : isExcel
                                ? "Upload Excel (≤ 2 MB)"
                                : "Upload CSV (≤ 2 MB)"}
                          </Button>
                        </>
                      )}
                    </div>

                    <div className="flex items-center gap-1.5">
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={!isAdmin}
                        title={isAdmin ? "Editar fonte" : "Disponível apenas no Modo Admin"}
                        onClick={() => openEditModal(source)}
                      >
                        <Pencil className="h-3.5 w-3.5" />
                        Editar
                      </Button>

                      <Button
                        size="sm"
                        variant="ghost"
                        className="text-rose-700 hover:bg-rose-50 hover:text-rose-800"
                        disabled={!isAdmin || source.is_demo_seed || deletingId === source.id}
                        title={
                          source.is_demo_seed
                            ? "Fontes Demo Seed são protegidas contra exclusão (403)"
                            : !isAdmin
                              ? "Disponível apenas no Modo Admin"
                              : "Excluir fonte customizada"
                        }
                        onClick={() => void handleDeleteSource(source)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        {source.is_demo_seed
                          ? "Protegida"
                          : deletingId === source.id
                            ? "Excluindo..."
                            : "Excluir"}
                      </Button>
                    </div>
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}

      {/* Create / Edit Modal (Admin-only) */}
      {modalOpen && isAdmin && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
          <div className="max-h-[90vh] w-full max-w-xl overflow-y-auto rounded-xl border border-slate-200 bg-white shadow-xl">
            <div className="flex items-center justify-between border-b border-slate-100 px-5 py-4">
              <div>
                <h2 className="text-lg font-semibold text-slate-900">
                  {form.mode === "create" ? "Nova Fonte de Dados" : "Editar Fonte de Dados"}
                </h2>
                <p className="text-xs text-slate-500">
                  Credenciais são cifradas com AES-256-GCM (AAD vinculado ao ID da fonte) e nunca
                  reexibidas.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                aria-label="Fechar modal"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <form onSubmit={(e) => void handleSaveSource(e)} className="space-y-4 p-5 text-sm">
              {formError && (
                <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
                  {formError}
                </div>
              )}

              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-slate-700" htmlFor="source-name">
                    Nome da Fonte *
                  </label>
                  <input
                    id="source-name"
                    type="text"
                    required
                    value={form.name}
                    onChange={(e) => setForm((prev) => ({ ...prev, name: e.target.value }))}
                    placeholder="Ex.: Orders Partner API"
                    className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:border-slate-900 focus:outline-none"
                  />
                </div>

                <div className="space-y-1.5">
                  <label className="text-xs font-medium text-slate-700" htmlFor="source-type">
                    Tipo de Conector *
                  </label>
                  <select
                    id="source-type"
                    disabled={form.mode === "edit"}
                    value={form.sourceType}
                    onChange={(e) => {
                      const nextType: SourceType =
                        e.target.value === "rest"
                          ? "rest"
                          : e.target.value === "excel"
                            ? "excel"
                            : e.target.value === "postgres"
                              ? "postgres"
                              : "csv";
                      setForm((prev) => ({ ...prev, sourceType: nextType }));
                    }}
                    className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-100"
                  >
                    <option value="csv">CSV (Upload persistido no PostgreSQL)</option>
                    <option value="excel">Excel .xlsx (Upload seguro no PostgreSQL)</option>
                    <option value="rest">REST API (Anti-SSRF + HTTPS)</option>
                    <option value="postgres">PostgreSQL Externo RO (Anti-SSRF + TLS)</option>
                  </select>
                </div>
              </div>

              <div className="space-y-1.5">
                <label className="text-xs font-medium text-slate-700" htmlFor="source-desc">
                  Descrição
                </label>
                <textarea
                  id="source-desc"
                  rows={2}
                  value={form.description}
                  onChange={(e) => setForm((prev) => ({ ...prev, description: e.target.value }))}
                  placeholder="Contexto operacional e origem dos dados..."
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:border-slate-900 focus:outline-none"
                />
              </div>

              {form.sourceType === "csv" ? (
                <div className="grid gap-4 rounded-lg border border-slate-200 bg-slate-50/70 p-3.5 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <label className="text-xs font-medium text-slate-700" htmlFor="csv-delim">
                      Delimitador
                    </label>
                    <select
                      id="csv-delim"
                      value={form.delimiter}
                      onChange={(e) => setForm((prev) => ({ ...prev, delimiter: e.target.value }))}
                      className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm"
                    >
                      <option value=",">Vírgula (,)</option>
                      <option value=";">Ponto e vírgula (;)</option>
                      <option value="\t">Tabulação (\t)</option>
                    </select>
                  </div>
                  <div className="space-y-1.5">
                    <label className="text-xs font-medium text-slate-700" htmlFor="csv-enc">
                      Encoding
                    </label>
                    <input
                      id="csv-enc"
                      type="text"
                      value={form.encoding}
                      onChange={(e) => setForm((prev) => ({ ...prev, encoding: e.target.value }))}
                      className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm"
                    />
                  </div>
                </div>
              ) : form.sourceType === "excel" ? (
                <div className="space-y-3 rounded-lg border border-teal-200/80 bg-teal-50/40 p-3.5">
                  <div className="grid gap-4 sm:grid-cols-2">
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="excel-sheet">
                        Nome da Aba (opcional)
                      </label>
                      <input
                        id="excel-sheet"
                        type="text"
                        maxLength={128}
                        value={form.sheetName}
                        onChange={(e) =>
                          setForm((prev) => ({ ...prev, sheetName: e.target.value }))
                        }
                        placeholder="Ex.: Orders (vazio = primeira aba)"
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="excel-header">
                        Linha do Cabeçalho (1–100)
                      </label>
                      <input
                        id="excel-header"
                        type="number"
                        min={1}
                        max={100}
                        value={form.headerRow === 0 ? "" : form.headerRow}
                        onChange={(e) => {
                          const parsed = Number.parseInt(e.target.value, 10);
                          setForm((prev) => ({
                            ...prev,
                            headerRow: Number.isNaN(parsed) ? 0 : parsed,
                          }));
                        }}
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm"
                      />
                    </div>
                  </div>
                  <p className="text-[11px] text-teal-900">
                    Suporte estrito a .xlsx OOXML (máx. 2 MB), com verificação anti-zip-bomb,
                    anti-XXE e bloqueio de path traversal.
                  </p>
                </div>
              ) : form.sourceType === "postgres" ? (
                <div className="space-y-3 rounded-lg border border-violet-200/80 bg-violet-50/40 p-3.5">
                  <div className="grid gap-3 sm:grid-cols-3">
                    <div className="space-y-1.5 sm:col-span-2">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-host">
                        Host *
                      </label>
                      <input
                        id="pg-host"
                        type="text"
                        required
                        value={form.pgHost}
                        onChange={(e) => setForm((prev) => ({ ...prev, pgHost: e.target.value }))}
                        placeholder="db.external.example"
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-port">
                        Porta *
                      </label>
                      <select
                        id="pg-port"
                        value={form.pgPort}
                        onChange={(e) =>
                          setForm((prev) => ({ ...prev, pgPort: Number(e.target.value) || 5432 }))
                        }
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs"
                      >
                        <option value={5432}>5432</option>
                        <option value={5433}>5433</option>
                        <option value={6432}>6432</option>
                        <option value={6543}>6543</option>
                      </select>
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-3">
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-db">
                        Database *
                      </label>
                      <input
                        id="pg-db"
                        type="text"
                        required
                        value={form.pgDatabase}
                        onChange={(e) =>
                          setForm((prev) => ({ ...prev, pgDatabase: e.target.value }))
                        }
                        placeholder="analytics"
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-schema">
                        Schema *
                      </label>
                      <input
                        id="pg-schema"
                        type="text"
                        required
                        value={form.pgSchema}
                        onChange={(e) => setForm((prev) => ({ ...prev, pgSchema: e.target.value }))}
                        placeholder="public"
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-table">
                        Tabela *
                      </label>
                      <input
                        id="pg-table"
                        type="text"
                        required
                        value={form.pgTable}
                        onChange={(e) => setForm((prev) => ({ ...prev, pgTable: e.target.value }))}
                        placeholder="orders"
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs"
                      />
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-3">
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-cols">
                        Colunas (opcional)
                      </label>
                      <input
                        id="pg-cols"
                        type="text"
                        value={form.pgColumns}
                        onChange={(e) => setForm((prev) => ({ ...prev, pgColumns: e.target.value }))}
                        placeholder="id, name, amount"
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-order-by">
                        Ordenar por (opcional)
                      </label>
                      <input
                        id="pg-order-by"
                        type="text"
                        value={form.pgOrderBy}
                        onChange={(e) => setForm((prev) => ({ ...prev, pgOrderBy: e.target.value }))}
                        placeholder="created_at"
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-order-dir">
                        Direção
                      </label>
                      <select
                        id="pg-order-dir"
                        value={form.pgOrderDirection}
                        onChange={(e) =>
                          setForm((prev) => ({
                            ...prev,
                            pgOrderDirection: e.target.value === "desc" ? "desc" : "asc",
                          }))
                        }
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-xs"
                      >
                        <option value="asc">ASC</option>
                        <option value="desc">DESC</option>
                      </select>
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-3">
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-sslmode">
                        SSL Mode
                      </label>
                      <select
                        id="pg-sslmode"
                        value={form.pgSslmode}
                        onChange={(e) => {
                          const v = e.target.value;
                          setForm((prev) => ({
                            ...prev,
                            pgSslmode:
                              v === "verify-ca"
                                ? "verify-ca"
                                : v === "verify-full"
                                  ? "verify-full"
                                  : "require",
                          }));
                        }}
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs"
                      >
                        <option value="require">require</option>
                        <option value="verify-ca">verify-ca</option>
                        <option value="verify-full">verify-full</option>
                      </select>
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-timeout">
                        Statement Timeout (ms)
                      </label>
                      <input
                        id="pg-timeout"
                        type="number"
                        min={1000}
                        max={30000}
                        value={form.pgStatementTimeoutMs === 0 ? "" : form.pgStatementTimeoutMs}
                        onChange={(e) => {
                          const parsed = Number.parseInt(e.target.value, 10);
                          setForm((prev) => ({
                            ...prev,
                            pgStatementTimeoutMs: Number.isNaN(parsed) ? 0 : parsed,
                          }));
                        }}
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-max-rows">
                        Máx. Linhas (1–100000)
                      </label>
                      <input
                        id="pg-max-rows"
                        type="number"
                        min={1}
                        max={100000}
                        value={form.pgMaxRows === 0 ? "" : form.pgMaxRows}
                        onChange={(e) => {
                          const parsed = Number.parseInt(e.target.value, 10);
                          setForm((prev) => ({
                            ...prev,
                            pgMaxRows: Number.isNaN(parsed) ? 0 : parsed,
                          }));
                        }}
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs"
                      />
                    </div>
                  </div>

                  <p className="text-[11px] text-violet-900">
                    Modo estritamente somente leitura (`SET TRANSACTION READ ONLY`), sem SQL livre,
                    TLS obrigatório, portas restritas e proteção anti-SSRF + auto-conexão.
                  </p>
                </div>
              ) : (
                <div className="space-y-3 rounded-lg border border-sky-200/80 bg-sky-50/40 p-3.5">
                  <div className="grid gap-3 sm:grid-cols-4">
                    <div className="space-y-1.5 sm:col-span-3">
                      <label className="text-xs font-medium text-slate-700" htmlFor="rest-url">
                        URL HTTPS *
                      </label>
                      <input
                        id="rest-url"
                        type="url"
                        required
                        value={form.url}
                        onChange={(e) => setForm((prev) => ({ ...prev, url: e.target.value }))}
                        placeholder="https://api.example.com/v1/orders"
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 font-mono text-xs focus:border-slate-900 focus:outline-none"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="rest-method">
                        Método
                      </label>
                      <select
                        id="rest-method"
                        value={form.method}
                        onChange={(e) =>
                          setForm((prev) => ({
                            ...prev,
                            method: e.target.value === "HEAD" ? "HEAD" : "GET",
                          }))
                        }
                        className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-xs"
                      >
                        <option value="GET">GET</option>
                        <option value="HEAD">HEAD</option>
                      </select>
                    </div>
                  </div>
                  <p className="text-[11px] text-sky-900">
                    Proteção anti-SSRF ativa: apenas HTTPS público (porta 443), sem credenciais na
                    URL, IPs privados/loopback/metadata bloqueados, máx. 3 redirects e limite de
                    streaming de 5 MB.
                  </p>
                </div>
              )}

              {/* Write-only Credentials Editor */}
              {form.sourceType === "postgres" ? (
                <div className="space-y-2.5 rounded-lg border border-indigo-200/80 bg-indigo-50/30 p-3.5">
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-indigo-950">
                    <KeyRound className="h-3.5 w-3.5 text-indigo-700" />
                    Credenciais PostgreSQL Write-Only (AES-256-GCM)
                  </div>
                  <p className="text-[11px] text-slate-600">
                    {form.mode === "edit"
                      ? "Deixe usuário e senha em branco para manter as credenciais cifradas atuais ou preencha ambos para rotacionar."
                      : "Obrigatório. Enviado exclusivamente em credentials (nunca em config) e cifrado com AES-256-GCM."}
                  </p>
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-user">
                        Usuário {form.mode === "create" ? "*" : "(opcional)"}
                      </label>
                      <input
                        id="pg-user"
                        type="text"
                        autoComplete="off"
                        required={form.mode === "create"}
                        value={form.pgUsername}
                        onChange={(e) =>
                          setForm((prev) => ({ ...prev, pgUsername: e.target.value }))
                        }
                        placeholder="ro_reader"
                        className="w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs"
                      />
                    </div>
                    <div className="space-y-1.5">
                      <label className="text-xs font-medium text-slate-700" htmlFor="pg-pass">
                        Senha {form.mode === "create" ? "*" : "(opcional)"}
                      </label>
                      <input
                        id="pg-pass"
                        type="password"
                        autoComplete="new-password"
                        required={form.mode === "create"}
                        value={form.pgPassword}
                        onChange={(e) =>
                          setForm((prev) => ({ ...prev, pgPassword: e.target.value }))
                        }
                        placeholder="Senha write-only"
                        className="w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs"
                      />
                    </div>
                  </div>
                </div>
              ) : (
                <div className="space-y-2.5 rounded-lg border border-indigo-200/80 bg-indigo-50/30 p-3.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-indigo-950">
                      <KeyRound className="h-3.5 w-3.5 text-indigo-700" />
                      Credenciais Write-Only (AES-256-GCM)
                    </div>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={handleAddCredentialRow}
                    >
                      <Plus className="h-3 w-3" />
                      Adicionar Chave
                    </Button>
                  </div>
                  <p className="text-[11px] text-slate-600">
                    {form.mode === "edit"
                      ? "Por segurança, valores existentes nunca são reexibidos. Deixe vazio para manter as credenciais atuais ou adicione novas chaves para substituir e recriptografar."
                      : "Opcional. Exemplos de chaves: api_key, bearer_token, authorization."}
                  </p>

                  {form.credentials.map((pair, idx) => (
                    <div key={idx} className="grid grid-cols-11 gap-2">
                      <input
                        type="text"
                        value={pair.key}
                        onChange={(e) => handleCredentialChange(idx, "key", e.target.value)}
                        placeholder="api_key"
                        className="col-span-4 rounded-md border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs"
                      />
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={pair.value}
                        onChange={(e) => handleCredentialChange(idx, "value", e.target.value)}
                        placeholder="Valor secreto (write-only)"
                        className="col-span-6 rounded-md border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs"
                      />
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => handleRemoveCredentialRow(idx)}
                        aria-label="Remover credencial"
                      >
                        <X className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  ))}
                </div>
              )}

              <label className="flex items-center gap-2 text-xs font-medium text-slate-700">
                <input
                  type="checkbox"
                  checked={form.isActive}
                  onChange={(e) => setForm((prev) => ({ ...prev, isActive: e.target.checked }))}
                  className="h-4 w-4 rounded border-slate-300"
                />
                Fonte ativa para uso em pipelines
              </label>

              <div className="flex items-center justify-end gap-2 border-t border-slate-100 pt-4">
                <Button type="button" variant="outline" onClick={() => setModalOpen(false)}>
                  Cancelar
                </Button>
                <Button type="submit" disabled={saving}>
                  {saving
                    ? "Salvando..."
                    : form.mode === "create"
                      ? "Criar Fonte"
                      : "Salvar Alterações"}
                </Button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
