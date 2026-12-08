"""Tests for Tree-sitter parsing, symbol extraction, line accuracy, and syntax error handling."""

import pytest

from app.ingestion.chunk_extractor import extract_code_chunks
from app.ingestion.code_parser import DEFAULT_PARSER_REGISTRY, parse_source_bytes


def test_python_extracts_multiline_functions_classes_decorators_and_nested_methods() -> None:
    """Python extractor should capture functions, classes, nested methods, and exact 1-based lines."""
    source = (
        "def top_level(x: int) -> int:\n"
        "    total = x + 1\n"
        "    return total\n"
        "\n"
        "@dataclass\n"
        "class Service:\n"
        "    def run(self) -> str:\n"
        "        def helper() -> str:\n"
        "            return 'ok'\n"
        "        return helper()\n"
    )
    content = source.encode("utf-8")
    parsed = parse_source_bytes(
        content,
        relative_path="app/service.py",
        language="python",
        grammar_key="python",
    )
    assert not parsed.has_syntax_error

    chunks = extract_code_chunks(
        parsed,
        content,
        repository_id="repo-1",
        relative_path="app/service.py",
    )

    by_name = {c.symbol_name: c for c in chunks}
    assert set(by_name.keys()) == {"top_level", "Service", "run", "helper"}

    assert by_name["top_level"].symbol_type == "function"
    assert by_name["top_level"].start_line == 1
    assert by_name["top_level"].end_line == 3
    assert by_name["top_level"].parent_symbol is None

    assert by_name["Service"].symbol_type == "class"
    assert by_name["Service"].start_line == 5
    assert by_name["Service"].end_line == 10

    assert by_name["run"].symbol_type == "method"
    assert by_name["run"].parent_symbol == "Service"
    assert by_name["run"].start_line == 7
    assert by_name["run"].end_line == 10

    assert by_name["helper"].symbol_type == "function"
    assert by_name["helper"].parent_symbol == "Service.run"
    assert by_name["helper"].start_line == 8
    assert by_name["helper"].end_line == 9


def test_javascript_and_typescript_extract_functions_classes_and_types() -> None:
    """JS and TS extractors should capture classes, methods, arrow functions, and TS declarations."""
    js_src = (
        "export class Client {\n"
        "  fetchData() {\n"
        "    return 42;\n"
        "  }\n"
        "}\n"
        "const compute = (n) => n * 2;\n"
    ).encode("utf-8")
    js_parsed = parse_source_bytes(
        js_src, relative_path="src/client.js", language="javascript", grammar_key="javascript"
    )
    js_chunks = extract_code_chunks(
        js_parsed, js_src, repository_id="repo-1", relative_path="src/client.js"
    )
    js_by_name = {c.symbol_name: c for c in js_chunks}
    assert js_by_name["Client"].symbol_type == "class"
    assert js_by_name["fetchData"].symbol_type == "method"
    assert js_by_name["fetchData"].parent_symbol == "Client"
    assert js_by_name["compute"].symbol_type == "function"

    ts_src = (
        "export interface RepoInfo {\n"
        "  name: string;\n"
        "}\n"
        "export type RepoId = string;\n"
        "export enum Status { Active }\n"
        "export function summarize(id: RepoId): string {\n"
        "  return id;\n"
        "}\n"
    ).encode("utf-8")
    ts_parsed = parse_source_bytes(
        ts_src, relative_path="src/types.ts", language="typescript", grammar_key="typescript"
    )
    ts_chunks = extract_code_chunks(
        ts_parsed, ts_src, repository_id="repo-1", relative_path="src/types.ts"
    )
    ts_by_name = {c.symbol_name: c for c in ts_chunks}
    assert ts_by_name["RepoInfo"].symbol_type == "interface"
    assert ts_by_name["RepoId"].symbol_type == "type_alias"
    assert ts_by_name["Status"].symbol_type == "enum"
    assert ts_by_name["summarize"].symbol_type == "function"
    assert ts_by_name["summarize"].start_line == 6
    assert ts_by_name["summarize"].end_line == 8


def test_java_c_and_cpp_extract_symbols_accurately() -> None:
    """Java, C, and C++ grammars should extract classes, structs, functions, and methods."""
    java_src = (
        "public class Calculator {\n"
        "    public Calculator() {}\n"
        "    public int add(int a, int b) {\n"
        "        return a + b;\n"
        "    }\n"
        "}\n"
    ).encode("utf-8")
    java_parsed = parse_source_bytes(
        java_src, relative_path="Calculator.java", language="java", grammar_key="java"
    )
    java_chunks = extract_code_chunks(
        java_parsed, java_src, repository_id="repo-1", relative_path="Calculator.java"
    )
    java_names = {(c.symbol_name, c.symbol_type, c.parent_symbol) for c in java_chunks}
    assert ("Calculator", "class", None) in java_names
    assert ("Calculator", "constructor", "Calculator") in java_names
    assert ("add", "method", "Calculator") in java_names

    c_src = (
        "struct Node {\n"
        "    int value;\n"
        "};\n"
        "int sum(int a, int b) {\n"
        "    return a + b;\n"
        "}\n"
    ).encode("utf-8")
    c_parsed = parse_source_bytes(c_src, relative_path="math.c", language="c", grammar_key="c")
    c_chunks = extract_code_chunks(c_parsed, c_src, repository_id="repo-1", relative_path="math.c")
    c_by_name = {c.symbol_name: c for c in c_chunks}
    assert c_by_name["Node"].symbol_type == "struct"
    assert c_by_name["sum"].symbol_type == "function"
    assert c_by_name["sum"].start_line == 4
    assert c_by_name["sum"].end_line == 6

    cpp_src = (
        "namespace engine {\n"
        "class Runner {\n"
        "public:\n"
        "    int execute() {\n"
        "        return 0;\n"
        "    }\n"
        "};\n"
        "}\n"
    ).encode("utf-8")
    cpp_parsed = parse_source_bytes(
        cpp_src, relative_path="runner.cpp", language="cpp", grammar_key="cpp"
    )
    cpp_chunks = extract_code_chunks(
        cpp_parsed, cpp_src, repository_id="repo-1", relative_path="runner.cpp"
    )
    cpp_names = {(c.symbol_name, c.symbol_type, c.parent_symbol) for c in cpp_chunks}
    assert ("engine", "namespace", None) in cpp_names
    assert ("Runner", "class", "engine") in cpp_names
    assert ("execute", "method", "engine::Runner") in cpp_names


def test_syntax_errors_are_reported_gracefully_without_crashing() -> None:
    """Files with syntax errors should record ParsingErrorDetail while preserving valid symbols."""
    broken_py = (
        "def valid_fn():\n"
        "    return 1\n"
        "\n"
        "def broken(:\n"
        "    pass\n"
    ).encode("utf-8")
    parsed = parse_source_bytes(
        broken_py,
        relative_path="broken.py",
        language="python",
        grammar_key="python",
    )

    assert parsed.has_syntax_error is True
    assert len(parsed.syntax_errors) >= 1
    assert parsed.syntax_errors[0].relative_path == "broken.py"
    assert parsed.syntax_errors[0].line is not None and parsed.syntax_errors[0].line >= 1

    chunks = extract_code_chunks(
        parsed, broken_py, repository_id="repo-1", relative_path="broken.py"
    )
    assert any(c.symbol_name == "valid_fn" for c in chunks)


def test_unsupported_grammar_raises_key_error() -> None:
    """Registry should reject unregistered grammar keys cleanly."""
    assert not DEFAULT_PARSER_REGISTRY.supports("cobol")
    with pytest.raises(KeyError):
        parse_source_bytes(
            b"DISPLAY 'HI'.",
            relative_path="prog.cbl",
            language="cobol",
            grammar_key="cobol",
        )
