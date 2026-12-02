param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("up", "up-obs", "down", "migrate", "seed", "lint", "typecheck", "test", "evals", "e2e", "build-web")]
    [string]$Task
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$VenvScripts = Join-Path $BackendDir ".venv\Scripts"

$Python = Join-Path $VenvScripts "python.exe"
$Ruff = Join-Path $VenvScripts "ruff.exe"
$Mypy = Join-Path $VenvScripts "mypy.exe"
$Pytest = Join-Path $VenvScripts "pytest.exe"
$Alembic = Join-Path $VenvScripts "alembic.exe"

switch ($Task) {
    "up" {
        docker compose -f (Join-Path $RepoRoot "compose.yaml") up -d --build
    }
    "up-obs" {
        docker compose -f (Join-Path $RepoRoot "compose.yaml") --profile observability up -d --build
    }
    "down" {
        docker compose -f (Join-Path $RepoRoot "compose.yaml") --profile observability down
    }
    "migrate" {
        Push-Location $BackendDir
        try { & $Alembic upgrade head } finally { Pop-Location }
    }
    "seed" {
        Push-Location $BackendDir
        try { & $Python -m app.services.seed_service } finally { Pop-Location }
    }
    "lint" {
        Push-Location $BackendDir
        try {
            & $Ruff check app tests alembic/versions
            & $Ruff format --check app tests alembic/versions
        } finally { Pop-Location }
        Push-Location $FrontendDir
        try { npm run lint } finally { Pop-Location }
    }
    "typecheck" {
        Push-Location $BackendDir
        try { & $Mypy app } finally { Pop-Location }
        Push-Location $FrontendDir
        try { npx tsc --noEmit } finally { Pop-Location }
    }
    "test" {
        Push-Location $BackendDir
        try {
            $env:AI_PROVIDER = "mock"
            & $Pytest -v
        } finally { Pop-Location }
    }
    "evals" {
        Push-Location $BackendDir
        try {
            $env:AI_PROVIDER = "mock"
            & $Pytest tests/evals -v
        } finally { Pop-Location }
    }
    "e2e" {
        Push-Location $FrontendDir
        try { npx playwright test } finally { Pop-Location }
    }
    "build-web" {
        Push-Location $FrontendDir
        try { npm run build } finally { Pop-Location }
    }
}
