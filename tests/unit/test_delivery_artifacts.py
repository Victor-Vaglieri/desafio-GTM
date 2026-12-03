from __future__ import annotations

import re
import subprocess
import tomllib
import unicodedata
from pathlib import Path
from typing import Any

import yaml

DELIVERY_ARTIFACT_PATHS: tuple[str, ...] = (
    ".github/workflows/ci.yml",
    "render.yaml",
    "docs/deploy.md",
    "README.md",
)

RENDER_SENSITIVE_ENV_KEYS: tuple[str, ...] = (
    "DATABASE_URL",
    "JWT_SECRET_KEY",
    "WEBHOOK_SECRET",
    "JUNTOS_SE_FAZ_API_TOKEN",
    "DEMO_USER_PASSWORD",
)

# Encoded patterns for internal tooling terms that must never appear in public delivery artifacts.
_ENCODED_FORBIDDEN_PATTERNS: tuple[str, ...] = (
    "5c626f7263615c62",
    "5c62636f6465785c62",
    "5c62636c617564655c62",
    "5c62737761726d5c62",
    "5c62776f726b74726565733f5c62",
    "5c626d756c74695b2d205d3f6167656e74283f3a657c65737c73293f5c62",
    "5c627375625b2d205d3f6167656e74283f3a657c65737c73293f5c62",
    "5c626f7271756573747261646f72283f3a6573293f5c62",
    "5c626f7263686573747261746f72283f3a73293f5c62",
    "5c6264697370617463685b2d5f205d3f69645c62",
    "5c6267746d2d736c6963652d5c642b5c62",
)

_FORBIDDEN_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("literal demo password", re.compile(r"DemoPassword123!")),
    ("predictable dev JWT secret", re.compile(r"dev-only-jwt-secret", re.IGNORECASE)),
    ("predictable dev webhook secret", re.compile(r"dev-only-webhook-secret", re.IGNORECASE)),
    ("Stripe-like live secret key", re.compile(r"sk_live_[A-Za-z0-9]+")),
    ("GitHub personal access token", re.compile(r"ghp_[A-Za-z0-9]{10,}")),
    ("GitLab personal access token", re.compile(r"glpat-[A-Za-z0-9_-]{10,}")),
    ("embedded JWT token", re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    (
        "hardcoded PostgreSQL password literal",
        re.compile(
            r"postgres(?:ql)?(?:\+psycopg)?://[^:\s/@]+:"
            r"(?!(?:CHANGE_ME\S*|<[^>]+>|\[[^\]]+\]|\$\{[^}]+\}|YOUR_[A-Z0-9_]+|SUA_[A-Z0-9_]+|PASSWORD|SENHA))"
            r"(?:postgres|payments|password|admin|secret|123456\S*)@",
            re.IGNORECASE,
        ),
    ),
)


_FORBIDDEN_LEGACY_BRAND_PATTERN: re.Pattern[str] = re.compile(
    "|".join(
        (
            "desa" + "gio",
            "des\u00e1" + "gio",
        )
    ),
    re.IGNORECASE,
)


def _list_tracked_repo_files(repo_root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"Required YAML artifact must exist: {path.as_posix()}"
    parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict) and parsed, f"Expected non-empty YAML mapping in {path.name}"
    return parsed


def _decode_privacy_patterns() -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(bytes.fromhex(item).decode("utf-8"), re.IGNORECASE) for item in _ENCODED_FORBIDDEN_PATTERNS)


def _assert_no_hardcoded_secrets(content: str, label: str) -> None:
    for description, pattern in _FORBIDDEN_SECRET_PATTERNS:
        assert pattern.search(content) is None, f"{label} must not contain a {description}"


def _extract_ci_triggers(workflow: dict[str, Any]) -> Any:
    # PyYAML (YAML 1.1) parses an unquoted top-level `on:` key as boolean True.
    if "on" in workflow:
        return workflow["on"]
    return workflow.get(True)


def _extract_render_web_service(render_config: dict[str, Any]) -> dict[str, Any]:
    services = render_config.get("services")
    assert isinstance(services, list) and services, "render.yaml must define a non-empty 'services' list"
    web_services = [svc for svc in services if isinstance(svc, dict) and svc.get("type") == "web"]
    assert web_services, "render.yaml must define at least one service with type: web"
    return web_services[0]


def _extract_render_env_map(service: dict[str, Any]) -> dict[str, dict[str, Any]]:
    env_vars = service.get("envVars")
    assert isinstance(env_vars, list) and env_vars, "render.yaml web service must define 'envVars'"
    env_map: dict[str, dict[str, Any]] = {}
    for item in env_vars:
        assert isinstance(item, dict) and isinstance(item.get("key"), str), (
            f"Each envVars entry in render.yaml must be a mapping with a string 'key', got: {item!r}"
        )
        env_map[item["key"]] = item
    return env_map


# ---------------------------------------------------------------------------
# 1. GitHub Actions CI (.github/workflows/ci.yml)
# ---------------------------------------------------------------------------


def test_ci_workflow_exists_and_is_valid_yaml(repo_root: Path) -> None:
    ci_path = repo_root / ".github" / "workflows" / "ci.yml"
    workflow = _load_yaml_mapping(ci_path)
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict) and jobs, ".github/workflows/ci.yml must define at least one job"


def test_ci_workflow_triggers_on_push_to_main_and_pull_request(repo_root: Path) -> None:
    ci_path = repo_root / ".github" / "workflows" / "ci.yml"
    workflow = _load_yaml_mapping(ci_path)
    triggers = _extract_ci_triggers(workflow)

    assert isinstance(triggers, dict), ".github/workflows/ci.yml must configure 'on' triggers as a mapping"
    assert "push" in triggers, "CI workflow must trigger on 'push'"
    assert "pull_request" in triggers, "CI workflow must trigger on 'pull_request'"

    push_cfg = triggers["push"]
    assert isinstance(push_cfg, dict), "CI 'push' trigger must specify target branches"
    branches = push_cfg.get("branches")
    assert isinstance(branches, list) and "main" in branches, "CI 'push' trigger must include the 'main' branch"


def test_ci_workflow_declares_least_privilege_permissions(repo_root: Path) -> None:
    ci_path = repo_root / ".github" / "workflows" / "ci.yml"
    workflow = _load_yaml_mapping(ci_path)

    permissions = workflow.get("permissions")
    assert isinstance(permissions, dict), ".github/workflows/ci.yml must declare top-level 'permissions'"
    assert permissions.get("contents") == "read", "CI permissions must set 'contents: read'"

    for scope, access in permissions.items():
        assert access not in {"write", "write-all"}, (
            f"CI top-level permission {scope!r} must follow least privilege (got {access!r})"
        )

    jobs = workflow.get("jobs", {})
    assert isinstance(jobs, dict)
    for job_name, job_cfg in jobs.items():
        if isinstance(job_cfg, dict) and isinstance(job_cfg.get("permissions"), dict):
            for scope, access in job_cfg["permissions"].items():
                assert access not in {"write", "write-all"}, (
                    f"CI job {job_name!r} permission {scope!r} must not grant write access (got {access!r})"
                )


def test_ci_workflow_runs_ruff_mypy_pytest_alembic_and_compose_validation(repo_root: Path) -> None:
    ci_path = repo_root / ".github" / "workflows" / "ci.yml"
    workflow = _load_yaml_mapping(ci_path)
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict) and jobs

    run_commands: list[str] = []
    for job_cfg in jobs.values():
        if not isinstance(job_cfg, dict):
            continue
        steps = job_cfg.get("steps", [])
        if not isinstance(steps, list):
            continue
        for step in steps:
            if isinstance(step, dict) and isinstance(step.get("run"), str):
                run_commands.append(step["run"])

    combined_runs = "\n".join(run_commands)
    assert re.search(r"\bruff\s+check\b", combined_runs), "CI must execute 'ruff check'"
    assert re.search(r"\bruff\s+format\s+--check\b", combined_runs), "CI must execute 'ruff format --check'"
    assert re.search(r"\bmypy\s+app\b", combined_runs), "CI must execute 'mypy app'"
    assert re.search(r"\bpytest\b", combined_runs), "CI must execute 'pytest'"
    assert re.search(r"\balembic\s+upgrade\b", combined_runs) and re.search(
        r"\balembic\s+downgrade\b", combined_runs
    ), "CI must verify Alembic migration roundtrip (upgrade and downgrade)"
    assert re.search(r"\bdocker\s+compose\b[^\n]*\bconfig\b", combined_runs), (
        "CI must validate compose.yaml via 'docker compose config'"
    )


def test_ci_workflow_contains_no_hardcoded_secrets(repo_root: Path) -> None:
    ci_path = repo_root / ".github" / "workflows" / "ci.yml"
    assert ci_path.is_file(), ".github/workflows/ci.yml must exist"
    content = ci_path.read_text(encoding="utf-8")
    _assert_no_hardcoded_secrets(content, ".github/workflows/ci.yml")


# ---------------------------------------------------------------------------
# 2. Render Blueprint (render.yaml)
# ---------------------------------------------------------------------------


def test_render_blueprint_exists_and_defines_free_docker_web_service(repo_root: Path) -> None:
    render_path = repo_root / "render.yaml"
    render_config = _load_yaml_mapping(render_path)
    service = _extract_render_web_service(render_config)

    assert service.get("runtime") == "docker", "render.yaml web service must use 'runtime: docker'"
    assert service.get("healthCheckPath") == "/health", "render.yaml web service must set 'healthCheckPath: /health'"
    assert service.get("plan") == "free", "render.yaml web service must use 'plan: free'"


def test_render_blueprint_sensitive_env_vars_use_sync_false_without_literals(repo_root: Path) -> None:
    render_path = repo_root / "render.yaml"
    render_config = _load_yaml_mapping(render_path)
    service = _extract_render_web_service(render_config)
    env_map = _extract_render_env_map(service)

    for key in RENDER_SENSITIVE_ENV_KEYS:
        assert key in env_map, f"render.yaml must declare sensitive variable {key!r}"
        entry = env_map[key]
        assert entry.get("sync") is False, f"render.yaml variable {key!r} must configure 'sync: false'"
        assert "value" not in entry, f"render.yaml sensitive variable {key!r} must not hardcode a literal 'value'"

    _assert_no_hardcoded_secrets(render_path.read_text(encoding="utf-8"), "render.yaml")


def test_render_blueprint_port_matches_dockerfile(repo_root: Path) -> None:
    dockerfile_path = repo_root / "Dockerfile"
    assert dockerfile_path.is_file(), "Dockerfile must exist at repository root"
    dockerfile_content = dockerfile_path.read_text(encoding="utf-8")

    expose_match = re.search(r"(?im)^\s*EXPOSE\s+(\d+)\b", dockerfile_content)
    assert expose_match is not None, "Dockerfile must expose an explicit port"
    dockerfile_port = expose_match.group(1)

    render_path = repo_root / "render.yaml"
    render_config = _load_yaml_mapping(render_path)
    service = _extract_render_web_service(render_config)
    env_map = _extract_render_env_map(service)

    assert "PORT" in env_map, (
        f"render.yaml must declare PORT={dockerfile_port} so Render routes traffic to the Dockerfile port"
    )
    render_port = str(env_map["PORT"].get("value", "")).strip()
    assert render_port == dockerfile_port, (
        f"render.yaml PORT ({render_port!r}) must match Dockerfile EXPOSE port ({dockerfile_port!r})"
    )


# ---------------------------------------------------------------------------
# 3. Deploy Guide (docs/deploy.md)
# ---------------------------------------------------------------------------


def test_deploy_guide_documents_render_supabase_alembic_gateway_and_security(repo_root: Path) -> None:
    deploy_path = repo_root / "docs" / "deploy.md"
    assert deploy_path.is_file(), "docs/deploy.md must exist"

    content = deploy_path.read_text(encoding="utf-8")
    assert len(content.strip()) >= 500, "docs/deploy.md must provide a substantive step-by-step deploy guide"

    lowered = content.lower()
    assert "render" in lowered and "render.yaml" in lowered, "docs/deploy.md must document Render and render.yaml"
    assert "supabase" in lowered, "docs/deploy.md must document Supabase PostgreSQL setup"
    assert "6543" in content, "docs/deploy.md must document the Supabase Transaction Pooler port 6543"
    assert "prepare_threshold" in content, (
        "docs/deploy.md must document disabling prepared statements via prepare_threshold for PgBouncer/pooler"
    )
    assert "alembic upgrade head" in content, "docs/deploy.md must document running 'alembic upgrade head'"
    assert "GATEWAY_MODE" in content and "staging" in lowered and "mock" in lowered, (
        "docs/deploy.md must document switching GATEWAY_MODE between 'staging' and 'mock'"
    )

    for env_key in (
        "APP_ENV",
        "DATABASE_URL",
        "JWT_SECRET_KEY",
        "WEBHOOK_SECRET",
        "JUNTOS_SE_FAZ_API_TOKEN",
        "DB_POOL_DISABLE_PREPARES",
    ):
        assert env_key in content, f"docs/deploy.md must document environment variable {env_key!r}"

    assert re.search(r"checklist|seguran[çc]a|security", lowered), (
        "docs/deploy.md must include a security checklist section"
    )
    _assert_no_hardcoded_secrets(content, "docs/deploy.md")


# ---------------------------------------------------------------------------
# 4. Project README (README.md)
# ---------------------------------------------------------------------------


def test_readme_covers_architecture_and_technical_decisions(repo_root: Path) -> None:
    readme_path = repo_root / "README.md"
    assert readme_path.is_file(), "README.md must exist at repository root"

    content = readme_path.read_text(encoding="utf-8")
    lowered = content.lower()

    assert re.search(r"arquitetura|architecture|decis[õo]es\s+t[ée]cnicas", lowered), (
        "README.md must include an architecture and technical decisions section"
    )
    assert re.search(r"m[áa]quina\s+de\s+estados|state\s+machine", lowered), (
        "README.md must document the persistent payment state machine"
    )
    for status_name in ("pending", "approved", "declined", "failed", "cancelled", "refunded"):
        assert status_name in lowered, f"README.md must document payment state {status_name!r}"

    assert "Idempotency-Key" in content, "README.md must document Idempotency-Key protection"
    assert re.search(r"hmac[- ]?sha256", lowered) and "X-Webhook-Signature" in content, (
        "README.md must document HMAC-SHA256 webhook verification with X-Webhook-Signature"
    )
    assert "json" in lowered and re.search(r"reda[çc][ãa]o|redact", lowered), (
        "README.md must document structured JSON logging with secret redaction"
    )
    assert "GATEWAY_MODE" in content and "staging" in lowered and "mock" in lowered, (
        "README.md must document dual GATEWAY_MODE ('staging' and 'mock')"
    )
    assert "juntos se faz" in lowered, "README.md must reference the Juntos Se Faz payment gateway"


def test_readme_documents_stack_and_local_execution(repo_root: Path) -> None:
    readme_path = repo_root / "README.md"
    assert readme_path.is_file(), "README.md must exist at repository root"

    content = readme_path.read_text(encoding="utf-8")
    lowered = content.lower()

    for tech in (
        "fastapi",
        "python 3.12",
        "sqlalchemy",
        "alembic",
        "postgresql",
        "pydantic",
        "jwt",
        "argon2",
        "docker",
    ):
        assert tech in lowered, f"README.md must document stack technology {tech!r}"

    assert re.search(r"docker\s+compose", lowered), "README.md must document running locally with Docker Compose"
    assert ".env.example" in content, "README.md must reference .env.example for local setup"
    assert "alembic upgrade head" in content, "README.md must document running 'alembic upgrade head'"
    assert "uvicorn" in lowered, "README.md must document running the API locally without Docker via uvicorn"


def test_readme_documents_jwt_auth_swagger_endpoints_and_curl_examples(repo_root: Path) -> None:
    readme_path = repo_root / "README.md"
    assert readme_path.is_file(), "README.md must exist at repository root"

    content = readme_path.read_text(encoding="utf-8")
    lowered = content.lower()

    assert "jwt" in lowered and "bearer" in lowered, "README.md must document JWT Bearer authentication"
    assert "/docs" in content, "README.md must document Swagger UI at /docs"
    _assert_no_hardcoded_secrets(content, "README.md")

    required_endpoints = (
        "/health",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/me",
        "/api/v1/payments",
        "/approve",
        "/decline",
        "/cancel",
        "/refund",
        "/events",
        "/api/v1/webhooks/payments",
    )
    for endpoint in required_endpoints:
        assert endpoint in content, f"README.md must document endpoint {endpoint!r}"

    assert re.search(r"\bcurl\b", content), "README.md must include curl usage examples"


def test_readme_documents_quality_tools_deploy_and_ai_usage(repo_root: Path) -> None:
    readme_path = repo_root / "README.md"
    assert readme_path.is_file(), "README.md must exist at repository root"

    content = readme_path.read_text(encoding="utf-8")
    lowered = content.lower()

    for tool_cmd in ("pytest", "ruff", "mypy"):
        assert tool_cmd in lowered, f"README.md must document running {tool_cmd!r}"

    assert "render.yaml" in content, "README.md must reference render.yaml in the deploy section"
    assert "docs/deploy.md" in content, "README.md must link to docs/deploy.md"

    assert re.search(r"(?im)^#{1,6}\s+.*(?:uso\s+de\s+ia|intelig[êe]ncia\s+artificial|ai\s+usage)", content), (
        "README.md must contain a dedicated AI usage section heading"
    )
    assert "Google Antigravity" in content, "README.md AI usage section must cite 'Google Antigravity'"


def test_readme_documents_public_render_live_demo_urls(repo_root: Path) -> None:
    readme_path = repo_root / "README.md"
    assert readme_path.is_file(), "README.md must exist at repository root"

    content = readme_path.read_text(encoding="utf-8")
    assert "https://gtm-payments-api.onrender.com/docs" in content, (
        "README.md must document the public Swagger UI URL 'https://gtm-payments-api.onrender.com/docs'"
    )
    assert "https://gtm-payments-api.onrender.com/health" in content, (
        "README.md must document the public health check URL 'https://gtm-payments-api.onrender.com/health'"
    )
    assert re.search(r"https?://[^/\s@]+@gtm-payments-api\.onrender\.com", content, re.IGNORECASE) is None, (
        "README.md public Render URL must not embed credentials"
    )
    _assert_no_hardcoded_secrets(content, "README.md")

    for idx, pattern in enumerate(_decode_privacy_patterns(), start=1):
        assert pattern.search(content) is None, f"README.md violated privacy hygiene rule #{idx}"
    assert _FORBIDDEN_LEGACY_BRAND_PATTERN.search(unicodedata.normalize("NFC", content)) is None, (
        "README.md must not contain forbidden legacy brand mentions"
    )


# ---------------------------------------------------------------------------
# 5. Global Hygiene & Privacy Across Delivery Artifacts
# ---------------------------------------------------------------------------


def test_delivery_artifacts_contain_no_hardcoded_secrets_or_forbidden_mentions(repo_root: Path) -> None:
    privacy_patterns = _decode_privacy_patterns()

    for rel_path in DELIVERY_ARTIFACT_PATHS:
        artifact_path = repo_root / rel_path
        assert artifact_path.is_file(), f"Delivery artifact must exist: {rel_path}"

        content = artifact_path.read_text(encoding="utf-8")
        _assert_no_hardcoded_secrets(content, rel_path)

        for idx, pattern in enumerate(privacy_patterns, start=1):
            assert pattern.search(content) is None, f"Delivery artifact {rel_path} violated privacy hygiene rule #{idx}"


def test_local_study_guide_is_gitignored_and_excluded_from_delivery_docs(repo_root: Path) -> None:
    gitignore_path = repo_root / ".gitignore"
    assert gitignore_path.is_file(), ".gitignore must exist at repository root"

    ignored_entries = {
        line.strip()
        for line in gitignore_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert "guia_completo.md" in ignored_entries, ".gitignore must ignore local 'guia_completo.md'"

    for rel_path in ("README.md", "docs/deploy.md"):
        doc_path = repo_root / rel_path
        assert doc_path.is_file(), f"Delivery doc must exist: {rel_path}"
        assert "guia_completo.md" not in doc_path.read_text(encoding="utf-8"), (
            f"{rel_path} must not reference the local gitignored study guide"
        )


# ---------------------------------------------------------------------------
# 6. Project Branding Consistency (GTM Payments API)
# ---------------------------------------------------------------------------


def test_tracked_repository_files_contain_no_legacy_brand_typo(repo_root: Path) -> None:
    tracked_files = _list_tracked_repo_files(repo_root)
    tracked_set = set(tracked_files)

    required_files = {
        "README.md",
        "docs/deploy.md",
        "render.yaml",
        "pyproject.toml",
        "compose.yaml",
    }
    assert required_files <= tracked_set, f"Missing expected tracked files: {sorted(required_files - tracked_set)}"
    assert any(path.startswith("app/") for path in tracked_files), "Expected tracked Python modules under app/"

    violations: list[str] = []
    for rel_path in tracked_files:
        normalized_path = unicodedata.normalize("NFC", rel_path)
        if _FORBIDDEN_LEGACY_BRAND_PATTERN.search(normalized_path):
            violations.append(f"{rel_path}:<filename>")

        file_path = repo_root / rel_path
        if not file_path.is_file():
            continue
        try:
            content = file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        for line_no, line in enumerate(content.splitlines(), start=1):
            normalized_line = unicodedata.normalize("NFC", line)
            if _FORBIDDEN_LEGACY_BRAND_PATTERN.search(normalized_line):
                violations.append(f"{rel_path}:{line_no}")

    assert not violations, f"Tracked repository files still contain forbidden legacy brand typo: {violations}"


def test_canonical_gtm_payments_branding_in_render_pyproject_and_docs(repo_root: Path) -> None:
    render_config = _load_yaml_mapping(repo_root / "render.yaml")
    service = _extract_render_web_service(render_config)
    assert service.get("name") == "gtm-payments-api", (
        f"render.yaml web service must declare 'name: gtm-payments-api', got: {service.get('name')!r}"
    )

    pyproject_path = repo_root / "pyproject.toml"
    assert pyproject_path.is_file(), "pyproject.toml must exist at repository root"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project_name = pyproject.get("project", {}).get("name")
    assert project_name == "gtm-payments-api", (
        f"pyproject.toml must declare project.name = 'gtm-payments-api', got: {project_name!r}"
    )

    readme_content = (repo_root / "README.md").read_text(encoding="utf-8")
    assert "GTM Payments API" in readme_content, "README.md must display the project title 'GTM Payments API'"

    deploy_content = (repo_root / "docs" / "deploy.md").read_text(encoding="utf-8")
    assert "GTM Payments API" in deploy_content, "docs/deploy.md must display the project title 'GTM Payments API'"
    assert "gtm-payments-api.onrender.com" in deploy_content, (
        "docs/deploy.md must use 'gtm-payments-api.onrender.com' in the example Render URL"
    )
