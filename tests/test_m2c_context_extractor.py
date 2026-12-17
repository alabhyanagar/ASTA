"""Tests for M2c ASTA-220 deterministic SymbolContextExtractor."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from asta.cli import cli
from asta.context_extractor import SymbolContextExtractor


def test_python_ast_extraction_never_executes_target_code(tmp_path: Path) -> None:
    """Poisoned top-level raises must not trigger because AST extraction never imports code."""
    src = tmp_path / "repo"
    (src / "app").mkdir(parents=True)
    (src / "tests").mkdir(parents=True)

    (src / "app" / "__init__.py").write_text("", encoding="utf-8")
    (src / "app" / "schemas.py").write_text(
        '''
from pydantic import BaseModel

class LoginRequest(BaseModel):
    email: str
    password: str
''',
        encoding="utf-8",
    )
    (src / "app" / "auth.py").write_text(
        '''
raise RuntimeError("MUST NOT BE EXECUTED DURING STATIC EXTRACTION")

from app.schemas import LoginRequest

class AuthRouter:
    """Handles login flows."""

    @app.post("/login")
    async def login_user(payload: LoginRequest) -> dict[str, str]:
        """Authenticate with api_key=sk-secret1234567890."""
        return {"token": "ok"}
''',
        encoding="utf-8",
    )
    (src / "tests" / "test_auth.py").write_text(
        "def test_login_ok():\n    assert True\n", encoding="utf-8"
    )

    extractor = SymbolContextExtractor(src, char_budget=16_000)
    bundle = extractor.extract_bundle(target_files=["app/auth.py", "app/schemas.py"])

    assert len(bundle.modules) == 2
    auth_mod = bundle.modules[0]
    assert auth_mod.language == "python"
    assert "app/schemas.py" in auth_mod.internal_imports
    assert auth_mod.nearest_test_file == "tests/test_auth.py"
    assert "def test_login_ok" in (auth_mod.nearest_test_snippet or "")
    assert any(r.method == "POST" and r.path == "/login" for r in auth_mod.routes)
    assert any(s.name == "AuthRouter.login_user" for s in auth_mod.symbols)
    # Secret canary / token must be redacted cleanly
    dumped = bundle.model_dump_json()
    assert "sk-secret1234567890" not in dumped
    assert "[REDACTED]" in dumped

    schemas_mod = bundle.modules[1]
    assert any(s.name == "LoginRequest" and s.kind == "pydantic" for s in schemas_mod.schemas)


def test_js_and_go_extractors_and_budget_truncation(tmp_path: Path) -> None:
    """JS/TS and Go regex extractors work deterministically under strict char budgets."""
    repo = tmp_path / "poly"
    repo.mkdir()
    (repo / "routes.ts").write_text(
        """
export interface UserDto { id: string; }
export async function fetchUser(id: string): Promise<UserDto> { return { id }; }
app.get('/users/:id', () => {});
""",
        encoding="utf-8",
    )
    (repo / "server.go").write_text(
        """
package main
type HealthResp struct { Ok bool }
func HandleHealth(w int) int { return w }
r.GET("/health", HandleHealth)
""",
        encoding="utf-8",
    )

    bundle = SymbolContextExtractor(repo, char_budget=12_000).extract_bundle()
    langs = {m.language for m in bundle.modules}
    assert {"typescript", "go"}.issubset(langs)

    # Tight budget must omit or truncate cleanly instead of overflowing
    tiny = SymbolContextExtractor(repo, char_budget=450).extract_bundle()
    assert tiny.total_chars <= 450
    assert tiny.omitted_files or any(m.truncated for m in tiny.modules)


def test_inspect_cli_context_flag_outputs_bundle(tmp_path: Path, monkeypatch) -> None:
    """`asta inspect <dir> --context --json` attaches bounded context_bundle."""
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    res = CliRunner().invoke(cli, ["inspect", str(repo), "--context", "--json"])
    assert res.exit_code == 0
    import json

    data = json.loads(res.output)["data"]
    assert "context_bundle" in data
    assert data["context_bundle"]["modules"][0]["symbols"][0]["name"] == "add"


def test_java_and_csharp_context_extraction_and_persistence(tmp_path: Path, monkeypatch) -> None:
    """SymbolContextExtractor covers Java and C# excluding test files, and inspect persists context."""
    from asta.adapters.playwright_crawler import save_page_contexts
    from asta.context_extractor import PageContext
    from asta.inspection import load_project_context

    repo = tmp_path / "poly_jvm_clr"
    (repo / "src" / "main" / "java").mkdir(parents=True)
    (repo / "src" / "test" / "java").mkdir(parents=True)
    (repo / "src" / "App").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (repo / "src" / "main" / "java" / "CalcController.java").write_text(
        """
public class CalcController {
    @GetMapping("/api/calc")
    public int add(int a, int b) {
        return a + b;
    }
}
""",
        encoding="utf-8",
    )
    (repo / "src" / "test" / "java" / "CalcControllerTest.java").write_text(
        "class CalcControllerTest { void testAdd() {} }\n", encoding="utf-8"
    )
    (repo / "src" / "App" / "OrderService.cs").write_text(
        """
public class OrderService {
    [HttpPost("/orders")]
    public string CreateOrder(string item) {
        return item;
    }
}
""",
        encoding="utf-8",
    )
    (repo / "tests" / "OrderServiceTests.cs").write_text(
        "public class OrderServiceTests {}\n", encoding="utf-8"
    )

    bundle = SymbolContextExtractor(repo, char_budget=16_000).extract_bundle()
    langs = {m.language for m in bundle.modules}
    assert {"java", "csharp"}.issubset(langs)
    files = {m.file_path for m in bundle.modules}
    assert "src/test/java/CalcControllerTest.java" not in files
    assert "tests/OrderServiceTests.cs" not in files
    java_mod = next(m for m in bundle.modules if m.language == "java")
    assert java_mod.nearest_test_file == "src/test/java/CalcControllerTest.java"
    assert any(r.method == "GET" and r.path == "/api/calc" for r in java_mod.routes)
    cs_mod = next(m for m in bundle.modules if m.language == "csharp")
    assert cs_mod.nearest_test_file == "tests/OrderServiceTests.cs"
    assert any(r.method == "POST" and r.path == "/orders" for r in cs_mod.routes)

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    add_res = runner.invoke(
        cli, ["project", "add", str(repo), "--confirm-ownership", "--types", "unit", "--json"]
    )
    assert add_res.exit_code == 0, add_res.output
    import json

    proj_id = json.loads(add_res.output)["data"]["project_id"]
    save_page_contexts(tmp_path, proj_id, [PageContext(url="http://localhost:8080/", title="Home", status_code=200)])

    insp = runner.invoke(cli, ["inspect", str(repo), "--context", "--json"])
    assert insp.exit_code == 0, insp.output
    persisted = load_project_context(tmp_path, proj_id)
    assert persisted is not None
    assert len(persisted.pages) == 1
    assert persisted.pages[0].url == "http://localhost:8080/"
