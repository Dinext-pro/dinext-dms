"""Declarative Frappe field dependencies used when validating a DMS revision."""

import ast
import re
from functools import lru_cache
from operator import ge, gt, le, lt

import frappe
from frappe import _


_TOKEN = re.compile(r"""(?:\s+|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|(?:doc|parent)\.[A-Za-z]\w*|true\b|false\b|null\b|-?\d+(?:\.\d+)?|===|!==|==|!=|>=|<=|&&|\|\||\.includes\b|[!<>()\[\],])""")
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
    if isinstance(left, (dict, list, tuple)) or isinstance(right, (dict, list, tuple)):
        raise ValueError
    if op in _COMPARE:
        if not isinstance(left, str) or not isinstance(right, str):
            try:
                left, right = _number(left), _number(right)
            except ValueError:
                return False
        return _COMPARE[op](left, right)
    if _same_type(left, right):
        equal = left == right
    elif len(op) == 3 or left is None or right is None:
        equal = False
    else:
        try:
            equal = _number(left) == _number(right)
        except ValueError:
            equal = False
    return not equal if op.startswith("!") else equal


def _same_type(left, right):
    return type(left) is type(right) or type(left) in (int, float) and type(right) in (int, float)


@lru_cache(maxsize=256)
def _parse(source):
    tokens = _tokens(source)
    position = 0

    def expect(expected):
        nonlocal position
        if tokens[position] != expected:
            raise ValueError
        position += 1

    def literal(token):
        if token in _LITERAL:
            return _LITERAL[token]
        value = ast.literal_eval(token)
        if type(value) not in (str, int, float):
            raise ValueError
        return value

    def membership():
        nonlocal position
        values = []
        while tokens[position] != "]":
            values.append(literal(tokens[position]))
            position += 1
            if tokens[position] == "]":
                break
            expect(",")
        expect("]")
        expect(".includes")
        expect("(")
        reference = tokens[position]
        if not reference.startswith(("doc.", "parent.")):
            raise ValueError
        position += 1
        expect(")")
        return "includes", values, reference

    def read(minimum=1):
        nonlocal position
        token = tokens[position]
        position += 1
        if token == "!":
            expression = "!", read(5)
        elif token == "(":
            expression = read()
            expect(")")
        elif token == "[":
            expression = membership()
        elif token.startswith(("doc.", "parent.")):
            expression = "field", token
        else:
            expression = "literal", literal(token)
        while position < len(tokens) and _PRIORITY.get(tokens[position], 0) >= minimum:
            op = tokens[position]
            position += 1
            expression = op, expression, read(_PRIORITY[op] + 1)
        return expression

    expression = read()
    if position != len(tokens):
        raise ValueError
    return expression


def _field(reference, doc, parent):
    scope, field = reference.split(".")
    record = doc if scope == "doc" else parent
    if not record.meta.has_field(field):
        raise ValueError
    return record.get(field)


def _evaluate(source, doc, parent):
    def evaluate(expression):
        op, value, *rest = expression
        if op == "literal":
            return value
        if op == "field":
            return _field(value, doc, parent)
        if op == "!":
            return not _truth(evaluate(value))
        if op == "includes":
            member = _field(rest[0], doc, parent)
            return any(_same_type(item, member) and item == member for item in value)
        left = evaluate(value)
        if op == "&&":
            return evaluate(rest[0]) if _truth(left) else left
        if op == "||":
            return left if _truth(left) else evaluate(rest[0])
        return _binary(op, left, evaluate(rest[0]))

    return _truth(evaluate(_parse(source)))


def _unsupported(df):
    frappe.throw(_(
        "Unsupported field condition for {0}. Use a field reference, a comparison, "
        "membership in a literal list, or a named server validator."
    ).format(_(df.label or df.fieldname)))


def validate_dependency(expression, fields, parent_fields, df):
    if expression in fields or (expression.startswith("fn:") and expression[3:].strip()):
        return
    if expression.startswith("eval:"):
        try:
            source = expression[5:]
            _parse(source)
            for token in _tokens(source):
                if token.startswith(("doc.", "parent.")):
                    scope, field = token.split(".")
                    if field not in (fields if scope == "doc" else parent_fields):
                        raise ValueError
            return
        except (IndexError, TypeError, ValueError, SyntaxError):
            pass
    _unsupported(df)


def dependency(expression, doc, parent, df):
    if doc.meta.has_field(expression):
        return bool(doc.get(expression))
    if expression.startswith("eval:"):
        try:
            return _evaluate(expression[5:], doc, parent)
        except (IndexError, TypeError, ValueError, SyntaxError):
            pass
    _unsupported(df)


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
