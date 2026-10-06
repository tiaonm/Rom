"""Generate deterministic API and database contract snapshots from source.

This tool deliberately uses Python's AST instead of importing the application.
That keeps contract checks fast and prevents CI from creating databases, logs,
or Windows automation processes as a side effect.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import Any, Iterable


BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_ROOT.parent
BASELINE_ROOT = PROJECT_ROOT / "docs" / "baselines"
API_BASELINE = BASELINE_ROOT / "api_routes.json"
DATABASE_BASELINE = BASELINE_ROOT / "database_schema.json"
TASK_KERNEL_BASELINE = BASELINE_ROOT / "task_kernel_schema.json"
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def _python_files() -> Iterable[Path]:
    for path in sorted(BACKEND_ROOT.rglob("*.py")):
        if "tests" not in path.parts and "__pycache__" not in path.parts:
            yield path


def _relative(path: Path) -> str:
    return path.relative_to(PROJECT_ROOT).as_posix()


def build_api_snapshot() -> dict[str, Any]:
    routes = []
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                    continue
                owner = decorator.func.value
                method = decorator.func.attr
                if not isinstance(owner, ast.Name) or owner.id not in {"app", "router"}:
                    continue
                if method not in HTTP_METHODS or not decorator.args:
                    continue
                route_path = decorator.args[0]
                if not isinstance(route_path, ast.Constant) or not isinstance(route_path.value, str):
                    raise ValueError(f"Route path must be a string literal: {path}:{node.lineno}")
                routes.append(
                    {
                        "method": method.upper(),
                        "path": route_path.value,
                        "handler": node.name,
                        "module": _relative(path),
                    }
                )
    routes.sort(key=lambda route: (route["path"], route["method"], route["module"], route["handler"]))
    identities = {(route["method"], route["path"]) for route in routes}
    if len(identities) != len(routes):
        raise ValueError("Duplicate HTTP method/path pairs found while generating API baseline")
    return {"format_version": 1, "route_count": len(routes), "routes": routes}


def _expression(node: ast.AST) -> str:
    return ast.unparse(node)


def build_database_snapshot() -> dict[str, Any]:
    model_path = BACKEND_ROOT / "database" / "data_access.py"
    tree = ast.parse(model_path.read_text(encoding="utf-8-sig"), filename=str(model_path))
    tables = []
    for class_node in tree.body:
        if not isinstance(class_node, ast.ClassDef):
            continue
        table_name = None
        columns = []
        for statement in class_node.body:
            if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
                continue
            target = statement.targets[0]
            if not isinstance(target, ast.Name):
                continue
            if target.id == "__tablename__" and isinstance(statement.value, ast.Constant):
                table_name = statement.value.value
                continue
            value = statement.value
            if not isinstance(value, ast.Call) or not isinstance(value.func, ast.Name) or value.func.id != "Column":
                continue
            if not value.args:
                raise ValueError(f"Column without a type: {model_path}:{statement.lineno}")
            columns.append(
                {
                    "name": target.id,
                    "type": _expression(value.args[0]),
                    "options": {keyword.arg: _expression(keyword.value) for keyword in value.keywords},
                }
            )
        if table_name:
            tables.append({"model": class_node.name, "name": table_name, "columns": columns})
    tables.sort(key=lambda table: table["name"])
    return {
        "format_version": 1,
        "source": _relative(model_path),
        "table_count": len(tables),
        "tables": tables,
    }


def build_task_kernel_snapshot() -> dict[str, Any]:
    """静态提取任务内核表结构，避免基线检查导入数据库运行时。"""

    schema_path = BACKEND_ROOT / "infrastructure" / "task_kernel_schema.py"
    tree = ast.parse(schema_path.read_text(encoding="utf-8-sig"), filename=str(schema_path))
    tables = []
    for statement in tree.body:
        if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
            continue
        target = statement.targets[0]
        value = statement.value
        if (
            not isinstance(target, ast.Name)
            or not isinstance(value, ast.Call)
            or not isinstance(value.func, ast.Name)
            or value.func.id != "Table"
            or len(value.args) < 2
            or not isinstance(value.args[0], ast.Constant)
        ):
            continue
        columns = []
        constraints = []
        # Table 的前两个参数是表名和 metadata，其余参数才是列与约束。
        for argument in value.args[2:]:
            if not isinstance(argument, ast.Call) or not isinstance(argument.func, ast.Name):
                continue
            if argument.func.id == "Column":
                if len(argument.args) < 2 or not isinstance(argument.args[0], ast.Constant):
                    raise ValueError(f"Task-kernel column needs literal name and type: {schema_path}:{argument.lineno}")
                columns.append(
                    {
                        "name": argument.args[0].value,
                        "type": _expression(argument.args[1]),
                        "options": {keyword.arg: _expression(keyword.value) for keyword in argument.keywords},
                    }
                )
            else:
                constraints.append(_expression(argument))
        tables.append(
            {
                "symbol": target.id,
                "name": value.args[0].value,
                "columns": columns,
                "constraints": constraints,
            }
        )
    tables.sort(key=lambda table: table["name"])
    return {
        "format_version": 1,
        "source": _relative(schema_path),
        "table_count": len(tables),
        "tables": tables,
    }


def render(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def snapshots() -> dict[Path, str]:
    return {
        API_BASELINE: render(build_api_snapshot()),
        DATABASE_BASELINE: render(build_database_snapshot()),
        TASK_KERNEL_BASELINE: render(build_task_kernel_snapshot()),
    }


def write_snapshots() -> None:
    BASELINE_ROOT.mkdir(parents=True, exist_ok=True)
    for path, content in snapshots().items():
        path.write_text(content, encoding="utf-8")
        print(f"wrote {_relative(path)}")


def check_snapshots() -> bool:
    valid = True
    for path, expected in snapshots().items():
        actual = path.read_text(encoding="utf-8") if path.exists() else None
        if actual != expected:
            valid = False
            print(f"out of date: {_relative(path)}")
    return valid


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if committed snapshots differ")
    args = parser.parse_args()
    if args.check:
        return 0 if check_snapshots() else 1
    write_snapshots()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
