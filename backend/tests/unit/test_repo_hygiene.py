"""Unit tests verifying Slice 1 repository hygiene, CI workflow, and portfolio docs."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest


def _non_comment_lines(path: Path) -> list[str]:
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


class TestGitAndSecretsHygiene:
    """Verify .gitignore entries and ensure forbidden files are never tracked in Git."""

    def test_gitignore_exists_and_ignores_required_files(self, repo_root: Path) -> None:
        gitignore = repo_root / ".gitignore"
        assert gitignore.is_file(), "Root .gitignore file is required."

        entries = {line.lstrip("/") for line in _non_comment_lines(gitignore)}
        for required_entry in ("SPEC.md", "guia_completo.md", ".env"):
            assert required_entry in entries, (
                f".gitignore must list '{required_entry}' to prevent tracking private specs or secrets."
            )

    @pytest.mark.parametrize("forbidden_file", ["SPEC.md", "guia_completo.md", ".env"])
    def test_forbidden_files_are_not_tracked_by_git(self, repo_root: Path, forbidden_file: str) -> None:
        result = subprocess.run(
            ["git", "ls-files", forbidden_file],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"git ls-files failed: {result.stderr}"
        assert result.stdout.strip() == "", f"'{forbidden_file}' must NOT be tracked in Git."


class TestRequiredSlice1Files:
    """Verify baseline project scaffolding files exist and satisfy Slice 1 contracts."""

    @pytest.mark.parametrize(
        "relative_path",
        [
            ".env.example",
            "compose.yaml",
            "Makefile",
            "scripts/dev.ps1",
            "README.md",
            ".github/workflows/ci.yml",
        ],
    )
    def test_required_project_files_exist_and_are_non_empty(
        self, repo_root: Path, relative_path: str
    ) -> None:
        target = repo_root / relative_path
        assert target.is_file(), f"Required Slice 1 file is missing: {relative_path}"
        assert target.read_text(encoding="utf-8").strip(), (
            f"Required Slice 1 file must not be empty: {relative_path}"
        )

    def test_env_example_contains_expected_keys_and_safe_defaults(self, repo_root: Path) -> None:
        env_example = repo_root / ".env.example"
        assert env_example.is_file(), ".env.example is missing."

        parsed: dict[str, str] = {}
        for line in _non_comment_lines(env_example):
            if "=" in line:
                key, value = line.split("=", 1)
                parsed[key.strip()] = value.strip().strip('"').strip("'")

        required_keys = (
            "DATABASE_URL",
            "JWT_SECRET_KEY",
            "ADMIN_EMAIL",
            "ADMIN_PASSWORD",
            "AI_PROVIDER",
            "GEMINI_MODEL",
        )
        for key in required_keys:
            assert key in parsed, f".env.example must define '{key}'."

        assert parsed["AI_PROVIDER"] == "mock", "AI_PROVIDER default in .env.example must be 'mock'."
        assert parsed["GEMINI_MODEL"] == "gemini-2.5-flash", (
            "GEMINI_MODEL default in .env.example must be 'gemini-2.5-flash'."
        )

    def test_compose_yaml_uses_postgres_16(self, repo_root: Path) -> None:
        compose_path = repo_root / "compose.yaml"
        assert compose_path.is_file(), "compose.yaml is missing."
        content = compose_path.read_text(encoding="utf-8")
        assert re.search(r"image:\s*['\"]?postgres:16", content), (
            "compose.yaml must configure PostgreSQL 16 (image: postgres:16...)."
        )


class TestCiWorkflowSlice1Contract:
    """Verify .github/workflows/ci.yml runs Slice 1 checks and defers Playwright to Slice 5."""

    def test_ci_workflow_runs_lint_typecheck_pytest_and_nextjs_build(self, repo_root: Path) -> None:
        ci_path = repo_root / ".github/workflows/ci.yml"
        assert ci_path.is_file(), ".github/workflows/ci.yml is missing."
        content = ci_path.read_text(encoding="utf-8")
        lowered = content.lower()

        # Optional structural YAML validation when PyYAML is available
        try:
            import yaml  # type: ignore[import-untyped]
        except ImportError:
            yaml = None
        if yaml is not None:
            parsed = yaml.safe_load(content)
            assert isinstance(parsed, dict) and "jobs" in parsed, (
                "ci.yml must be valid GitHub Actions YAML defining 'jobs'."
            )

        assert any(tok in lowered for tok in ("ruff", "eslint", "lint")), (
            "ci.yml must include a lint step (e.g., ruff / eslint)."
        )
        assert any(tok in lowered for tok in ("mypy", "tsc", "typecheck", "type-check")), (
            "ci.yml must include a typecheck step (e.g., mypy / tsc)."
        )
        assert "pytest" in lowered, "ci.yml must run pytest."
        assert any(tok in lowered for tok in ("npm run build", "next build")), (
            "ci.yml must run the Next.js production build."
        )

    def test_ci_workflow_does_not_require_playwright_in_slice_1(self, repo_root: Path) -> None:
        ci_path = repo_root / ".github/workflows/ci.yml"
        assert ci_path.is_file(), ".github/workflows/ci.yml is missing."
        content = ci_path.read_text(encoding="utf-8").lower()
        assert "tests/evals" in content, "ci.yml must run AI Assistant evals (tests/evals) in Slice 5."
        assert "playwright" in content, "ci.yml must include the Playwright E2E job in Slice 5."


class TestPortfolioReadmeAndApprovedStack:
    """Verify README portfolio standards and approved backend dependency stack."""

    def test_readme_follows_portfolio_standard(self, repo_root: Path) -> None:
        readme_path = repo_root / "README.md"
        assert readme_path.is_file(), "README.md is missing."
        content = readme_path.read_text(encoding="utf-8")
        lowered = content.lower()

        assert "Victor-Vaglieri/DataOps-Hub" in content and "actions/workflows" in content, (
            "README.md must include a GitHub Actions CI badge for Victor-Vaglieri/DataOps-Hub."
        )
        numbered_sections = re.findall(r"^##\s+\d+\.", content, flags=re.MULTILINE)
        assert len(numbered_sections) >= 3, (
            "README.md must organize documentation into numbered sections (e.g., '## 1. ...')."
        )
        assert "```mermaid" in lowered, "README.md must include a Mermaid architecture diagram."
        assert any(tok in lowered for tok in ("segurança", "security")), (
            "README.md must include a Compose/application security section."
        )
        assert any(tok in lowered for tok in ("evidência", "evidencia", "evidence")), (
            "README.md must include an evidences/evidências section."
        )

    def test_backend_dependencies_match_approved_stack(self, repo_root: Path) -> None:
        pyproject = repo_root / "backend/pyproject.toml"
        requirements = repo_root / "backend/requirements.txt"
        assert pyproject.is_file() or requirements.is_file(), (
            "Backend dependency manifest (backend/pyproject.toml or backend/requirements.txt) is required."
        )

        dep_text = ""
        if pyproject.is_file():
            dep_text += pyproject.read_text(encoding="utf-8").lower()
        if requirements.is_file():
            dep_text += "\n" + requirements.read_text(encoding="utf-8").lower()

        for required_dep in (
            "fastapi",
            "pydantic",
            "sqlalchemy",
            "alembic",
            "pandas",
            "pandera",
            "google-genai",
        ):
            assert required_dep in dep_text, (
                f"Approved dependency '{required_dep}' must be declared in backend dependencies."
            )

        assert "polars" not in dep_text, (
            "Polars is NOT approved for Slice 1 (512 MB RAM budget uses Pandas + Pandera)."
        )
        assert "google-generativeai" not in dep_text, (
            "Deprecated 'google-generativeai' must NOT be used; use official 'google-genai'."
        )
