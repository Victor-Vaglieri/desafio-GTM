from __future__ import annotations

import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

REQUIRED_GITIGNORE_ENTRIES = (
    ".env",
    ".env.local",
    ".venv/",
    "__pycache__/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "*.db",
    "*.sqlite3",
    "guia_completo.md",
)

REQUIRED_ENV_EXAMPLE_KEYS = (
    "APP_ENV",
    "DATABASE_URL",
    "JWT_SECRET_KEY",
    "JWT_EXPIRE_MINUTES",
    "DEMO_USER_EMAIL",
    "DEMO_USER_PASSWORD",
    "GATEWAY_MODE",
    "JUNTOS_SE_FAZ_BASE_URL",
    "JUNTOS_SE_FAZ_API_TOKEN",
    "WEBHOOK_SECRET",
    "DB_POOL_SIZE",
    "DB_MAX_OVERFLOW",
    "DB_POOL_DISABLE_PREPARES",
    "LOG_LEVEL",
    "LOG_FORMAT",
)

REQUIRED_RUNTIME_DEPS = (
    "fastapi",
    "uvicorn",
    "pydantic",
    "pydantic-settings",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "httpx",
    "pyjwt",
    "argon2-cffi",
)

REQUIRED_DEV_DEPS = (
    "pytest",
    "respx",
    "ruff",
    "mypy",
)

SENSITIVE_ENV_EXAMPLE_KEYS = (
    "POSTGRES_PASSWORD",
    "JWT_SECRET_KEY",
    "WEBHOOK_SECRET",
    "DEMO_USER_PASSWORD",
    "JUNTOS_SE_FAZ_API_TOKEN",
)

SENSITIVE_COMPOSE_SECRET_KEYS = (
    "POSTGRES_PASSWORD",
    "JWT_SECRET_KEY",
    "WEBHOOK_SECRET",
    "DEMO_USER_PASSWORD",
)

_EXPLICIT_PLACEHOLDER_RE = re.compile(r"^(?:CHANGE_ME\S*|<replace-[^>]+>)$", re.IGNORECASE)
_PURE_ENV_INTERPOLATION_RE = re.compile(r"^\$\{[A-Z0-9_]+(?::-?)?\}$")
_DSN_URL_PASSWORD_RE = re.compile(r"://[^:/@\s]+:([^@\s]+)@")


def _is_explicit_placeholder_or_empty(value: str) -> bool:
    if value == "":
        return True
    return bool(_EXPLICIT_PLACEHOLDER_RE.fullmatch(value))


def _extract_compose_env_assignments(content: str, keys: tuple[str, ...]) -> list[tuple[str, str]]:
    assignments: list[tuple[str, str]] = []
    key_pattern = "|".join(re.escape(k) for k in keys)
    mapping_re = re.compile(rf"^\s*({key_pattern})\s*:\s*(.*)$")
    list_re = re.compile(rf"^\s*-\s*({key_pattern})\s*=\s*(.*)$")

    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = mapping_re.match(raw_line) or list_re.match(raw_line)
        if not match:
            continue
        key, raw_val = match.group(1), match.group(2).strip()
        if "#" in raw_val:
            raw_val = raw_val.split("#", 1)[0].strip()
        val = raw_val.strip('"').strip("'")
        assignments.append((key, val))
    return assignments


def _normalize_dep_name(spec: str) -> str:
    raw_name = re.split(r"[<>=!~;\[\s]", spec.strip(), maxsplit=1)[0]
    return raw_name.lower().replace("_", "-")


def _parse_env_example(path: Path) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        parsed[key.strip()] = value.strip().strip('"').strip("'")
    return parsed


def _collect_dev_specs(pyproject: dict) -> list[str]:
    project = pyproject.get("project", {})
    optional_deps = project.get("optional-dependencies", {})
    dep_groups = pyproject.get("dependency-groups", {})

    specs: list[str] = []
    if isinstance(optional_deps.get("dev"), list):
        specs.extend(optional_deps["dev"])
    if isinstance(dep_groups.get("dev"), list):
        specs.extend(item for item in dep_groups["dev"] if isinstance(item, str))
    return specs


def test_gitignore_contains_required_patterns(repo_root: Path) -> None:
    gitignore_path = repo_root / ".gitignore"
    assert gitignore_path.is_file(), ".gitignore must exist at repository root"

    lines = [
        line.strip()
        for line in gitignore_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    normalized_lines = {entry.rstrip("/") for entry in lines}

    missing = [
        expected
        for expected in REQUIRED_GITIGNORE_ENTRIES
        if expected not in lines and expected.rstrip("/") not in normalized_lines
    ]
    assert not missing, f"Missing required .gitignore entries: {missing}"


def test_env_example_documents_required_variables_without_real_secrets(repo_root: Path) -> None:
    env_example_path = repo_root / ".env.example"
    assert env_example_path.is_file(), ".env.example must exist at repository root"

    env_vars = _parse_env_example(env_example_path)
    missing = [key for key in REQUIRED_ENV_EXAMPLE_KEYS if key not in env_vars]
    assert not missing, f"Missing required keys in .env.example: {missing}"

    # API token must never contain a real credential in the template file.
    api_token = env_vars["JUNTOS_SE_FAZ_API_TOKEN"]
    assert api_token == "" or any(
        marker in api_token.lower() for marker in ("replace", "change", "your", "token", "placeholder", "example")
    ), "JUNTOS_SE_FAZ_API_TOKEN in .env.example must be empty or an explicit placeholder"

    # Guard against accidentally committing real tokens/keys in .env.example.
    raw_content = env_example_path.read_text(encoding="utf-8")
    assert "sk_live_" not in raw_content
    assert "ghp_" not in raw_content
    assert not re.search(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.", raw_content), (
        ".env.example must not contain real JWT tokens"
    )


def test_pyproject_declares_python_version_and_dependencies(repo_root: Path) -> None:
    pyproject_path = repo_root / "pyproject.toml"
    assert pyproject_path.is_file(), "pyproject.toml must exist at repository root"

    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = pyproject.get("project", {})

    requires_python = project.get("requires-python", "")
    assert ">=3.12" in requires_python, f"requires-python must require >=3.12, got: {requires_python!r}"

    runtime_specs = project.get("dependencies", [])
    assert isinstance(runtime_specs, list) and runtime_specs, "project.dependencies must be non-empty"
    runtime_names = {_normalize_dep_name(spec) for spec in runtime_specs}

    missing_runtime = [dep for dep in REQUIRED_RUNTIME_DEPS if dep not in runtime_names]
    assert not missing_runtime, f"Missing runtime dependencies in pyproject.toml: {missing_runtime}"

    dev_specs = _collect_dev_specs(pyproject)
    assert dev_specs, "pyproject.toml must declare dev dependencies"
    dev_names = {_normalize_dep_name(spec) for spec in dev_specs}

    missing_dev = [dep for dep in REQUIRED_DEV_DEPS if dep not in dev_names]
    assert not missing_dev, f"Missing dev dependencies in pyproject.toml: {missing_dev}"


def test_pyproject_pins_ruff_minor_upper_bound(repo_root: Path) -> None:
    pyproject_path = repo_root / "pyproject.toml"
    assert pyproject_path.is_file(), "pyproject.toml must exist at repository root"

    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    dev_specs = _collect_dev_specs(pyproject)
    ruff_specs = [spec for spec in dev_specs if _normalize_dep_name(spec) == "ruff"]
    assert ruff_specs, "ruff must be declared in dev dependencies"

    ruff_spec = ruff_specs[0]
    assert not re.search(r"<\s*1(\.0)*(\s*,|\s*$)", ruff_spec), (
        f"ruff upper bound must lock the minor version, never '<1.0': {ruff_spec!r}"
    )
    assert re.search(r"<\s*0\.\d+(\.\d+)?", ruff_spec), (
        f"ruff must declare an explicit minor upper bound (e.g. '<0.18.0'): {ruff_spec!r}"
    )


def test_dockerfile_builds_python_312_api_image(repo_root: Path) -> None:
    dockerfile_path = repo_root / "Dockerfile"
    assert dockerfile_path.is_file(), "Dockerfile must exist at repository root"

    content = dockerfile_path.read_text(encoding="utf-8")
    assert re.search(r"(?im)^\s*FROM\s+python:3\.12", content), "Dockerfile must use a python:3.12 base image"
    assert "uvicorn" in content.lower(), "Dockerfile must run the FastAPI application via uvicorn"


def test_compose_yaml_defines_postgres16_with_healthcheck_loopback_and_api(repo_root: Path) -> None:
    compose_path = repo_root / "compose.yaml"
    assert compose_path.is_file(), "compose.yaml must exist at repository root"

    content = compose_path.read_text(encoding="utf-8")
    assert "services:" in content
    assert "postgres:16-alpine" in content, "compose.yaml must use postgres:16-alpine"
    assert "healthcheck:" in content, "PostgreSQL service must define a healthcheck"
    assert "pg_isready" in content, "PostgreSQL healthcheck should verify readiness with pg_isready"
    assert re.search(r"127\.0\.0\.1:\d*:5432|127\.0\.0\.1:\$\{[^}]+\}:5432", content), (
        "PostgreSQL port must be bound to 127.0.0.1"
    )
    assert not re.search(r'^\s*-\s*["\']?5432:5432["\']?\s*$', content, flags=re.MULTILINE), (
        "PostgreSQL port must not be bound publicly without 127.0.0.1"
    )
    assert re.search(r"(?m)^\s{2}api\s*:", content), "compose.yaml must define an 'api' service"


def test_env_example_uses_only_explicit_placeholders_or_empty_for_sensitive_fields(repo_root: Path) -> None:
    env_example_path = repo_root / ".env.example"
    assert env_example_path.is_file(), ".env.example must exist at repository root"

    env_vars = _parse_env_example(env_example_path)

    for key in SENSITIVE_ENV_EXAMPLE_KEYS:
        assert key in env_vars, f"Sensitive key {key!r} must be documented in .env.example"
        value = env_vars[key]
        assert _is_explicit_placeholder_or_empty(value), (
            f".env.example key {key!r} must be empty or use an explicit placeholder "
            f"(CHANGE_ME... or <replace-...>), got: {value!r}"
        )

    database_url = env_vars.get("DATABASE_URL", "")
    assert database_url, "DATABASE_URL must be documented in .env.example"
    parsed_url = urlsplit(database_url)
    db_password = parsed_url.password or ""
    assert _EXPLICIT_PLACEHOLDER_RE.fullmatch(db_password), (
        f"DATABASE_URL in .env.example must use an explicit password placeholder "
        f"(CHANGE_ME... or <replace-...>), never a literal password like 'postgres' or 'payments', "
        f"got password: {db_password!r}"
    )


def test_compose_yaml_has_no_hardcoded_credentials_or_literal_fallbacks(repo_root: Path) -> None:
    compose_path = repo_root / "compose.yaml"
    assert compose_path.is_file(), "compose.yaml must exist at repository root"

    content = compose_path.read_text(encoding="utf-8")

    # Sensitive secret variables must never carry literal values or non-empty default fallbacks.
    secret_assignments = _extract_compose_env_assignments(content, SENSITIVE_COMPOSE_SECRET_KEYS)
    for key, val in secret_assignments:
        assert _PURE_ENV_INTERPOLATION_RE.fullmatch(val), (
            f"compose.yaml must not hardcode a literal value or non-empty fallback for {key!r}; "
            f"use pure ${{VAR}} or ${{VAR:-}} interpolation instead, got: {val!r}"
        )

    # DATABASE_URL must not have a non-empty fallback with a literal password or inline literal password.
    db_url_assignments = _extract_compose_env_assignments(content, ("DATABASE_URL",))
    for _key, val in db_url_assignments:
        if val.startswith("${"):
            assert _PURE_ENV_INTERPOLATION_RE.fullmatch(val), (
                f"compose.yaml DATABASE_URL must not use a literal fallback default, got: {val!r}"
            )
        else:
            pwd_match = _DSN_URL_PASSWORD_RE.search(val)
            assert pwd_match is not None, f"Unexpected DATABASE_URL format in compose.yaml: {val!r}"
            pwd_expr = pwd_match.group(1)
            assert _PURE_ENV_INTERPOLATION_RE.fullmatch(pwd_expr), (
                f"compose.yaml DATABASE_URL must interpolate password via ${{POSTGRES_PASSWORD}} without "
                f"a literal fallback, got: {pwd_expr!r}"
            )

    # Ensure compose.yaml supports optional .env file so `docker compose config --quiet` works without .env.
    assert "env_file:" in content and re.search(r"required\s*:\s*false", content), (
        "compose.yaml should configure env_file with required: false for zero-secret config validation"
    )


def test_production_source_contains_no_hardcoded_secret_or_demo_password_literals(repo_root: Path) -> None:
    config_src = (repo_root / "app" / "core" / "config.py").read_text(encoding="utf-8")
    main_src = (repo_root / "app" / "main.py").read_text(encoding="utf-8")

    assert "DemoPassword123!" not in config_src, "app/core/config.py must not hardcode a literal demo password"
    assert "DemoPassword123!" not in main_src, "app/main.py must not hardcode a literal demo password in OpenAPI docs"
    assert "dev-only-jwt-secret" not in config_src, "app/core/config.py must not hardcode a predictable JWT secret"
    assert "dev-only-webhook-secret" not in config_src, (
        "app/core/config.py must not hardcode a predictable webhook secret"
    )
