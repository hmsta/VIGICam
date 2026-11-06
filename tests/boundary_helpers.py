"""Load selected production functions without importing the entire HA runtime."""
import ast
from pathlib import Path


def load_functions(filename, names, namespace):
    path = Path(__file__).parents[1] / 'custom_components' / 'vigicam' / filename
    tree = ast.parse(path.read_text(encoding='utf-8'))
    nodes = [node for node in ast.walk(tree)
             if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    module = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), *nodes], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(path), 'exec'), namespace)
    return namespace
