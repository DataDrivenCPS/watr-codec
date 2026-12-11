"""Recover constraints from simple Python config validators."""

from __future__ import annotations

import ast
import builtins
import enum
import inspect
import math
from textwrap import dedent
from typing import Any

from rdflib import XSD


def infer_domain(domain: Any) -> dict[str, Any] | None:
    """Read enum conversions and guarded numeric ranges without calling the validator."""
    if inspect.isclass(domain) and issubclass(domain, enum.Enum):
        return _enum_metadata(domain)
    if not inspect.isfunction(domain):
        return None
    try:
        (definition,) = ast.parse(dedent(inspect.getsource(domain))).body
        scope = inspect.getclosurevars(domain)
    except (OSError, TypeError, ValueError, SyntaxError):
        return None
    if not isinstance(definition, ast.FunctionDef) or definition.decorator_list:
        return None
    args = definition.args
    positional = args.posonlyargs + args.args
    if len(positional) != 1 or args.vararg or args.kwonlyargs or args.kwarg:
        return None

    name = positional[0].arg
    objects = {**scope.builtins, **scope.globals, **scope.nonlocals}
    body = definition.body[1:] if ast.get_docstring(definition) is not None else definition.body

    match body:
        case [ast.Return(value=value)]:
            return _enum_metadata(_conversion(value, name, objects))
        case [ast.Try(body=[ast.Return(value=value)], handlers=handlers, orelse=[], finalbody=[])]:
            # Permit error-message setup before a rejection. Other branches could accept more values.
            if all(handler.body and isinstance(handler.body[-1], ast.Raise) and all(
                isinstance(statement, ast.Assign) for statement in handler.body[:-1]
            ) for handler in handlers):
                return _enum_metadata(_conversion(value, name, objects))
        case [ast.If(test=test, body=[ast.Return(value=value)], orelse=[]), ast.Raise()]:
            if _conversion(value, name, objects) is builtins.float:
                return _numeric_range(test, name, objects)
    return None


def _conversion(node: ast.expr | None, name: str, objects: dict[str, Any]) -> Any:
    match node:
        case ast.Call(func=ast.Name(id=callee), args=[ast.Name(id=argument)], keywords=[]):
            if argument == name and callee != name:
                return objects.get(callee)
    return None


def _enum_metadata(enum_class: Any) -> dict[str, Any] | None:
    if type(enum_class) is not enum.EnumType:
        return None
    # A user-defined enum lookup can admit values absent from the declaration.
    if getattr(enum_class._missing_, "__func__", None) is not enum.Enum._missing_.__func__:
        return None
    values = [member.value for member in enum_class]
    if values and all(type(value) is str for value in values):
        return {"datatype": XSD.string, "allowed_values": values}
    if values and all(type(value) is int for value in values):
        return {"datatype": XSD.integer, "allowed_values": values}
    return None


def _numeric_range(test: ast.expr, name: str, objects: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(test, ast.BoolOp) or not isinstance(test.op, ast.And):
        return None
    guards = []
    bounds = {}
    for clause in test.values:
        if isinstance(clause, ast.Compare):
            left_operands = [clause.left, *clause.comparators[:-1]]
            for left, op, right in zip(left_operands, clause.ops, clause.comparators):
                bound = _bound(left, op, right, name, objects)
                if bound is None or bound[0] in bounds:
                    return None
                bounds[bound[0]] = bound[1]
        else:
            guards.append(clause)

    # Match isinstance(value, (int, float)) without evaluating it.
    match guards:
        case [ast.Call(
            func=ast.Name(id=guard),
            args=[ast.Name(id=argument), ast.Tuple(elts=[ast.Name(id=first), ast.Name(id=second)])],
            keywords=[],
        )] if (
            argument == name and name not in (guard, first, second)
            and objects.get(guard) is builtins.isinstance
            and objects.get(first) is builtins.int and objects.get(second) is builtins.float
        ):
            return {"datatype": XSD.double, **bounds} if bounds else None
    return None


def _bound(
    left: ast.expr, op: ast.cmpop, right: ast.expr, name: str, objects: dict[str, Any]
) -> tuple[str, int | float] | None:
    # Normalize comparisons so the value is on the left.
    if isinstance(right, ast.Name) and right.id == name:
        left, right = right, left
        operators = {ast.Lt: ast.Gt, ast.LtE: ast.GtE, ast.Gt: ast.Lt, ast.GtE: ast.LtE}
        if type(op) not in operators:
            return None
        op = operators[type(op)]()
    if not isinstance(left, ast.Name) or left.id != name:
        return None
    if isinstance(right, ast.Name):
        value = objects.get(right.id) if right.id != name else None
    else:
        try:
            value = ast.literal_eval(right)
        except (TypeError, ValueError, SyntaxError):
            return None
    if type(value) is not int and (type(value) is not float or not math.isfinite(value)):
        return None
    match op:
        case ast.Lt():
            return "max_exclusive", value
        case ast.LtE():
            return "max_inclusive", value
        case ast.Gt():
            return "min_exclusive", value
        case ast.GtE():
            return "min_inclusive", value
    return None
