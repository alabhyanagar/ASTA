"""Deterministic symbol, route, schema, and browser-page context extractor (ASTA-220 / ASTA-224).

Extracts bounded, secret-scrubbed ContextBundle payloads using Python stdlib ``ast``
and deterministic JS/TS/Go regex parsers. Never imports or executes target modules.
Tree-sitter remains intentionally omitted/optional pending ADR-025 license review.
"""

from __future__ import annotations

import ast
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from asta.audit import SecretRedactor

IGNORED_CONTEXT_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".asta",
        "node_modules",
        "dist",
        "build",
        "target",
    }
)

SUPPORTED_EXTENSIONS: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".go": "go",
    ".java": "java",
    ".cs": "csharp",
}

_MAX_SOURCE_FILE_BYTES = 512 * 1024
_MAX_TEST_SNIPPET_CHARS = 1200


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _scrub(text: str) -> str:
    redacted, _ = SecretRedactor.redact_text(text)
    return redacted


class SymbolSignature(BaseModel):
    """Public or top-level code symbol signature extracted statically."""

    model_config = ConfigDict(extra="forbid")

    name: str
    kind: Literal["function", "async_function", "class", "method"]
    signature: str
    return_annotation: str | None = None
    docstring: str | None = None
    decorators: list[str] = Field(default_factory=list)
    line_start: int
    line_end: int


class RouteContract(BaseModel):
    """HTTP or router endpoint discovered statically in source code."""

    model_config = ConfigDict(extra="forbid")

    method: str
    path: str
    handler: str
    framework: str
    source_file: str
    request_schema: str | None = None
    response_schema: str | None = None


class SchemaContract(BaseModel):
    """Structured model/dataclass/interface/struct contract."""

    model_config = ConfigDict(extra="forbid")

    name: str
    kind: Literal["pydantic", "dataclass", "typeddict", "interface", "struct"]
    fields: list[dict[str, str]] = Field(default_factory=list)
    source_file: str


class PageFormField(BaseModel):
    """Single form field observed in live black-box browser DOM inspection."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    input_type: str = "text"
    label: str | None = None
    placeholder: str | None = None
    required: bool = False
    aria_label: str | None = None


class PageFormInfo(BaseModel):
    """HTML form metadata discovered by live Playwright DOM crawl."""

    model_config = ConfigDict(extra="forbid")

    action: str | None = None
    method: str = "GET"
    fields: list[PageFormField] = Field(default_factory=list)
    submit_text: str | None = None


class PageContext(BaseModel):
    """Bounded DOM, form, ARIA, and route summary for a single web page."""

    model_config = ConfigDict(extra="forbid")

    url: str
    title: str | None = None
    status_code: int | None = None
    routes_discovered: list[str] = Field(default_factory=list)
    forms: list[PageFormInfo] = Field(default_factory=list)
    interactive_elements: list[dict[str, str]] = Field(default_factory=list)
    aria_landmarks: list[str] = Field(default_factory=list)
    aria_issues: list[str] = Field(default_factory=list)
    console_errors: list[str] = Field(default_factory=list)
    captured_at: str = Field(default_factory=_utc_now_iso)


class ModuleContext(BaseModel):
    """Bounded deterministic slice for one source module."""

    model_config = ConfigDict(extra="forbid")

    file_path: str
    language: str
    symbols: list[SymbolSignature] = Field(default_factory=list)
    routes: list[RouteContract] = Field(default_factory=list)
    schemas: list[SchemaContract] = Field(default_factory=list)
    internal_imports: list[str] = Field(default_factory=list)
    nearest_test_file: str | None = None
    nearest_test_snippet: str | None = None
    char_count: int = 0
    truncated: bool = False


class ContextBundle(BaseModel):
    """Versioned bounded context payload passed to downstream AI drafting/planning."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    project_id: str | None = None
    char_budget: int = 16_000
    total_chars: int = 0
    modules: list[ModuleContext] = Field(default_factory=list)
    pages: list[PageContext] = Field(default_factory=list)
    omitted_files: list[str] = Field(default_factory=list)
    generated_at: str = Field(default_factory=_utc_now_iso)


def _trim_docstring(raw: str | None) -> str | None:
    if not raw:
        return None
    first_line = " ".join(line.strip() for line in raw.strip().splitlines()[:2]).strip()
    if len(first_line) > 160:
        first_line = first_line[:157] + "..."
    return _scrub(first_line)


def _format_arg_list(args: ast.arguments) -> str:
    parts: list[str] = []
    pos_count = len(args.posonlyargs)
    all_pos = list(args.posonlyargs) + list(args.args)
    defaults_offset = len(all_pos) - len(args.defaults)
    for idx, arg in enumerate(all_pos):
        item = arg.arg
        if arg.annotation is not None:
            item += f": {ast.unparse(arg.annotation)}"
        default_idx = idx - defaults_offset
        if default_idx >= 0:
            try:
                item += f" = {ast.unparse(args.defaults[default_idx])}"
            except Exception:
                item += " = ..."
        parts.append(item)
        if pos_count and idx + 1 == pos_count:
            parts.append("/")
    if args.vararg is not None:
        v = f"*{args.vararg.arg}"
        if args.vararg.annotation is not None:
            v += f": {ast.unparse(args.vararg.annotation)}"
        parts.append(v)
    elif args.kwonlyargs:
        parts.append("*")
    for idx, kw in enumerate(args.kwonlyargs):
        item = kw.arg
        if kw.annotation is not None:
            item += f": {ast.unparse(kw.annotation)}"
        if idx < len(args.kw_defaults) and args.kw_defaults[idx] is not None:
            try:
                item += f" = {ast.unparse(args.kw_defaults[idx])}"  # type: ignore[arg-type]
            except Exception:
                item += " = ..."
        parts.append(item)
    if args.kwarg is not None:
        k = f"**{args.kwarg.arg}"
        if args.kwarg.annotation is not None:
            k += f": {ast.unparse(args.kwarg.annotation)}"
        parts.append(k)
    return ", ".join(parts)


def _safe_str_constant(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


class SymbolContextExtractor:
    """Deterministic multi-language context extractor obeying strict character budgets."""

    def __init__(self, source_root: Path, *, char_budget: int = 16_000) -> None:
        self.source_root = Path(source_root).resolve()
        if char_budget < 256:
            raise ValueError("char_budget must be >= 256")
        self.char_budget = int(char_budget)

    def extract_bundle(
        self,
        *,
        target_files: list[str] | None = None,
        project_id: str | None = None,
        pages: list[PageContext] | None = None,
    ) -> ContextBundle:
        """Extract bounded ModuleContext slices ordered deterministically."""
        candidate_files = self._discover_files(target_files)
        raw_modules: list[ModuleContext] = []
        for rel_path in candidate_files:
            mod = self._extract_module(rel_path)
            if mod is not None:
                raw_modules.append(mod)

        # Enforce strict character budget cleanly across modules
        remaining = self.char_budget
        included: list[ModuleContext] = []
        omitted: list[str] = []
        total_chars = 0

        for mod in raw_modules:
            serialized_len = len(mod.model_dump_json())
            if serialized_len <= remaining:
                mod.char_count = serialized_len
                included.append(mod)
                remaining -= serialized_len
                total_chars += serialized_len
                continue

            shrunk = self._shrink_module_to_budget(mod, remaining)
            if shrunk is not None:
                shrunk_len = len(shrunk.model_dump_json())
                shrunk.char_count = shrunk_len
                included.append(shrunk)
                remaining = max(0, remaining - shrunk_len)
                total_chars += shrunk_len
            else:
                omitted.append(mod.file_path)

        return ContextBundle(
            project_id=project_id,
            char_budget=self.char_budget,
            total_chars=total_chars,
            modules=included,
            pages=list(pages or []),
            omitted_files=omitted,
        )

    def _discover_files(self, target_files: list[str] | None) -> list[str]:
        if not self.source_root.exists() or not self.source_root.is_dir():
            return []

        if target_files:
            resolved: list[str] = []
            for raw in target_files:
                candidate = (self.source_root / raw).resolve()
                try:
                    rel = candidate.relative_to(self.source_root)
                except ValueError:
                    continue
                if candidate.is_file() and candidate.suffix.lower() in SUPPORTED_EXTENSIONS:
                    posix = rel.as_posix()
                    if posix not in resolved:
                        resolved.append(posix)
            return resolved

        non_tests: list[str] = []
        for path in sorted(self.source_root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue
            rel = path.relative_to(self.source_root)
            if any(part in IGNORED_CONTEXT_DIRS for part in rel.parts):
                continue
            name_lower = path.name.lower()
            if (
                name_lower.startswith("test_")
                or ".test." in name_lower
                or ".spec." in name_lower
                or name_lower.endswith("_test.go")
                or name_lower.endswith("_test.py")
                or name_lower.endswith(("test.java", "tests.java", "it.java", "test.cs", "tests.cs"))
            ):
                continue
            non_tests.append(rel.as_posix())
        return non_tests

    def _shrink_module_to_budget(self, mod: ModuleContext, budget: int) -> ModuleContext | None:
        if budget < 220:
            return None
        shrunk = mod.model_copy(deep=True)
        shrunk.truncated = True
        if shrunk.nearest_test_snippet:
            shrunk.nearest_test_snippet = None
            if len(shrunk.model_dump_json()) <= budget:
                return shrunk
        while shrunk.symbols and len(shrunk.model_dump_json()) > budget:
            shrunk.symbols.pop()
        if len(shrunk.model_dump_json()) <= budget:
            return shrunk
        return None

    def _extract_module(self, rel_posix: str) -> ModuleContext | None:
        abs_path = (self.source_root / rel_posix).resolve()
        try:
            if abs_path.is_symlink():
                return None
            if abs_path.stat().st_size > _MAX_SOURCE_FILE_BYTES:
                return None
            source_text = abs_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None

        lang = SUPPORTED_EXTENSIONS.get(abs_path.suffix.lower(), "unknown")
        nearest_test_file, nearest_test_snippet = self._find_nearest_test(abs_path, rel_posix)

        if lang == "python":
            return self._extract_python_module(
                rel_posix, source_text, nearest_test_file, nearest_test_snippet
            )
        if lang in {"javascript", "typescript"}:
            return self._extract_js_module(
                rel_posix, lang, source_text, nearest_test_file, nearest_test_snippet
            )
        if lang == "go":
            return self._extract_go_module(
                rel_posix, source_text, nearest_test_file, nearest_test_snippet
            )
        if lang == "java":
            return self._extract_java_module(
                rel_posix, source_text, nearest_test_file, nearest_test_snippet
            )
        if lang == "csharp":
            return self._extract_csharp_module(
                rel_posix, source_text, nearest_test_file, nearest_test_snippet
            )
        return None

    def _find_nearest_test(
        self, abs_path: Path, rel_posix: str
    ) -> tuple[str | None, str | None]:
        stem = abs_path.stem
        candidates: list[Path] = []
        if abs_path.suffix == ".py":
            for pattern in (f"test_{stem}.py", f"{stem}_test.py"):
                for match in sorted(self.source_root.rglob(pattern)):
                    rel = match.relative_to(self.source_root)
                    if not any(p in IGNORED_CONTEXT_DIRS for p in rel.parts):
                        candidates.append(match)
        elif abs_path.suffix in {".js", ".jsx", ".ts", ".tsx"}:
            for ext in (".test.ts", ".test.tsx", ".test.js", ".test.jsx", ".spec.ts", ".spec.js"):
                for match in sorted(self.source_root.rglob(f"{stem}{ext}")):
                    rel = match.relative_to(self.source_root)
                    if not any(p in IGNORED_CONTEXT_DIRS for p in rel.parts):
                        candidates.append(match)
        elif abs_path.suffix == ".go":
            sibling = abs_path.with_name(f"{stem}_test.go")
            if sibling.is_file():
                candidates.append(sibling)
        elif abs_path.suffix == ".java":
            for pattern in (f"{stem}Test.java", f"{stem}Tests.java", f"{stem}IT.java"):
                for match in sorted(self.source_root.rglob(pattern)):
                    rel = match.relative_to(self.source_root)
                    if not any(p in IGNORED_CONTEXT_DIRS for p in rel.parts):
                        candidates.append(match)
        elif abs_path.suffix == ".cs":
            for pattern in (f"{stem}Test.cs", f"{stem}Tests.cs"):
                for match in sorted(self.source_root.rglob(pattern)):
                    rel = match.relative_to(self.source_root)
                    if not any(p in IGNORED_CONTEXT_DIRS for p in rel.parts):
                        candidates.append(match)

        if not candidates:
            return None, None
        chosen = candidates[0]
        rel_test = chosen.relative_to(self.source_root).as_posix()
        if rel_test == rel_posix:
            return None, None
        try:
            text = chosen.read_text(encoding="utf-8", errors="ignore")[:_MAX_TEST_SNIPPET_CHARS]
            return rel_test, _scrub(text)
        except OSError:
            return rel_test, None

    def _extract_python_module(
        self,
        rel_posix: str,
        source_text: str,
        nearest_test_file: str | None,
        nearest_test_snippet: str | None,
    ) -> ModuleContext:
        try:
            tree = ast.parse(source_text, filename=rel_posix)
        except SyntaxError:
            return ModuleContext(
                file_path=rel_posix,
                language="python",
                nearest_test_file=nearest_test_file,
                nearest_test_snippet=nearest_test_snippet,
                truncated=True,
            )

        symbols: list[SymbolSignature] = []
        routes: list[RouteContract] = []
        schemas: list[SchemaContract] = []
        internal_imports: list[str] = []

        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mapped = self._map_python_import_to_file(alias.name, rel_posix)
                    if mapped and mapped not in internal_imports:
                        internal_imports.append(mapped)
            elif isinstance(node, ast.ImportFrom):
                mod_name = node.module or ""
                if node.level > 0:
                    mapped = self._map_relative_python_import(node.level, mod_name, rel_posix)
                else:
                    mapped = self._map_python_import_to_file(mod_name, rel_posix)
                if mapped and mapped not in internal_imports:
                    internal_imports.append(mapped)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("_") and not _has_route_decorator(node):
                    continue
                sig = _build_python_fn_signature(node)
                symbols.append(sig)
                routes.extend(_extract_python_routes(node, rel_posix))
            elif isinstance(node, ast.ClassDef):
                if node.name.startswith("_"):
                    continue
                symbols.append(
                    SymbolSignature(
                        name=node.name,
                        kind="class",
                        signature=f"class {node.name}",
                        docstring=_trim_docstring(ast.get_docstring(node)),
                        decorators=[_safe_unparse(d) for d in node.decorator_list],
                        line_start=node.lineno,
                        line_end=getattr(node, "end_lineno", node.lineno),
                    )
                )
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if child.name.startswith("_") and child.name != "__init__":
                            continue
                        msig = _build_python_fn_signature(child, prefix=f"{node.name}.")
                        msig.kind = "method"
                        symbols.append(msig)
                        routes.extend(_extract_python_routes(child, rel_posix))
                schema = _extract_python_schema(node, rel_posix)
                if schema is not None:
                    schemas.append(schema)

        return ModuleContext(
            file_path=rel_posix,
            language="python",
            symbols=symbols,
            routes=routes,
            schemas=schemas,
            internal_imports=internal_imports,
            nearest_test_file=nearest_test_file,
            nearest_test_snippet=nearest_test_snippet,
        )

    def _map_python_import_to_file(self, module_name: str, _current_rel: str) -> str | None:
        if not module_name:
            return None
        parts = module_name.split(".")
        candidates = [
            Path(*parts).with_suffix(".py"),
            Path(*parts) / "__init__.py",
        ]
        for cand in candidates:
            if (self.source_root / cand).is_file():
                return cand.as_posix()
        return None

    def _map_relative_python_import(
        self, level: int, module_name: str, current_rel: str
    ) -> str | None:
        cur_parent = Path(current_rel).parent
        anchor = cur_parent
        for _ in range(max(0, level - 1)):
            anchor = anchor.parent
        rel_parts = [p for p in module_name.split(".") if p] if module_name else []
        candidates = [
            (anchor / Path(*rel_parts)).with_suffix(".py") if rel_parts else None,
            (anchor / Path(*rel_parts) / "__init__.py") if rel_parts else (anchor / "__init__.py"),
        ]
        for cand in candidates:
            if cand is not None and (self.source_root / cand).is_file():
                return cand.as_posix()
        return None

    def _extract_js_module(
        self,
        rel_posix: str,
        lang: str,
        source_text: str,
        nearest_test_file: str | None,
        nearest_test_snippet: str | None,
    ) -> ModuleContext:
        symbols: list[SymbolSignature] = []
        routes: list[RouteContract] = []
        schemas: list[SchemaContract] = []
        internal_imports: list[str] = []

        lines = source_text.splitlines()
        export_fn_re = re.compile(
            r"^\s*export\s+(?:default\s+)?(async\s+)?function\s+([A-Za-z_]\w*)\s*\(([^)]*)\)(?:\s*:\s*([^{;]+))?"
        )
        export_const_fn_re = re.compile(
            r"^\s*export\s+(?:const|let)\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*(?::\s*([^=]+))?\s*=>"
        )
        export_class_re = re.compile(r"^\s*export\s+(?:default\s+)?class\s+([A-Za-z_]\w*)")
        interface_re = re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_]\w*)\s*\{")
        import_re = re.compile(r"""import\s+.*?\s+from\s+['"](\.[^'"]+)['"]""")
        route_re = re.compile(
            r"""\b(?:app|router|fastify)\.(get|post|put|patch|delete)\(\s*['"]([^'"]+)['"]""",
            re.IGNORECASE,
        )

        for idx, line in enumerate(lines, start=1):
            if m := import_re.search(line):
                mapped = _resolve_relative_js_import(self.source_root, rel_posix, m.group(1))
                if mapped and mapped not in internal_imports:
                    internal_imports.append(mapped)
            if m := export_fn_re.match(line):
                is_async, name, params, ret = m.groups()
                symbols.append(
                    SymbolSignature(
                        name=name,
                        kind="async_function" if is_async else "function",
                        signature=_scrub(f"{'async ' if is_async else ''}function {name}({params.strip()})"),
                        return_annotation=ret.strip() if ret else None,
                        line_start=idx,
                        line_end=idx,
                    )
                )
            elif m := export_const_fn_re.match(line):
                name, params, ret = m.groups()
                symbols.append(
                    SymbolSignature(
                        name=name,
                        kind="function",
                        signature=_scrub(f"const {name} = ({params.strip()}) => ..."),
                        return_annotation=ret.strip() if ret else None,
                        line_start=idx,
                        line_end=idx,
                    )
                )
            elif m := export_class_re.match(line):
                symbols.append(
                    SymbolSignature(
                        name=m.group(1),
                        kind="class",
                        signature=f"class {m.group(1)}",
                        line_start=idx,
                        line_end=idx,
                    )
                )
            elif m := interface_re.match(line):
                schemas.append(SchemaContract(name=m.group(1), kind="interface", source_file=rel_posix))
            if m := route_re.search(line):
                routes.append(
                    RouteContract(
                        method=m.group(1).upper(),
                        path=m.group(2),
                        handler=f"{rel_posix}:L{idx}",
                        framework="express",
                        source_file=rel_posix,
                    )
                )

        return ModuleContext(
            file_path=rel_posix,
            language=lang,
            symbols=symbols,
            routes=routes,
            schemas=schemas,
            internal_imports=internal_imports,
            nearest_test_file=nearest_test_file,
            nearest_test_snippet=nearest_test_snippet,
        )

    def _extract_go_module(
        self,
        rel_posix: str,
        source_text: str,
        nearest_test_file: str | None,
        nearest_test_snippet: str | None,
    ) -> ModuleContext:
        symbols: list[SymbolSignature] = []
        routes: list[RouteContract] = []
        schemas: list[SchemaContract] = []

        func_re = re.compile(r"^func\s+(?:\([^)]*\)\s+)?([A-Z]\w*)\s*\(([^)]*)\)\s*([^{]*)")
        struct_re = re.compile(r"^type\s+([A-Z]\w*)\s+(struct|interface)\s*\{")
        route_re = re.compile(
            r'\.(HandleFunc|Get|Post|Put|Delete|Patch|GET|POST|PUT|DELETE)\(\s*"([^"]+)"'
        )

        for idx, line in enumerate(source_text.splitlines(), start=1):
            if m := func_re.match(line):
                name, params, ret = m.groups()
                symbols.append(
                    SymbolSignature(
                        name=name,
                        kind="function",
                        signature=_scrub(f"func {name}({params.strip()})"),
                        return_annotation=ret.strip() or None,
                        line_start=idx,
                        line_end=idx,
                    )
                )
            elif m := struct_re.match(line):
                name, kind = m.groups()
                schemas.append(
                    SchemaContract(
                        name=name,
                        kind="struct" if kind == "struct" else "interface",
                        source_file=rel_posix,
                    )
                )
            if m := route_re.search(line):
                verb, path = m.groups()
                routes.append(
                    RouteContract(
                        method="ANY" if verb == "HandleFunc" else verb.upper(),
                        path=path,
                        handler=f"{rel_posix}:L{idx}",
                        framework="go_http",
                        source_file=rel_posix,
                    )
                )

        return ModuleContext(
            file_path=rel_posix,
            language="go",
            symbols=symbols,
            routes=routes,
            schemas=schemas,
            nearest_test_file=nearest_test_file,
            nearest_test_snippet=nearest_test_snippet,
        )

    def _extract_java_module(
        self,
        rel_posix: str,
        source_text: str,
        nearest_test_file: str | None,
        nearest_test_snippet: str | None,
    ) -> ModuleContext:
        symbols: list[SymbolSignature] = []
        routes: list[RouteContract] = []
        schemas: list[SchemaContract] = []

        type_re = re.compile(
            r"^(?:public\s+|protected\s+)?(?:abstract\s+|final\s+|static\s+)*(class|interface|record)\s+([A-Za-z_]\w*)"
        )
        method_re = re.compile(
            r"^\s*(?:public|protected)\s+(?:static\s+|final\s+|synchronized\s+)*([A-Za-z_][\w<>\[\], ?.]*?)\s+([A-Za-z_]\w*)\s*\(([^)]*)\)"
        )
        route_re = re.compile(
            r"@(GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|RequestMapping)\s*\(\s*(?:value\s*=\s*)?[\"']([^\"']+)[\"']"
        )

        current_type = ""
        for idx, raw_line in enumerate(source_text.splitlines(), start=1):
            line = raw_line.strip()
            if m := route_re.search(line):
                ann, path = m.groups()
                verb = "ANY" if ann == "RequestMapping" else ann.replace("Mapping", "").upper()
                routes.append(
                    RouteContract(
                        method=verb,
                        path=path,
                        handler=f"{rel_posix}:L{idx}",
                        framework="spring",
                        source_file=rel_posix,
                    )
                )
            elif m := type_re.match(line):
                kind_kw, tname = m.groups()
                current_type = tname
                symbols.append(
                    SymbolSignature(
                        name=tname,
                        kind="class",
                        signature=_scrub(f"{kind_kw} {tname}"),
                        line_start=idx,
                        line_end=idx,
                    )
                )
                if kind_kw in {"interface", "record"}:
                    schemas.append(
                        SchemaContract(
                            name=tname,
                            kind="interface" if kind_kw == "interface" else "struct",
                            source_file=rel_posix,
                        )
                    )
            elif (m := method_re.match(raw_line)) and m.group(2) not in {"if", "for", "while", "switch", "catch"}:
                ret_type, name, params = m.groups()
                full_name = f"{current_type}.{name}" if current_type else name
                symbols.append(
                    SymbolSignature(
                        name=full_name,
                        kind="method" if current_type else "function",
                        signature=_scrub(f"{ret_type.strip()} {full_name}({params.strip()})"),
                        return_annotation=ret_type.strip() or None,
                        line_start=idx,
                        line_end=idx,
                    )
                )

        return ModuleContext(
            file_path=rel_posix,
            language="java",
            symbols=symbols,
            routes=routes,
            schemas=schemas,
            nearest_test_file=nearest_test_file,
            nearest_test_snippet=nearest_test_snippet,
        )

    def _extract_csharp_module(
        self,
        rel_posix: str,
        source_text: str,
        nearest_test_file: str | None,
        nearest_test_snippet: str | None,
    ) -> ModuleContext:
        symbols: list[SymbolSignature] = []
        routes: list[RouteContract] = []
        schemas: list[SchemaContract] = []

        type_re = re.compile(
            r"^(?:public|internal|protected)\s+(?:abstract\s+|sealed\s+|static\s+|partial\s+)*(class|interface|record|struct)\s+([A-Za-z_]\w*)"
        )
        method_re = re.compile(
            r"^\s*(?:public|internal|protected)\s+(?:static\s+|async\s+|virtual\s+|override\s+)*([A-Za-z_][\w<>\[\], ?.]*?)\s+([A-Za-z_]\w*)\s*\(([^)]*)\)"
        )
        route_re = re.compile(
            r"\[(HttpGet|HttpPost|HttpPut|HttpDelete|HttpPatch|Route)\s*(?:\(\s*[\"']([^\"']*)[\"']\s*\))?\]"
        )

        current_type = ""
        for idx, raw_line in enumerate(source_text.splitlines(), start=1):
            line = raw_line.strip()
            if m := route_re.search(line):
                attr, path = m.groups()
                verb = "ANY" if attr == "Route" else attr.replace("Http", "").upper()
                routes.append(
                    RouteContract(
                        method=verb,
                        path=path or "/",
                        handler=f"{rel_posix}:L{idx}",
                        framework="aspnet",
                        source_file=rel_posix,
                    )
                )
            elif m := type_re.match(line):
                kind_kw, tname = m.groups()
                current_type = tname
                symbols.append(
                    SymbolSignature(
                        name=tname,
                        kind="class",
                        signature=_scrub(f"{kind_kw} {tname}"),
                        line_start=idx,
                        line_end=idx,
                    )
                )
                if kind_kw in {"interface", "record", "struct"}:
                    schemas.append(
                        SchemaContract(
                            name=tname,
                            kind="interface" if kind_kw == "interface" else "struct",
                            source_file=rel_posix,
                        )
                    )
            elif (m := method_re.match(raw_line)) and m.group(2) not in {"if", "for", "while", "switch", "catch"}:
                ret_type, name, params = m.groups()
                full_name = f"{current_type}.{name}" if current_type else name
                symbols.append(
                    SymbolSignature(
                        name=full_name,
                        kind="method" if current_type else "function",
                        signature=_scrub(f"{ret_type.strip()} {full_name}({params.strip()})"),
                        return_annotation=ret_type.strip() or None,
                        line_start=idx,
                        line_end=idx,
                    )
                )

        return ModuleContext(
            file_path=rel_posix,
            language="csharp",
            symbols=symbols,
            routes=routes,
            schemas=schemas,
            nearest_test_file=nearest_test_file,
            nearest_test_snippet=nearest_test_snippet,
        )


def _safe_unparse(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        return "<expr>"


def _build_python_fn_signature(
    node: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str = ""
) -> SymbolSignature:
    is_async = isinstance(node, ast.AsyncFunctionDef)
    kw = "async def" if is_async else "def"
    arg_str = _format_arg_list(node.args)
    ret = _safe_unparse(node.returns) if node.returns is not None else None
    sig = f"{kw} {prefix}{node.name}({arg_str})" + (f" -> {ret}" if ret else "")
    return SymbolSignature(
        name=f"{prefix}{node.name}",
        kind="async_function" if is_async else "function",
        signature=_scrub(sig),
        return_annotation=ret,
        docstring=_trim_docstring(ast.get_docstring(node)),
        decorators=[_safe_unparse(d) for d in node.decorator_list],
        line_start=node.lineno,
        line_end=getattr(node, "end_lineno", node.lineno),
    )


def _has_route_decorator(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return bool(_extract_python_routes(node, ""))


def _extract_python_routes(
    node: ast.FunctionDef | ast.AsyncFunctionDef, source_file: str
) -> list[RouteContract]:
    routes: list[RouteContract] = []
    http_verbs = {"get", "post", "put", "patch", "delete", "options", "head"}
    for dec in node.decorator_list:
        if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
            continue
        attr = dec.func.attr.lower()
        path = _safe_str_constant(dec.args[0]) if dec.args else None
        if not path:
            for kw in dec.keywords:
                if kw.arg in {"path", "rule"}:
                    path = _safe_str_constant(kw.value)
        if not path:
            continue
        if attr in http_verbs:
            routes.append(
                RouteContract(
                    method=attr.upper(),
                    path=path,
                    handler=node.name,
                    framework="fastapi",
                    source_file=source_file,
                )
            )
        elif attr in {"route", "api_route"}:
            routes.append(
                RouteContract(
                    method="ANY",
                    path=path,
                    handler=node.name,
                    framework="flask",
                    source_file=source_file,
                )
            )
    return routes


def _extract_python_schema(node: ast.ClassDef, source_file: str) -> SchemaContract | None:
    base_names = {_safe_unparse(b).split(".")[-1] for b in node.bases}
    dec_names = {_safe_unparse(d).split("(")[0].split(".")[-1] for d in node.decorator_list}
    kind: Literal["pydantic", "dataclass", "typeddict"] | None = None
    if "BaseModel" in base_names:
        kind = "pydantic"
    elif "dataclass" in dec_names:
        kind = "dataclass"
    elif "TypedDict" in base_names:
        kind = "typeddict"
    if kind is None:
        return None
    fields: list[dict[str, str]] = []
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            if not stmt.target.id.startswith("_"):
                fields.append(
                    {"name": stmt.target.id, "type": _safe_unparse(stmt.annotation)}
                )
    return SchemaContract(name=node.name, kind=kind, fields=fields, source_file=source_file)


def _resolve_relative_js_import(
    source_root: Path, current_rel: str, spec: str
) -> str | None:
    cur_dir = (source_root / current_rel).parent
    target = (cur_dir / spec).resolve()
    candidates = [
        target,
        *(target.with_suffix(ext) for ext in (".ts", ".tsx", ".js", ".jsx")),
        *(target / f"index{ext}" for ext in (".ts", ".tsx", ".js", ".jsx")),
    ]
    for cand in candidates:
        if cand.is_file():
            try:
                return cand.relative_to(source_root).as_posix()
            except ValueError:
                return None
    return None
