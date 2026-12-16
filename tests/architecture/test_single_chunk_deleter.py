"""Gate: exactly one place in the codebase deletes chunks, and it is `replace_document`.

Replacing a document is one all-or-nothing operation (adb-008). A second delete path would let a
caller remove a document's chunks outside that transaction, which is exactly how a document used to
end up registered with no chunks.

The gate is an allow-list, not a pattern ban. In every module under `app/` and `ingestion/` that
references the chunk table, anything that deletes counts, and the only permitted deletion is the one
lexically inside `PgVectorStoreProvider.replace_document`.

Not caught (stated, not hidden): a deletion in a module that never names the model or the table
(dynamic `getattr` / `metadata.tables[...]` access), a database-level cascade or trigger, and SQL
assembled from non-literal parts.
"""

import ast
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNED_ROOTS = (REPO_ROOT / "app", REPO_ROOT / "ingestion")
PERMITTED_FILE = "app/integrations/vector_store/pgvector_provider.py"
PERMITTED_SCOPE = "PgVectorStoreProvider.replace_document"
MODEL_MODULE = "app.models.documents"
DELETING_SQL = re.compile(r"\b(DELETE|TRUNCATE)\b", re.IGNORECASE)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    return docstrings


def _references_chunk_table(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == MODEL_MODULE:
            if any(alias.name == "DocumentChunk" for alias in node.names):
                return True
        if isinstance(node, ast.Attribute) and node.attr == "DocumentChunk":
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "document_chunks" in node.value:
            return True
    return False


def _delete_aliases(tree: ast.AST) -> set[str]:
    """Local names bound to a `delete` imported from anywhere (`from sqlalchemy import delete as d`)."""
    names = {"delete"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(alias.asname for alias in node.names if alias.name == "delete" and alias.asname)
    return names


class _DeletionFinder(ast.NodeVisitor):
    def __init__(self, delete_names: set[str], docstrings: set[int]):
        self._delete_names = delete_names
        self._docstrings = docstrings
        self._scope: list[str] = []
        self.hits: list[tuple[str, int]] = []

    def _visit_scope(self, node):
        self._scope.append(node.name)
        self.generic_visit(node)
        self._scope.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _visit_scope

    def _hit(self, node: ast.AST) -> None:
        self.hits.append((".".join(self._scope), node.lineno))

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Name) and func.id in self._delete_names:
            self._hit(node)
        elif isinstance(func, ast.Attribute) and func.attr == "delete":
            self._hit(node)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and id(node) not in self._docstrings and DELETING_SQL.search(node.value):
            self._hit(node)


def _deletions(source: str, filename: str) -> list[tuple[str, int]]:
    tree = ast.parse(source, filename=filename)
    if not _references_chunk_table(tree):
        return []
    finder = _DeletionFinder(_delete_aliases(tree), _docstring_nodes(tree))
    finder.visit(tree)
    return finder.hits


def _violations(modules: dict[str, str]) -> list[str]:
    problems = []
    permitted_hits = 0
    for filename, source in sorted(modules.items()):
        for scope, lineno in _deletions(source, filename):
            if filename == PERMITTED_FILE and scope == PERMITTED_SCOPE:
                permitted_hits += 1
            else:
                where = scope or "module"
                problems.append(f"{filename}:{lineno}: deletes chunks outside {PERMITTED_SCOPE} (in {where})")
    if permitted_hits != 1:
        problems.append(f"{PERMITTED_SCOPE} must contain exactly one chunk deletion, found {permitted_hits}")
    return problems


def _repo_modules() -> dict[str, str]:
    return {
        str(path.relative_to(REPO_ROOT)): path.read_text()
        for root in SCANNED_ROOTS
        for path in sorted(root.rglob("*.py"))
    }


def test_only_replace_document_deletes_chunks():
    problems = _violations(_repo_modules())

    assert not problems, "Chunks may only be deleted inside the atomic replace:\n" + "\n".join(problems)


# --- the gate must be able to fail: each bypass below is flagged, the permitted shape is not ----------

PERMITTED_PROVIDER = '''
from sqlalchemy import delete
from app.models.documents import DocumentChunk


class PgVectorStoreProvider:
    def replace_document(self, session, document_uuid):
        """Replace; deleting the previous chunks happens here."""
        session.exec(delete(DocumentChunk).where(DocumentChunk.document_id == document_uuid))
'''

BYPASSES = {
    "aliased import": (
        "from sqlalchemy import delete as remove\nfrom app.models.documents import DocumentChunk\n"
        "def purge(session):\n    session.exec(remove(DocumentChunk))\n"
    ),
    "sqlalchemy.delete": (
        "import sqlalchemy\nfrom app.models.documents import DocumentChunk\n"
        "def purge(session):\n    session.exec(sqlalchemy.delete(DocumentChunk))\n"
    ),
    "attribute model reference": (
        "from sqlalchemy import delete\nfrom app.models import documents as models\n"
        "def purge(session):\n    session.exec(delete(models.DocumentChunk))\n"
    ),
    "query(...).delete()": (
        "from app.models.documents import DocumentChunk\n"
        "def purge(session):\n    session.query(DocumentChunk).delete()\n"
    ),
    "__table__.delete()": (
        "from app.models.documents import DocumentChunk\n"
        "def purge(session):\n    session.exec(DocumentChunk.__table__.delete())\n"
    ),
    "session.delete(obj)": (
        "from app.models.documents import DocumentChunk\n"
        "def purge(session, chunk: DocumentChunk):\n    session.delete(chunk)\n"
    ),
    "raw DELETE string": "def purge(session):\n    session.execute('DELETE FROM document_chunks')\n",
    "raw TRUNCATE string": "def purge(session):\n    session.execute('truncate table document_chunks')\n",
    "f-string DELETE": (
        "def purge(session, doc):\n"
        "    session.execute(f\"DELETE FROM document_chunks WHERE document_id = '{doc}'\")\n"
    ),
    "CTE with DELETE": (
        "def purge(session):\n"
        "    session.execute('WITH gone AS (SELECT id FROM document_chunks) DELETE FROM document_chunks USING gone')\n"
    ),
}


def test_the_permitted_deletion_alone_passes_the_gate():
    assert _violations({PERMITTED_FILE: PERMITTED_PROVIDER}) == []


def test_every_bypass_is_flagged_next_to_the_permitted_deletion():
    for name, source in BYPASSES.items():
        problems = _violations({PERMITTED_FILE: PERMITTED_PROVIDER, "app/services/purge.py": source})

        assert problems, f"bypass not flagged: {name}"


def test_a_second_deletion_in_another_provider_method_is_flagged():
    second = PERMITTED_PROVIDER + (
        "\n    def forget(self, session, document_uuid):\n"
        "        session.exec(delete(DocumentChunk).where(DocumentChunk.document_id == document_uuid))\n"
    )

    assert _violations({PERMITTED_FILE: second})


def test_the_gate_fails_when_the_permitted_deletion_disappears():
    without_delete = PERMITTED_PROVIDER.replace("delete(DocumentChunk)", "select(DocumentChunk)")

    assert _violations({PERMITTED_FILE: without_delete})


def test_unrelated_delete_methods_in_modules_that_never_name_the_chunk_table_are_ignored():
    storage = "class Store:\n    def delete(self, key):\n        self._objects.pop(key)\n\nStore().delete('k')\n"

    assert _violations({PERMITTED_FILE: PERMITTED_PROVIDER, "app/integrations/storage/s3.py": storage}) == []
