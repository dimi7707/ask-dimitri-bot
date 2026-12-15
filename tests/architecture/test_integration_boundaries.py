import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
# Every directory holding application code, which must reach external services only via providers.
SCANNED_ROOTS = (REPO_ROOT / "app", REPO_ROOT / "ingestion")
# Prefixes, so distribution-specific packages (langchain_aws, llama_index_core, ...) are caught too.
FORBIDDEN_MODULE_PREFIXES = ("boto3", "botocore", "langchain", "llama_index")
# `ingestion/` is a standalone entry point, not a caller of the API. It builds its providers once in
# `main()` and passes them down explicitly, which is what keeps a batch job off a provider cache —
# and a Bedrock call ceiling — sized for a 30 s Lambda invocation.
FORBIDDEN_IMPORT_PREFIXES_IN_INGESTION = ("app.api",)


def _imported_top_level_modules(source_path: Path) -> set[str]:
    tree = ast.parse(source_path.read_text(), filename=str(source_path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def _is_allowed_provider_file(path: Path) -> bool:
    return path.name.endswith("_provider.py") and path.parent.parent.name == "integrations"


def test_no_module_outside_provider_files_imports_a_raw_sdk_or_framework():
    violations = []
    for source_path in sorted(path for root in SCANNED_ROOTS for path in root.rglob("*.py")):
        if _is_allowed_provider_file(source_path):
            continue
        forbidden_imports = {
            module
            for module in _imported_top_level_modules(source_path)
            if module.startswith(FORBIDDEN_MODULE_PREFIXES)
        }
        if forbidden_imports:
            violations.append(f"{source_path.relative_to(REPO_ROOT)}: imports {sorted(forbidden_imports)}")

    assert not violations, "Direct SDK/framework imports found outside *_provider.py files:\n" + "\n".join(
        violations
    )


def _imported_modules(source_path: Path) -> set[str]:
    """Every imported module as its full dotted path, unlike the first-segment-only helper above.

    `from app.api import deps` and `from app.api.deps import get_embedder` both have to be caught,
    and the first segment of either is just "app".
    """
    tree = ast.parse(source_path.read_text(), filename=str(source_path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
            modules.update(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


def test_ingestion_does_not_resolve_providers_through_the_api_dependency_layer():
    """A gate, because no existing test would notice if ingestion started using the API's deps.

    The ten tests in `tests/ingestion/test_ingest.py` all drive `ingest_document` / `ingest_all`
    with injected providers and never call `main()`, so the import is the only observable seam —
    and sharing the request path's cached, Lambda-sized providers with a long batch job is exactly
    the kind of coupling that is invisible until a large ingest behaves oddly.
    """
    violations = []
    for source_path in sorted((REPO_ROOT / "ingestion").rglob("*.py")):
        forbidden_imports = {
            module
            for module in _imported_modules(source_path)
            if module.startswith(FORBIDDEN_IMPORT_PREFIXES_IN_INGESTION)
        }
        if forbidden_imports:
            violations.append(f"{source_path.relative_to(REPO_ROOT)}: imports {sorted(forbidden_imports)}")

    assert not violations, (
        "ingestion/ must build its own providers at its entry point rather than resolving them "
        "through the API dependency layer:\n" + "\n".join(violations)
    )


DOMAIN_ERROR_NAMES = {"ProviderThrottledError", "ProviderUnavailableError"}


def _domain_raises_without_a_cause(source: str, filename: str) -> list[str]:
    """Describe every direct `raise ProviderXError(...)` that has no `from <something>` chained to it.

    Deliberately narrow: it sees `raise Name(...)` and `raise Name` only. An attribute-form raise
    (`errors.ProviderUnavailableError(...)`), an aliased import, a raise through a helper, and a
    `from <expression>` that is not the caught exception all pass it. It is a backstop for a
    forgotten `from`; that the cause is the *right* one is proven by each provider's own
    `__cause__ is original` tests.
    """
    problems = []
    for node in ast.walk(ast.parse(source, filename=filename)):
        if not isinstance(node, ast.Raise) or node.exc is None:
            continue
        raised = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
        if not (isinstance(raised, ast.Name) and raised.id in DOMAIN_ERROR_NAMES):
            continue
        cause = node.cause
        if cause is None or (isinstance(cause, ast.Constant) and cause.value is None):
            problems.append(f"{filename}:{node.lineno}: raise {raised.id} without a cause")
    return problems


def test_every_domain_error_raised_in_a_provider_chains_its_cause():
    violations = []
    for source_path in sorted((REPO_ROOT / "app" / "integrations").rglob("*_provider.py")):
        violations += _domain_raises_without_a_cause(
            source_path.read_text(), str(source_path.relative_to(REPO_ROOT))
        )

    assert not violations, "Domain errors must be raised `from` the SDK exception they translate:\n" + "\n".join(
        violations
    )


def test_the_cause_gate_flags_a_bare_raise_and_a_from_none_and_accepts_a_chained_one():
    """A gate that cannot fail is not one, so prove the scanner rejects what it claims to."""
    bare = "def f():\n    raise ProviderUnavailableError('x')\n"
    from_none = "def f():\n    raise ProviderThrottledError('x') from None\n"
    chained = "def f(exc):\n    raise ProviderUnavailableError('x') from exc\n"

    assert _domain_raises_without_a_cause(bare, "bare.py")
    assert _domain_raises_without_a_cause(from_none, "from_none.py")
    assert not _domain_raises_without_a_cause(chained, "chained.py")
