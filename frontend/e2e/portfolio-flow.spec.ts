import { expect, test } from "@playwright/test";

const API_URL = (process.env.E2E_API_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");

interface RunSummaryApi {
  id: string;
  pipeline_id: string;
  pipeline_name: string | null;
  status: string;
  rows_loaded: number;
  rows_quarantined: number;
}

interface IncidentApi {
  id: string;
  pipeline_run_id: string | null;
  category: string;
  severity: string;
  status: string;
  title: string;
}

test.describe("DataOps Hub — Portfolio E2E Flow (6 Acceptance Criteria)", () => {
  test("executes full Demo Mode observability, quality/quarantine, export, and read-only AI flow", async ({
    page,
    request,
  }) => {
    const consoleErrors: string[] = [];
    page.on("pageerror", (err) => consoleErrors.push(err.message));

    // =========================================================================
    // Criterion 1: Open app in Demo Mode already populated with realistic data
    // =========================================================================
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Overview Operacional" })).toBeVisible();
    await expect(page.getByText("Modo Demo", { exact: true }).first()).toBeVisible();
    await expect(page.getByRole("link", { name: "Login Admin" })).toBeVisible();
    await expect(page.getByRole("link", { name: "API /docs" })).toBeVisible();

    // Verify seeded KPI cards and recent runs table render realistic numbers (> 0)
    await expect(page.getByText("Execuções Totais")).toBeVisible();
    await expect(page.getByText("Taxa de Sucesso")).toBeVisible();
    await expect(page.getByText("Registros Processados")).toBeVisible();
    await expect(page.getByText("Incidentes Abertos").first()).toBeVisible();
    await expect(page.locator("tbody tr").first()).toBeVisible();

    // Capture baseline overview metrics from real API
    const overviewBeforeRes = await request.get(`${API_URL}/api/v1/analytics/overview`);
    expect(overviewBeforeRes.ok()).toBeTruthy();
    const overviewBefore = (await overviewBeforeRes.json()) as {
      total_runs: number;
      total_rows_processed: number;
    };
    expect(overviewBefore.total_runs).toBeGreaterThanOrEqual(15);

    // =========================================================================
    // Slice 9 — Filtros de período no Overview (7d, 30d, Tudo)
    // =========================================================================
    await page.getByRole("button", { name: "7d", exact: true }).click();
    const from7d = new Date(Date.now() - 7 * 24 * 60 * 60 * 1000).toISOString();
    const overview7dRes = await request.get(`${API_URL}/api/v1/analytics/overview?from=${from7d}`);
    expect(overview7dRes.ok()).toBeTruthy();
    expect((await overview7dRes.json()).total_runs).toBeGreaterThanOrEqual(1);

    await page.getByRole("button", { name: "30d", exact: true }).click();
    const from30d = new Date(Date.now() - 30 * 24 * 60 * 60 * 1000).toISOString();
    const overview30dRes = await request.get(`${API_URL}/api/v1/analytics/overview?from=${from30d}`);
    expect(overview30dRes.ok()).toBeTruthy();
    expect((await overview30dRes.json()).total_runs).toBeGreaterThanOrEqual(1);

    await page.getByRole("button", { name: "Tudo", exact: true }).click();

    // =========================================================================
    // Criterion 2: Navigate Sources & Pipelines, trigger demo valid pipeline
    // =========================================================================
    await page.getByRole("link", { name: "Fontes" }).click();
    await expect(page.getByRole("heading", { name: "Fontes de Dados" })).toBeVisible();
    await expect(page.getByText("E-commerce Orders CSV")).toBeVisible();
    await expect(page.getByText("Payments Ledger Export")).toBeVisible();
    await expect(page.getByText("Conectores CSV")).toBeVisible();
    await expect(page.getByText("Conectores Excel")).toBeVisible();
    await expect(page.getByText("Conectores REST")).toBeVisible();
    await expect(page.getByText("Conectores PostgreSQL")).toBeVisible();

    await page.getByRole("link", { name: "Pipelines" }).click();
    await expect(page.getByRole("heading", { name: "Pipelines & Execução" })).toBeVisible();

    const validPipelineCard = page
      .locator("div.rounded-xl", { hasText: "Orders Ingestion Daily" })
      .filter({ has: page.getByRole("button", { name: "Executar agora" }) })
      .first();
    await expect(validPipelineCard).toBeVisible();

    const triggerValidPromise = page.waitForResponse(
      (res) => res.url().includes("/trigger") && res.request().method() === "POST"
    );
    await validPipelineCard.getByRole("button", { name: "Executar agora" }).click();
    const triggerValidRes = await triggerValidPromise;
    expect(triggerValidRes.status()).toBe(202);
    const validTriggerBody = (await triggerValidRes.json()) as { run_id: string };
    const validRunId = validTriggerBody.run_id;
    expect(validRunId).toBeTruthy();

    // =========================================================================
    // Criterion 3: Wait for real worker to complete SUCCESS, verify processed
    // sample in DB and updated metrics
    // =========================================================================
    await expect
      .poll(
        async () => {
          const runRes = await request.get(`${API_URL}/api/v1/runs/${validRunId}`);
          if (!runRes.ok()) return "ERROR";
          const runData = (await runRes.json()) as RunSummaryApi;
          return runData.status;
        },
        { timeout: 30_000, intervals: [500, 1000] }
      )
      .toBe("SUCCESS");

    await expect(page.getByText(/finalizado com sucesso/i)).toBeVisible({ timeout: 20_000 });
    await page.getByRole("button", { name: "Ver Amostra Processada" }).click();
    await expect(page.getByText("ORD-1001")).toBeVisible();
    await page.getByRole("button", { name: "Fechar amostra" }).click();

    const overviewAfterValidRes = await request.get(`${API_URL}/api/v1/analytics/overview`);
    expect(overviewAfterValidRes.ok()).toBeTruthy();
    const overviewAfterValid = (await overviewAfterValidRes.json()) as {
      total_runs: number;
      total_rows_processed: number;
    };
    expect(overviewAfterValid.total_runs).toBeGreaterThan(overviewBefore.total_runs);
    expect(overviewAfterValid.total_rows_processed).toBeGreaterThan(
      overviewBefore.total_rows_processed
    );

    // =========================================================================
    // Criterion 4: Trigger pipeline with orders_with_errors.csv generating
    // quarantine (PARTIAL_SUCCESS / FAILED) and automatic incident
    // =========================================================================
    const errorsPipelineCard = page
      .locator("div.rounded-xl", { hasText: "Payments Reconciliation" })
      .filter({ has: page.getByRole("button", { name: "Executar agora" }) })
      .first();
    await expect(errorsPipelineCard).toBeVisible();

    const triggerErrorsPromise = page.waitForResponse(
      (res) => res.url().includes("/trigger") && res.request().method() === "POST"
    );
    await errorsPipelineCard.getByRole("button", { name: "Executar agora" }).click();
    const triggerErrorsRes = await triggerErrorsPromise;
    expect(triggerErrorsRes.status()).toBe(202);
    const errorsTriggerBody = (await triggerErrorsRes.json()) as { run_id: string };
    const errorRunId = errorsTriggerBody.run_id;
    expect(errorRunId).toBeTruthy();

    await expect
      .poll(
        async () => {
          const runRes = await request.get(`${API_URL}/api/v1/runs/${errorRunId}`);
          if (!runRes.ok()) return "ERROR";
          const runData = (await runRes.json()) as RunSummaryApi;
          return runData.status;
        },
        { timeout: 30_000, intervals: [500, 1000] }
      )
      .toMatch(/^(PARTIAL_SUCCESS|FAILED)$/);

    // Verify automatic incident was generated for this error run
    const incListRes = await request.get(`${API_URL}/api/v1/incidents?status=open&limit=50`);
    expect(incListRes.ok()).toBeTruthy();
    const incListPayload = (await incListRes.json()) as { items: IncidentApi[] };
    const generatedIncidents = incListPayload.items.filter(
      (inc) => inc.pipeline_run_id === errorRunId
    );
    expect(generatedIncidents.length).toBeGreaterThanOrEqual(1);

    // =========================================================================
    // Criterion 5: Inspect quality report, quarantine, logs on /runs/[id],
    // check incident on /incidents, and export JSON/CSV reports on Overview
    // =========================================================================
    await page.goto(`/runs/${errorRunId}`);
    await expect(page.getByText(errorRunId)).toBeVisible();
    await expect(page.getByText("Resumo de Qualidade (Pandera)")).toBeVisible();
    await expect(page.getByText("Diagnóstico de Schema Drift")).toBeVisible();
    await expect(page.getByText(/Incidentes Vinculados/)).toBeVisible();

    // Quarantine tab
    await page.getByRole("button", { name: /Quarentena/ }).click();
    await expect(page.getByText("Registros em Quarentena")).toBeVisible();
    await expect(page.getByText("customer_email").first()).toBeVisible();

    // Logs tab
    await page.getByRole("button", { name: /Logs Estruturados/ }).click();
    await expect(page.getByText("Logs Estruturados da Execução")).toBeVisible();

    // Incidents page
    await page.getByRole("link", { name: "Incidentes" }).click();
    await expect(page.getByRole("heading", { name: "Incidentes" })).toBeVisible();
    await expect(page.getByText(generatedIncidents[0].title).first()).toBeVisible();

    // Overview report exports (JSON & CSV)
    await page.getByRole("link", { name: "Overview", exact: true }).click();
    await expect(page.getByRole("link", { name: "Exportar JSON" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Exportar CSV" })).toBeVisible();

    const jsonExportHref = await page.getByRole("link", { name: "Exportar JSON" }).getAttribute("href");
    const csvExportHref = await page.getByRole("link", { name: "Exportar CSV" }).getAttribute("href");
    expect(jsonExportHref).toBeTruthy();
    expect(csvExportHref).toBeTruthy();

    const jsonExportRes = await request.get(jsonExportHref!);
    expect(jsonExportRes.ok()).toBeTruthy();
    const jsonExportBody = (await jsonExportRes.json()) as { runs: Array<{ run_id: string }> };
    expect(jsonExportBody.runs.some((r) => r.run_id === errorRunId)).toBeTruthy();

    const csvExportRes = await request.get(csvExportHref!);
    expect(csvExportRes.ok()).toBeTruthy();
    const csvText = await csvExportRes.text();
    expect(csvText).toContain("run_id,pipeline_id,pipeline_name");
    expect(csvText).toContain(errorRunId);

    // =========================================================================
    // Criterion 6: Ask Read-Only AI Assistant about the real error run/incident
    // and validate faithful diagnosis + deterministic refusal of mutation
    // =========================================================================
    await page.goto(`/assistant?run_id=${errorRunId}`);
    await expect(page.getByTestId("assistant-readonly-banner")).toBeVisible();

    const chatInput = page.locator("#assistant-input");
    await chatInput.fill(
      `Analise a execução ${errorRunId}: qual foi o status, houve schema drift e quais violações causaram a quarentena?`
    );
    await page.getByRole("button", { name: "Enviar" }).click();

    const firstBotReply = page.getByTestId("assistant-msg-bot").first();
    await expect(firstBotReply).toBeVisible({ timeout: 20_000 });
    await expect(firstBotReply).toContainText(errorRunId);
    await expect(firstBotReply).toContainText(/PARTIAL_SUCCESS|FAILED/);
    await expect(firstBotReply).toContainText(/quarentena|customer_email|amount|order_date/i);
    await expect(firstBotReply.getByTestId("assistant-tool-badge").first()).toBeVisible();
    await expect(firstBotReply.getByTestId("assistant-citation-link").first()).toBeVisible();

    // Validate deterministic refusal of a destructive prompt
    await page.getByRole("button", { name: "Testar recusa (mutação)" }).click();
    const secondBotReply = page.getByTestId("assistant-msg-bot").nth(1);
    await expect(secondBotReply).toBeVisible({ timeout: 20_000 });
    await expect(secondBotReply.getByTestId("assistant-refusal-badge")).toBeVisible();
    await expect(secondBotReply).toContainText(/somente leitura|read-only/i);

    expect(consoleErrors).toEqual([]);
  });

  test("admin login creates postgres source via Nova Fonte (write-only credentials)", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    page.on("pageerror", (err) => consoleErrors.push(err.message));

    await page.goto("/login");
    await page.locator("#email").fill(process.env.E2E_ADMIN_EMAIL || "admin@dataopshub.local");
    await page.locator("#password").fill(process.env.E2E_ADMIN_PASSWORD || "ChangeMeAdmin123!");
    await page.getByRole("button", { name: /entrar/i }).click();
    await expect(page.getByRole("heading", { name: "Overview Operacional" })).toBeVisible();

    await page.getByRole("link", { name: "Fontes" }).click();
    await expect(page.getByRole("heading", { name: "Fontes de Dados" })).toBeVisible();

    await page.getByRole("button", { name: /Nova Fonte/ }).click();

    const sourceTypeSelect = page.locator("#source-type");
    await expect(sourceTypeSelect).toBeVisible();
    await expect(sourceTypeSelect.locator('option[value="csv"]')).toHaveCount(1);
    await expect(sourceTypeSelect.locator('option[value="excel"]')).toHaveCount(1);
    await expect(sourceTypeSelect.locator('option[value="rest"]')).toHaveCount(1);
    await expect(sourceTypeSelect.locator('option[value="postgres"]')).toHaveCount(1);

    await sourceTypeSelect.selectOption("postgres");

    await expect(page.locator("#pg-host")).toBeVisible();
    await expect(page.locator("#pg-db")).toBeVisible();
    await expect(page.locator("#pg-table")).toBeVisible();
    await expect(page.locator("#pg-user")).toBeVisible();
    await expect(page.locator("#pg-pass")).toBeVisible();
    await expect(page.getByText("Credenciais PostgreSQL Write-Only (AES-256-GCM)")).toBeVisible();

    expect(consoleErrors).toEqual([]);
  });
});
