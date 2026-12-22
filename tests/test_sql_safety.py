"""Guards against SQL injection: no user value may ever become part of an SQL text.
See planning/plan/tests/test_sql_safety.md.

Every value goes to the database separately, in a numbered slot ($1, $2, ...). SQL may only be built
from fixed text written in the code: module constants like TIDIED, and helpers like claims.active('$2', '$3')
that only ever get slot names. This test reads the server's code and fails on anything else, so a query like
f"... WHERE name = '{body.name}'" can't get past GitHub's tests. No database needed.
"""

import ast
import re
from pathlib import Path

SERVER = Path(__file__).parent.parent / "relay_server"
# Upper case on purpose: SQL in this code is written in capitals, messages to people aren't.
SQL = re.compile(r"\b(SELECT|INSERT INTO|UPDATE|DELETE FROM|WHERE|VALUES|SET LOCAL|ON CONFLICT)\b")
CONSTANT = re.compile(r"_?[A-Z][A-Z0-9_]*")
# Helpers that return fixed SQL. They may only be given string literals (slot names like '$2').
SQL_HELPERS = {"active", "in_line"}
# Inside a helper, its own parameters may go in: the line above makes sure they're always literals.
HELPER_PARAMETERS = {("claims.py", "active"): {"offline", "idle"}, ("claims.py", "in_line"): {"offline", "longest"}}


def _literal_constants(tree: ast.Module) -> dict[str, object]:
    """Module-level NAME = <literal>: the only kind of name allowed into SQL."""
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                found[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return found


def _modules() -> dict[str, ast.Module]:
    return {p.name: ast.parse(p.read_text(encoding="utf-8"), filename=str(p)) for p in sorted(SERVER.glob("*.py"))}


class Checker(ast.NodeVisitor):
    def __init__(self, filename: str, constants: dict[str, dict[str, object]]):
        self.filename = filename
        self.constants = constants  # module name (without .py) -> its literal constants
        self.function: str | None = None
        self.problems: list[str] = []
        self.sql_strings = 0

    # --- what counts as SQL, and what may go into it ---

    def _constant_value(self, node: ast.expr):
        """The literal value of NAME or module.NAME, or None if it isn't a literal constant."""
        if isinstance(node, ast.Name) and CONSTANT.fullmatch(node.id):
            return self.constants[self.filename[:-3]].get(node.id)
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and CONSTANT.fullmatch(node.attr) and node.value.id in self.constants):
            return self.constants[node.value.id].get(node.attr)
        return None

    def _is_sql(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return bool(SQL.search(node.value))
        if isinstance(node, ast.JoinedStr):
            return bool(SQL.search("".join(v.value for v in node.values if isinstance(v, ast.Constant))))
        value = self._constant_value(node)
        return isinstance(value, str) and bool(SQL.search(value))

    def _fixed(self, node: ast.expr) -> bool:
        """Is this piece fixed text from the code, never a value from a request?"""
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.JoinedStr):
            return True  # checked on its own by visit_JoinedStr
        if self._constant_value(node) is not None:
            return True
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            return (name in SQL_HELPERS and not node.keywords
                    and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in node.args))
        if isinstance(node, ast.Name):
            return node.id in HELPER_PARAMETERS.get((self.filename, self.function), set())
        return False

    def _problem(self, node: ast.AST, what: str) -> None:
        self.problems.append(f"{self.filename}:{node.lineno}: {what}")

    # --- the walk ---

    def visit_FunctionDef(self, node):
        outer, self.function = self.function, node.name
        self.generic_visit(node)
        self.function = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_JoinedStr(self, node: ast.JoinedStr):
        if self._is_sql(node):
            self.sql_strings += 1
            for part in node.values:
                if isinstance(part, ast.FormattedValue) and not self._fixed(part.value):
                    self._problem(node, f"SQL f-string puts {{{ast.unparse(part.value)}}} into the text: "
                                        "send it as a $N parameter instead")
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp):
        if isinstance(node.op, ast.Mod) and self._is_sql(node.left):
            self._problem(node, "SQL built with %: send the values as $N parameters instead")
        if isinstance(node.op, ast.Add):
            parts = _added(node)
            if any(self._is_sql(p) for p in parts):
                for part in parts:
                    if not self._fixed(part):
                        self._problem(node, f"SQL joined with {ast.unparse(part)}: "
                                            "send it as a $N parameter instead")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "format" and self._is_sql(func.value):
            self._problem(node, "SQL built with .format(): send the values as $N parameters instead")
        self.generic_visit(node)


def _added(node: ast.expr) -> list[ast.expr]:
    """a + b + c as [a, b, c]."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _added(node.left) + _added(node.right)
    return [node]


def check(modules: dict[str, ast.Module]) -> tuple[list[str], int]:
    constants = {name[:-3]: _literal_constants(tree) for name, tree in modules.items()}
    problems, sql_strings = [], 0
    for name, tree in modules.items():
        checker = Checker(name, constants)
        checker.visit(tree)
        problems += checker.problems
        sql_strings += checker.sql_strings
    return problems, sql_strings


def test_no_value_from_a_request_ever_becomes_part_of_an_sql_text():
    problems, sql_strings = check(_modules())
    assert problems == []
    assert sql_strings >= 10  # the f-strings that build SQL today: so this test can't pass by finding nothing


def test_the_checker_catches_each_way_of_building_sql_from_a_value():
    bad = '''
async def f(conn, body, where):
    await conn.fetch(f"SELECT * FROM notes WHERE title = '{body.title}'")
    await conn.fetch("SELECT * FROM notes WHERE title = '%s'" % body.title)
    await conn.fetch("SELECT * FROM notes WHERE title = '{}'".format(body.title))
    await conn.fetch("SELECT * FROM notes " + where)
    await conn.fetch(f"SELECT * FROM claims c WHERE {active(body.offline, '$2')}")
'''
    problems, _ = check({"sample.py": ast.parse(bad)})
    assert len(problems) == 5, problems


def test_the_checker_allows_fixed_sql_pieces():
    good = '''
TIDIED = ("done", "dropped")
LIST_SQL = "SELECT * FROM notes WHERE project_id = $1"

async def f(conn, number):
    await conn.fetch(f"SELECT * FROM notes WHERE status NOT IN {TIDIED} AND {active('$2', '$3')}")
    await conn.fetch(LIST_SQL + " AND number = $2", number)
    message = f"#{number} was replaced"  # a message to a person, not SQL
'''
    problems, sql_strings = check({"sample.py": ast.parse(good)})
    assert problems == [] and sql_strings == 1
