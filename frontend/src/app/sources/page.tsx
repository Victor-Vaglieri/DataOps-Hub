import { Database, FileSpreadsheet, Globe } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export default function SourcesPage() {
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Fontes de Dados</h1>
          <p className="mt-1 text-sm text-slate-600">
            Cadastro de conectores CSV e REST API com credenciais cifradas e validação SSRF.
          </p>
        </div>
        <Badge variant="info">Previsto no Slice 2</Badge>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <div className="flex items-center gap-2">
              <FileSpreadsheet className="h-5 w-5 text-slate-700" />
              <CardTitle>Upload CSV Gerenciado</CardTitle>
            </div>
            <CardDescription>
              Tabela <code>source_csv_uploads</code> já criada na migração 0001.
            </CardDescription>
          </CardHeader>
          <CardContent className="text-sm text-slate-600">
            No Slice 2, administradores poderão fazer upload de arquivos CSV (como{" "}
            <code>examples/orders_valid.csv</code> e <code>examples/orders_with_errors.csv</code>)
            com hash SHA-256, limite de tamanho e preview de schema.
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <div className="flex items-center gap-2">
              <Globe className="h-5 w-5 text-slate-700" />
              <CardTitle>Conector REST API Seguro</CardTitle>
            </div>
            <CardDescription>
              Credenciais cifradas em <code>data_sources.encrypted_credentials</code>.
            </CardDescription>
          </CardHeader>
          <CardContent className="text-sm text-slate-600">
            No Slice 2, o conector REST incluirá bloqueio de endereços internos (proteção SSRF),
            teste de conectividade e mascaramento completo de segredos nos logs JSON.
          </CardContent>
        </Card>
      </div>

      <Card className="bg-slate-50/70">
        <CardContent className="flex items-center gap-3 p-5 text-sm text-slate-700">
          <Database className="h-5 w-5 shrink-0 text-slate-500" />
          <span>
            As 3 fontes demo (<code>orders-csv-source</code>, <code>customers-rest-source</code> e{" "}
            <code>payments-ledger-source</code>) já estão semeadas no banco e vinculadas aos
            pipelines exibidos no menu Pipelines.
          </span>
        </CardContent>
      </Card>
    </div>
  );
}
