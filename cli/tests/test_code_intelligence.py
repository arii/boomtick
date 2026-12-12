"""Unit tests for AST chunking, BM25 vector store indexing, and code intelligence services."""

import importlib.util
import json
import pytest
from click.testing import CliRunner
from dev_tools.maintenance import maintenance
from dev_tools.services.vector_store import VectorStore
from dev_tools.services.ast_audit import ASTAuditor
from dev_tools.orchestrator import Orchestrator

HAS_TREE_SITTER = (
    importlib.util.find_spec("tree_sitter") is not None
    and importlib.util.find_spec("tree_sitter_typescript") is not None
)


@pytest.mark.skipif(
    not HAS_TREE_SITTER, reason="tree-sitter or tree-sitter-typescript not installed"
)
def test_vector_store_ast_chunking_and_bm25(tmp_path):
    """Test AST chunking of TSX code and incremental BM25 indexing."""
    db_dir = str(tmp_path / "chroma_db")
    vs = VectorStore(persist_directory=db_dir)

    ts_code = """
interface User {
    id: string;
    name: string;
}

export function getUser(id: string): User {
    return { id, name: "Alice" };
}

export const UserCard = ({ user }: { user: User }) => {
    return <div className="card">{user.name}</div>;
};
"""
    chunks = vs.chunk_code_ast(ts_code, "src/components/User.tsx")
    assert len(chunks) >= 2
    assert any("interface User" in c["content"] for c in chunks)
    assert any(
        "function getUser" in c["content"] or "getUser" in c["content"] for c in chunks
    )

    # Test incremental indexing and BM25 index
    ids = vs.add_file_incremental("src/components/User.tsx", ts_code)
    assert len(ids) == len(chunks)

    file_map = {"src/components/User.tsx": ts_code}
    vs.index_files(file_map)

    if vs.is_available():
        results = vs.query("getUser Alice", n_results=2, hybrid=True)
        assert len(results) > 0


@pytest.mark.skipif(
    not HAS_TREE_SITTER, reason="tree-sitter or tree-sitter-typescript not installed"
)
def test_ast_auditor_type_suppression_and_jsx_primitives(tmp_path):
    """Test AST auditor detection of raw JSX primitives and type suppressions."""
    auditor = ASTAuditor(baseline_file=str(tmp_path / "audit-baseline.json"))

    bad_code = """
// @ts-ignore
const x: any = 10;

export function BadComponent() {
    return (
        <div className="flex p-4" style={{ color: "red" }}>
            <span>Raw text</span>
        </div>
    );
}
"""
    findings = auditor.audit_file("src/BadComponent.tsx", bad_code)
    assert any(f["rule"] == "no-ts-suppression" for f in findings)
    assert any(f["rule"] == "no-explicit-any" for f in findings)
    assert any(f["rule"] == "use-approved-primitives" for f in findings)

    # Audit diff against baseline
    res = auditor.audit_diff_against_baseline({"src/BadComponent.tsx": bad_code})
    assert res["status"] == "rejected"
    assert res["total_violations"] > 0


def test_orchestrator_preflight(mocker):
    """Test Orchestrator preflight command aggregation and status."""
    orch = Orchestrator()
    mocker.patch.object(
        orch,
        "doctor_check",
        return_value={"status": "success", "node": "24.16.0", "pnpm": "10.28.2"},
    )
    mocker.patch.object(orch, "get_audit_results", return_value={"violations": {}})
    mocker.patch.object(orch, "detect_conflicts", return_value={})
    mocker.patch.object(orch, "_pnpm_has_script", return_value=True)
    mocker.patch(
        "dev_tools.orchestrator.run_command",
        return_value=mocker.MagicMock(returncode=0, stdout="clean"),
    )

    res = orch.run_preflight(base_branch="main")
    assert res["status"] == "success"
    assert "doctor" in res
    assert res["doctor"]["status"] == "success"
    assert "typecheck" in res
    assert res["typecheck"]["status"] == "success"
    assert "lint" in res
    assert res["lint"]["status"] == "success"
    assert "audit" in res
    assert "overlaps" in res
    assert "merge_simulation" in res
    assert res["merge_simulation"]["status"] == "clean"


def test_orchestrator_preflight_skips_missing_scripts(tmp_path, mocker):
    """Test preflight skips typecheck and lint when not in package.json."""
    pkg_json = tmp_path / "package.json"
    pkg_json.write_text('{"scripts": {"build": "vite build"}}', encoding="utf-8")

    orch = Orchestrator()
    mocker.patch.object(orch, "doctor_check", return_value={"status": "success"})
    mocker.patch.object(orch, "get_audit_results", return_value={"violations": {}})
    mocker.patch.object(orch, "detect_conflicts", return_value={})
    mocker.patch(
        "dev_tools.orchestrator.run_command",
        return_value=mocker.MagicMock(returncode=0, stdout="clean"),
    )

    # Test _pnpm_has_script helper
    assert orch._pnpm_has_script("type-check", cwd=str(tmp_path)) is False
    assert orch._pnpm_has_script("build", cwd=str(tmp_path)) is True

    # Patch working directory to tmp_path
    mocker.patch("os.getcwd", return_value=str(tmp_path))

    res = orch.run_preflight(base_branch="main")
    assert res["status"] == "success"
    assert res["typecheck"] == {
        "status": "skipped",
        "reason": "script not in package.json",
    }
    assert res["lint"] == {"status": "skipped", "reason": "script not in package.json"}


@pytest.mark.parametrize("json_output", [True, False])
@pytest.mark.parametrize(
    "report,exit_code",
    [
        ({"status": "success"}, 0),
        ({}, 0),
        ({"status": "warning", "doctor": {"status": "warning"}}, 0),
        ({"status": "success", "lint": {"status": "skipped"}}, 0),
        ({"status": "error", "lint": {"status": "error", "exit_code": 1}}, 1),
        ({"status": "success", "doctor": {"status": "error"}}, 1),
        ({"status": "success", "overlaps": [{"status": "error"}]}, 1),
    ],
)
def test_preflight_cli_command(mocker, json_output, report, exit_code):
    """Test running the operator preflight job via click runner."""
    mocker.patch(
        "dev_tools.orchestrator.Orchestrator.run_preflight",
        return_value=report,
    )

    runner = CliRunner()
    result = runner.invoke(
        maintenance, ["--json" if json_output else "--no-json", "preflight"]
    )
    assert result.exit_code == exit_code
    if json_output:
        assert json.loads(result.output) == {"status": "success", **report}
    elif exit_code:
        assert "❌ Preflight checks failed." in result.output
        assert "✅" not in result.output
    else:
        assert "✅ Preflight check complete." in result.output
