"""Declarative Frappe field dependencies used when validating a DMS revision."""

import ast
import re
from functools import lru_cache
from operator import ge, gt, le, lt

import frappe
from frappe import _


_TOKEN = re.compile(r"""(?:\s+|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|(?:doc|parent)\.[A-Za-z]\w*|true\b|false\b|null\b|-?\d+(?:\.\d+)?|===|!==|==|!=|>=|<=|&&|\|\||[!<>()])""")
_PRIORITY = {"||": 1, "&&": 2, "===": 3, "!==": 3, "==": 3, "!=": 3, "<": 4, "<=": 4, ">": 4, ">=": 4}
_LITERAL = {"true": True, "false": False, "null": None}
_COMPARE = {"<": lt, "<=": le, ">": gt, ">=": ge}


@lru_cache(maxsize=256)
def _tokens(source):
    tokens = _TOKEN.findall(source)
    if len(tokens) > 200 or "".join(tokens) != source:
        raise ValueError
    return tuple(token for token in tokens if not token.isspace())


def _truth(value):
    return True if isinstance(value, (dict, list, tuple)) else bool(value)


def _number(value):
    return float(value or 0)


def _binary(op, left, right):
    if op == "&&":
        return right if _truth(left) else left
    if op == "||":
        return left if _truth(left) else right
    if isinstance(left, (dict, list, tuple)) or isinstance(right, (dict, list, tuple)):
        raise ValueError
    if op in _COMPARE:
        if not isinstance(left, str) or not isinstance(right, str):
            try:
                left, right = _number(left), _number(right)
            except ValueError:
                return False
        return _COMPARE[op](left, right)
    same_type = type(left) is type(right) or type(left) in (int, float) and type(right) in (int, float)
    if same_type:
        equal = left == right
    elif len(op) == 3 or left is None or right is None:
        equal = False
    else:
        try:
            equal = _number(left) == _number(right)
        except ValueError:
            equal = False
    return not equal if op.startswith("!") else equal


def _evaluate(source, doc, parent):
    # Parse only literals, metadata field references and the operators above.
    # Right-hand operands bind according to JavaScript operator precedence.
    tokens = _tokens(source)
    position = 0

    def read(minimum=1):
        nonlocal position
        token = tokens[position]
        position += 1
        if token == "!":
            value = not _truth(read(5))
        elif token == "(":
            value = read()
            if tokens[position] != ")":
                raise ValueError
            position += 1
        elif token.startswith(("doc.", "parent.")):
            scope, field = token.split(".")
            record = doc if scope == "doc" else parent
            if not record.meta.has_field(field):
                raise ValueError
            value = record.get(field)
        elif token in _LITERAL:
            value = _LITERAL[token]
        else:
            value = ast.literal_eval(token)
        while position < len(tokens) and _PRIORITY.get(tokens[position], 0) >= minimum:
            op = tokens[position]
            position += 1
            value = _binary(op, value, read(_PRIORITY[op] + 1))
        return value

    value = read()
    if position != len(tokens):
        raise ValueError
    return _truth(value)


def dependency(expression, doc, parent, df):
    if doc.meta.has_field(expression):
        return bool(doc.get(expression))
    if expression.startswith("eval:"):
        try:
            return _evaluate(expression[5:], doc, parent)
        except (IndexError, TypeError, ValueError, SyntaxError):
            pass
    frappe.throw(_("Unsupported field condition for {0}. Use a field reference, a comparison or a named server validator.").format(_(df.label)))


def run_validator(expression, doc, df, executed):
    from frappe.core.doctype.server_script.server_script_utils import get_server_script_map

    name = expression[3:]
    if name in executed:
        return
    before_save = get_server_script_map().get(doc.doctype, {}).get("Before Save", ())
    if name not in before_save:
        frappe.throw(_("Field {0} requires an enabled Before Save Server Script named {1}.").format(
            _(df.label), frappe.bold(frappe.utils.escape_html(name))))
    frappe.get_doc("Server Script", name).execute_doc(doc)
    executed.add(name)
