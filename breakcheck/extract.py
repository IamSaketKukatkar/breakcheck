"""Read Python source files and build the public API snapshot, without running them.

Two steps:

1. ``parse_module`` turns one file into a ``RawModule``: every name the module
   binds at the top level (functions, classes, assignments, imports), its
   ``__all__`` and its star imports. Only ``ast`` is used; the code is never
   imported or executed.
2. ``Resolver`` joins the modules together: it follows re-exports
   (``from .impl import Thing`` in ``__init__.py``), decides which names are
   public, flattens class inheritance inside the package, and builds the
   ``Snapshot``.

The public-name rule (also in the README):

* a module is public when no part of its dotted name starts with ``_`` and no
  part is ``tests``, ``test``, ``testsuite``, ``conftest``, ``vendor``,
  ``vendored``, ``extern`` or ``packages`` (the usual homes of bundled tests
  and vendored third-party code; ``__main__`` is skipped too);
* inside a public module, if ``__all__`` can be read statically it is the
  list of public names; otherwise every name without a leading underscore
  that the module *defines* is public (except type variables and loggers,
  which are plumbing), and in an ``__init__.py`` so is every such name
  imported from inside the same distribution (the usual way to re-export);
* inside a public class, members without a leading underscore are public,
  plus dunder methods such as ``__init__`` and ``__call__``.
"""

from __future__ import annotations

import ast
import builtins
import fnmatch
import importlib
import os
import warnings
from dataclasses import dataclass, field, replace
from pathlib import Path

from .model import (
    KWONLY,
    POS,
    POSONLY,
    VARARG,
    VARKW,
    Attr,
    Class,
    External,
    Func,
    ModuleInfo,
    Param,
    Snapshot,
)

MAX_SOURCE_BYTES = 8 * 1024 * 1024  # one source file; real modules are far smaller
MAX_FILES = 20_000
MAX_TEXT = 160  # longest default / annotation / value text kept in a snapshot

PRIVATE_PARTS = frozenset(
    {"tests", "test", "testsuite", "conftest", "vendor", "vendored", "extern", "packages", "__main__"}
)

_PROPERTY_DECORATORS = frozenset({"property", "cached_property", "abstractproperty", "classproperty"})
_DATACLASS_DECORATORS = {
    "dataclasses.dataclass": "dataclass",
    "pydantic.dataclasses.dataclass": "dataclass",
    "attr.s": "attrs",
    "attr.attrs": "attrs",
    "attr.attributes": "attrs",
    "attr.dataclass": "attrs",
    "attr.define": "attrs-kw",
    "attr.frozen": "attrs-kw",
    "attr.mutable": "attrs-kw",
    "attrs.define": "attrs-kw",
    "attrs.frozen": "attrs-kw",
    "attrs.mutable": "attrs-kw",
}
# Standard-library modules whose classes we may look up to learn their base
# classes (for example that ``IOError`` is ``OSError`` and sits under
# ``Exception``). These are part of the running interpreter, not of the
# package being analysed.
_STDLIB_LOOKUP = (
    "builtins",
    "abc",
    "argparse",
    "ast",
    "asyncio",
    "collections",
    "collections.abc",
    "configparser",
    "contextlib",
    "datetime",
    "decimal",
    "email.message",
    "enum",
    "html.parser",
    "http.client",
    "http.cookiejar",
    "io",
    "json",
    "logging",
    "numbers",
    "optparse",
    "os",
    "pathlib",
    "queue",
    "socket",
    "ssl",
    "string",
    "subprocess",
    "threading",
    "types",
    "typing",
    "unittest",
    "urllib.error",
    "urllib.request",
    "warnings",
    "zipfile",
)
_BUILTIN_NAMES = frozenset(dir(builtins))
_INTERNAL_FACTORIES = frozenset({"TypeVar", "ParamSpec", "TypeVarTuple", "getLogger"})
OBJECT_DUNDERS = frozenset(dir(object)) | {"__dict__", "__weakref__", "__module__", "__slots__"}


# --------------------------------------------------------------------------
# Step 1: one file -> RawModule
# --------------------------------------------------------------------------


@dataclass
class ImportRef:
    module: str  # absolute dotted module name
    name: str | None  # None for "import module"
    explicit: bool = False  # written as "import x as x" / "from m import x as x"
    line: int = 0


@dataclass
class RawAttr:
    attr: Attr
    alias: str | None = None  # "X = other.name": the dotted name on the right


@dataclass
class FieldSpec:
    name: str
    annotation: str | None
    default: str | None
    init: bool = True
    kw_only: bool = False


@dataclass
class RawClass:
    name: str
    bases: list[str] = field(default_factory=list)
    opaque: list[str] = field(default_factory=list)  # base expressions we cannot name
    decorators: list[tuple[str, dict]] = field(default_factory=list)
    members: dict[str, Func | Attr] = field(default_factory=dict)
    fields: list[FieldSpec] = field(default_factory=list)
    file: str = ""
    line: int = 0


@dataclass
class RawModule:
    name: str
    file: str
    is_package: bool
    ns: dict[str, object] = field(default_factory=dict)
    all_names: list[str] | None = None
    all_refs: list[str] = field(default_factory=list)  # "other" for "+ other.__all__"
    all_dynamic: bool = False
    stars: list[str] = field(default_factory=list)
    has_getattr: bool = False
    lines: int = 0


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 3] + "..."


def _unparse(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _clip(node.value)  # a quoted annotation: keep the text inside the quotes
    try:
        return _clip(ast.unparse(node))
    except (ValueError, RecursionError):  # absurdly deep expressions
        return "..."


def _default_text(node: ast.AST) -> str:
    try:
        return _clip(ast.unparse(node))
    except (ValueError, RecursionError):
        return "..."


def _dotted(node: ast.AST | None) -> str | None:
    """``a.b.c`` for Name/Attribute chains (looking through calls and subscripts)."""
    parts: list[str] = []
    while True:
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Subscript):
            node = node.value
        elif isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        elif isinstance(node, ast.Name):
            parts.append(node.id)
            return ".".join(reversed(parts))
        else:
            return None


def _literal(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return None
    try:
        return _clip(repr(value))
    except (RecursionError, ValueError):
        return None


def _is_type_checking(test: ast.AST) -> bool:
    name = _dotted(test) if isinstance(test, ast.Name | ast.Attribute) else None
    return bool(name) and name.split(".")[-1] == "TYPE_CHECKING"


def _is_main_guard(test: ast.AST) -> bool:
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


def _flat(body: list[ast.stmt]):
    """Yield simple statements, looking inside ``if`` / ``try`` / ``with`` blocks.

    Order matters because a later binding replaces an earlier one. The fallback
    branch is yielded first (``else``, ``except``), so the main branch wins;
    for ``if TYPE_CHECKING`` it is the other way round, because the ``else``
    branch is what exists at run time.
    """
    for stmt in body:
        if isinstance(stmt, ast.If):
            if _is_main_guard(stmt.test):
                continue
            if _is_type_checking(stmt.test):
                yield from _flat(stmt.body)
                yield from _flat(stmt.orelse)
            else:
                yield from _flat(stmt.orelse)
                yield from _flat(stmt.body)
        elif isinstance(stmt, ast.Try | ast.TryStar):
            for handler in stmt.handlers:
                yield from _flat(handler.body)
            yield from _flat(stmt.body)
            yield from _flat(stmt.orelse)
            yield from _flat(stmt.finalbody)
        elif isinstance(stmt, ast.With | ast.AsyncWith):
            yield from _flat(stmt.body)
        else:
            yield stmt


def _has_yield(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True when the function body itself (not a nested function) contains ``yield``."""
    stack: list[ast.AST] = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Yield | ast.YieldFrom):
            return True
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            continue
        stack.extend(ast.iter_child_nodes(node))
    return False


def _build_params(args: ast.arguments) -> list[Param]:
    params: list[Param] = []
    positional = [*args.posonlyargs, *args.args]
    first_default = len(positional) - len(args.defaults)
    for i, arg in enumerate(positional):
        default = _default_text(args.defaults[i - first_default]) if i >= first_default else None
        kind = POSONLY if i < len(args.posonlyargs) else POS
        params.append(Param(arg.arg, kind, default, _unparse(arg.annotation)))
    if args.vararg:
        params.append(Param(args.vararg.arg, VARARG, None, _unparse(args.vararg.annotation)))
    for arg, default_node in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        default = _default_text(default_node) if default_node is not None else None
        params.append(Param(arg.arg, KWONLY, default, _unparse(arg.annotation)))
    if args.kwarg:
        params.append(Param(args.kwarg.arg, VARKW, None, _unparse(args.kwarg.annotation)))
    return params


def _build_func(node: ast.FunctionDef | ast.AsyncFunctionDef, file: str, in_class: bool) -> Func | None:
    decorators = [d for d in (_dotted(dec) for dec in node.decorator_list) if d]
    last = [d.split(".")[-1] for d in decorators]
    if in_class and any(name in ("setter", "deleter", "getter") for name in last):
        return None  # part of a property that is already recorded
    kind = "method" if in_class else "function"
    if in_class:
        if any(name in _PROPERTY_DECORATORS for name in last):
            kind = "property"
        elif "staticmethod" in last:
            kind = "staticmethod"
        elif "classmethod" in last or node.name in ("__init_subclass__", "__class_getitem__"):
            kind = "classmethod"
    params = _build_params(node.args)
    takes_owner = in_class and (kind != "staticmethod" or node.name == "__new__")
    if takes_owner and params and params[0].kind in (POSONLY, POS):
        params = params[1:]  # drop self / cls: callers never pass it
    return Func(
        name=node.name,
        params=params,
        returns=_unparse(node.returns),
        is_async=isinstance(node, ast.AsyncFunctionDef),
        is_generator=_has_yield(node),
        kind=kind,
        decorators=decorators,
        deprecated=any("deprecat" in name.lower() for name in last),
        overloads=1 if "overload" in last else 0,
        file=file,
        line=node.lineno,
    )


def _is_overload_stub(func: Func) -> bool:
    return any(d.split(".")[-1] == "overload" for d in func.decorators)


def _add_func(ns: dict, func: Func) -> None:
    """Store a function, keeping the real implementation when ``@overload`` stubs exist."""
    prev = ns.get(func.name)
    if isinstance(prev, Func) and prev.overloads:
        if _is_overload_stub(func):
            if _is_overload_stub(prev):
                prev.overloads += 1
                return
            return  # an overload after the implementation: keep the implementation
        func.overloads = prev.overloads
    ns[func.name] = func


def _self_attributes(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[tuple[str, int, str | None]]:
    """Names assigned as ``self.x = ...`` inside a method."""
    args = [*func.args.posonlyargs, *func.args.args]
    if not args:
        return []
    owner = args[0].arg
    found: list[tuple[str, int, str | None]] = []

    def add(target: ast.AST, annotation: ast.AST | None = None) -> None:
        if isinstance(target, ast.Tuple | ast.List):
            for element in target.elts:
                add(element)
        elif (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == owner
        ):
            found.append((target.attr, target.lineno, _unparse(annotation)))

    for node in ast.walk(func):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                add(target)
        elif isinstance(node, ast.AnnAssign):
            add(node.target, node.annotation)
    return found


def _field_from_call(name: str, annotation: str | None, call: ast.Call) -> FieldSpec:
    spec = FieldSpec(name, annotation, None)
    if call.args:  # attr.ib(default) takes the default as first positional argument
        spec.default = _default_text(call.args[0])
    for kw in call.keywords:
        if kw.arg in ("default", "default_factory", "factory"):
            spec.default = _default_text(kw.value) if kw.arg == "default" else "<factory>"
        elif kw.arg == "init" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
            spec.init = False
        elif kw.arg == "kw_only" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
            spec.kw_only = True
    return spec


def _slot_names(node: ast.AST) -> list[str]:
    """Attribute names declared by a literal ``__slots__`` (tuple, list, dict or one string)."""
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, tuple | list | dict | set):
        return []
    return [item for item in value if isinstance(item, str) and item.isidentifier()]


def _build_class(node: ast.ClassDef, file: str) -> RawClass:
    raw = RawClass(name=node.name, file=file, line=node.lineno)
    for base in node.bases:
        if isinstance(base, ast.Call) and (_dotted(base.func) or "").split(".")[-1] == "with_metaclass":
            inner = [_dotted(arg) for arg in base.args[1:]]  # six.with_metaclass(Meta, Base, ...)
            raw.bases.extend(b for b in inner if b)
            continue
        name = None if isinstance(base, ast.Call) else _dotted(base)
        if name:
            raw.bases.append(name)
        else:
            raw.opaque.append(_unparse(base) or "?")
    for dec in node.decorator_list:
        name = _dotted(dec)
        if not name:
            continue
        flags = {}
        if isinstance(dec, ast.Call):
            for kw in dec.keywords:
                if kw.arg and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, bool):
                    flags[kw.arg] = kw.value.value
        raw.decorators.append((name, flags))

    kw_only_from_here = False
    methods: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    slots: list[tuple[str, int]] = []
    for stmt in _flat(node.body):
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
            func = _build_func(stmt, file, in_class=True)
            if func is not None:
                _add_func(raw.members, func)
            methods.append(stmt)
        elif isinstance(stmt, ast.ClassDef):
            raw.members[stmt.name] = Attr(stmt.name, kind="class", file=file, line=stmt.lineno)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            name = stmt.target.id
            annotation = _unparse(stmt.annotation)
            if annotation and annotation.split(".")[-1].split("[")[0] == "KW_ONLY":
                kw_only_from_here = True
                continue
            raw.members[name] = Attr(
                name, _literal(stmt.value), annotation, kind="attribute", file=file, line=stmt.lineno
            )
            if annotation and "ClassVar" in annotation.split("[")[0]:
                continue
            if isinstance(stmt.value, ast.Call) and (_dotted(stmt.value.func) or "").split(".")[-1] in (
                "field",
                "ib",
                "attrib",
                "Field",
            ):
                spec = _field_from_call(name, annotation, stmt.value)
            else:
                spec = FieldSpec(name, annotation, _default_text(stmt.value) if stmt.value else None)
            spec.kw_only = spec.kw_only or kw_only_from_here
            raw.fields.append(spec)
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                names = (
                    [t.id for t in target.elts if isinstance(t, ast.Name)]
                    if isinstance(target, ast.Tuple | ast.List)
                    else ([target.id] if isinstance(target, ast.Name) else [])
                )
                if names == ["__slots__"]:
                    slots += [(slot, stmt.lineno) for slot in _slot_names(stmt.value)]
                    continue
                for name in names:
                    source = raw.members.get(stmt.value.id) if isinstance(stmt.value, ast.Name) else None
                    if isinstance(source, Func) and isinstance(target, ast.Name):
                        raw.members[name] = replace(source, name=name)  # "oldName = new_name" alias
                        continue
                    value = _literal(stmt.value) if isinstance(target, ast.Name) else None
                    raw.members[name] = Attr(name, value, kind="attribute", file=file, line=stmt.lineno)
                    call = stmt.value
                    if (
                        isinstance(target, ast.Name)
                        and isinstance(call, ast.Call)
                        and (_dotted(call.func) or "").split(".")[-1] in ("ib", "attrib")
                    ):
                        raw.fields.append(_field_from_call(name, None, call))
    for name, line in slots:
        if name not in raw.members:
            raw.members[name] = Attr(name, None, None, kind="instance", file=file, line=line)
    for method in methods:
        if any((_dotted(d) or "").split(".")[-1] == "staticmethod" for d in method.decorator_list):
            continue
        for name, line, annotation in _self_attributes(method):
            if name not in raw.members:
                raw.members[name] = Attr(name, None, annotation, kind="instance", file=file, line=line)
    return raw


class _ModuleBuilder:
    def __init__(self, name: str, file: str, is_package: bool) -> None:
        self.mod = RawModule(name, file, is_package)
        self._string_lists: dict[str, tuple[list[str], list[str]]] = {}

    def _absolute(self, module: str | None, level: int) -> str | None:
        if level == 0:
            return module or None
        parts = self.mod.name.split(".")
        if not self.mod.is_package:
            parts = parts[:-1]
        drop = level - 1
        if drop > len(parts):
            return None
        base = parts[: len(parts) - drop]
        if module:
            base = [*base, *module.split(".")]
        return ".".join(base) or None

    def _all_items(self, node: ast.AST) -> tuple[list[str], list[str]] | None:
        """Read an ``__all__`` expression. Returns (names, referenced modules) or None."""
        if isinstance(node, ast.List | ast.Tuple | ast.Set):
            names: list[str] = []
            refs: list[str] = []
            for element in node.elts:
                if isinstance(element, ast.Constant) and isinstance(element.value, str):
                    names.append(element.value)
                elif isinstance(element, ast.Starred):
                    inner = self._all_items(element.value)
                    if inner is None:
                        return None
                    names += inner[0]
                    refs += inner[1]
                else:
                    return None
            return names, refs
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self._all_items(node.left), self._all_items(node.right)
            if left is None or right is None:
                return None
            return left[0] + right[0], left[1] + right[1]
        if isinstance(node, ast.Attribute) and node.attr == "__all__":
            target = _dotted(node.value)
            return ([], [target]) if target else None
        if isinstance(node, ast.Name):
            return self._string_lists.get(node.id)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("list", "tuple", "sorted", "set")
            and len(node.args) == 1
        ):
            return self._all_items(node.args[0])
        return None

    def _set_all(self, items: tuple[list[str], list[str]] | None, extend: bool) -> None:
        mod = self.mod
        if items is None:
            mod.all_dynamic = True
            return
        if extend and mod.all_names is not None:
            mod.all_names = mod.all_names + items[0]
            mod.all_refs = mod.all_refs + items[1]
        else:
            mod.all_names, mod.all_refs = list(items[0]), list(items[1])

    def _assign(self, name: str, value: ast.AST | None, annotation: ast.AST | None, line: int) -> None:
        mod = self.mod
        if name == "__all__":
            self._set_all(self._all_items(value) if value is not None else None, extend=False)
            return
        if value is not None:
            items = self._all_items(value) if isinstance(value, ast.List | ast.Tuple | ast.BinOp) else None
            if items is not None:
                self._string_lists[name] = items
        existing = mod.ns.get(name)
        if isinstance(existing, RawClass | Func) and isinstance(value, ast.Call):
            mentioned = any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(value))
            if mentioned:
                return  # "X = decorate(X)": a decorator applied by hand; X is still that class / function
        literal = _literal(value)
        kind = "constant" if literal is not None and name.isupper() else "attribute"
        if isinstance(value, ast.Call) and (_dotted(value.func) or "").split(".")[-1] in _INTERNAL_FACTORIES:
            kind = "internal"  # a TypeVar or a logger: plumbing, not API (unless __all__ lists it)
        attr = Attr(name, literal, _unparse(annotation), kind=kind, file=mod.file, line=line)
        alias = _dotted(value) if isinstance(value, ast.Name | ast.Attribute) else None
        mod.ns[name] = RawAttr(attr, alias)

    def visit(self, tree: ast.Module) -> RawModule:
        mod = self.mod
        for stmt in _flat(tree.body):
            if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
                if stmt.name == "__getattr__":
                    mod.has_getattr = True
                    continue
                func = _build_func(stmt, mod.file, in_class=False)
                if func is not None:
                    _add_func(mod.ns, func)
            elif isinstance(stmt, ast.ClassDef):
                mod.ns[stmt.name] = _build_class(stmt, mod.file)
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        self._assign(target.id, stmt.value, None, stmt.lineno)
                    elif isinstance(target, ast.Tuple | ast.List):
                        for element in target.elts:
                            if isinstance(element, ast.Name) and element.id != "__all__":
                                self._assign(element.id, None, None, stmt.lineno)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                if stmt.value is None and stmt.target.id != "__all__":
                    # a bare annotation declares a name but does not bind it at run time
                    mod.ns.setdefault(
                        stmt.target.id,
                        RawAttr(
                            Attr(
                                stmt.target.id,
                                None,
                                _unparse(stmt.annotation),
                                file=mod.file,
                                line=stmt.lineno,
                            )
                        ),
                    )
                else:
                    self._assign(stmt.target.id, stmt.value, stmt.annotation, stmt.lineno)
            elif isinstance(stmt, ast.AugAssign):
                if isinstance(stmt.target, ast.Name) and stmt.target.id == "__all__":
                    self._set_all(self._all_items(stmt.value), extend=True)
            elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                self._all_call(stmt.value)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    if alias.asname:
                        ref = ImportRef(alias.name, None, alias.asname == alias.name, stmt.lineno)
                        mod.ns[alias.asname] = ref
                    else:
                        top = alias.name.split(".")[0]
                        mod.ns[top] = ImportRef(top, None, False, stmt.lineno)
            elif isinstance(stmt, ast.ImportFrom):
                source = self._absolute(stmt.module, stmt.level)
                if source is None:
                    continue
                for alias in stmt.names:
                    if alias.name == "*":
                        mod.stars.append(source)
                        continue
                    bound = alias.asname or alias.name
                    mod.ns[bound] = ImportRef(source, alias.name, alias.asname == alias.name, stmt.lineno)
            elif isinstance(stmt, ast.Delete):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        mod.ns.pop(target.id, None)
        return mod

    def _all_call(self, call: ast.Call) -> None:
        func = call.func
        if not (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "__all__"
            and len(call.args) == 1
        ):
            return
        if func.attr in ("extend", "__iadd__"):
            self._set_all(self._all_items(call.args[0]), extend=True)
        elif func.attr == "append":
            arg = call.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                self._set_all(([arg.value], []), extend=True)
            else:
                self.mod.all_dynamic = True
        elif func.attr in ("remove", "insert", "pop", "clear"):
            self.mod.all_dynamic = True


def parse_module(source: bytes | str, name: str, file: str, is_package: bool) -> RawModule:
    """Parse one module's source. Raises ``SyntaxError`` / ``ValueError`` on bad input."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # old code is full of invalid escape sequences
        tree = ast.parse(source, filename=file)
    mod = _ModuleBuilder(name, file, is_package).visit(tree)
    mod.lines = source.count(b"\n" if isinstance(source, bytes) else "\n") + 1
    return mod


# --------------------------------------------------------------------------
# Step 2: all modules -> Snapshot
# --------------------------------------------------------------------------

_stdlib_cache: dict[str, list[str] | None] = {}


def stdlib_class(dotted: str) -> type | None:
    """The real class for a standard-library dotted name, or None."""
    for module_name in sorted(_STDLIB_LOOKUP, key=len, reverse=True):
        if dotted.startswith(module_name + "."):
            rest = dotted[len(module_name) + 1 :].split(".")
            try:
                obj: object = importlib.import_module(module_name)
                for part in rest:
                    obj = getattr(obj, part)
            except (ImportError, AttributeError):
                return None
            obj = getattr(obj, "__origin__", obj)  # typing.Mapping -> collections.abc.Mapping
            return obj if isinstance(obj, type) else None
    return None


def stdlib_mro(dotted: str) -> list[str] | None:
    """Dotted names of a standard-library class and everything above it (without ``object``)."""
    if dotted not in _stdlib_cache:
        cls = stdlib_class(dotted)
        if cls is None:
            _stdlib_cache[dotted] = None
        else:
            _stdlib_cache[dotted] = [
                f"{c.__module__}.{c.__qualname__}" for c in cls.__mro__ if c is not object
            ]
    return _stdlib_cache[dotted]


def is_public_module(name: str, extra_private: tuple[str, ...] = ()) -> bool:
    parts = name.split(".")
    if any(p.startswith("_") or p in PRIVATE_PARTS for p in parts):
        return False
    return not any(fnmatch.fnmatchcase(name, pattern) for pattern in extra_private)


def _is_public_name(name: str) -> bool:
    return not name.startswith("_")


def _is_dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


class Resolver:
    def __init__(self, modules: dict[str, RawModule], private_modules: tuple[str, ...] = ()) -> None:
        self.modules = modules
        self.private_modules = private_modules
        self.tops = {name.split(".")[0] for name in modules}
        self._public: dict[str, list[str]] = {}
        self._public_busy: set[str] = set()
        self._classes: dict[str, Class | None] = {}
        self._fields: dict[str, list[FieldSpec] | None] = {}

    # -- name resolution ---------------------------------------------------
    def resolve_name(self, mod: str, name: str, _seen: set | None = None) -> tuple | None:
        """Follow imports until a definition, a module or an outside name is found.

        Returns ``("def", module, entry)``, ``("module", name)``,
        ``("external", dotted)`` or None when the name cannot be found.
        """
        seen = _seen if _seen is not None else set()
        if (mod, name) in seen or len(seen) > 200:
            return None
        seen.add((mod, name))
        raw = self.modules.get(mod)
        if raw is None:
            return ("external", f"{mod}.{name}")
        entry = raw.ns.get(name)
        if isinstance(entry, ImportRef):
            if entry.name is None:
                return (
                    ("module", entry.module) if entry.module in self.modules else ("external", entry.module)
                )
            if entry.module in self.modules:
                if entry.module == mod and entry.name == name:
                    entry = None  # "from . import name" inside the package itself
                else:
                    found = self.resolve_name(entry.module, entry.name, seen)
                    if found is not None:
                        return found
            if entry is not None:
                child = f"{entry.module}.{entry.name}"
                if child in self.modules:
                    return ("module", child)
                if entry.module.split(".")[0] in self.tops:
                    return None  # points inside this distribution at something that is not there
                return ("external", child)
        if isinstance(entry, RawAttr) and entry.alias and entry.alias != name:
            target = self.resolve_dotted(mod, entry.alias, seen)
            if target[0] == "def" and not isinstance(target[2], RawAttr):
                return target
        if entry is not None:
            return ("def", mod, entry)
        for star in raw.stars:
            if star in self.modules and name in self.public_names(star):
                found = self.resolve_name(star, name, seen)
                if found is not None:
                    return found
        child = f"{mod}.{name}"
        if raw.is_package and child in self.modules:
            return ("module", child)
        return None

    def resolve_dotted(self, mod: str, dotted: str, _seen: set | None = None) -> tuple:
        """Resolve ``a.b.c`` as written inside ``mod``. Adds ``("unknown", text)`` to the results."""
        parts = dotted.split(".")
        found = self.resolve_name(mod, parts[0], _seen)
        if found is None:
            if parts[0] in _BUILTIN_NAMES:
                return ("external", "builtins." + dotted)
            return ("unknown", dotted)
        for i, part in enumerate(parts[1:], start=1):
            if found[0] == "module":
                nxt = self.resolve_name(found[1], part, _seen)
                if nxt is None:
                    return ("unknown", dotted)
                found = nxt
            elif found[0] == "external":
                return ("external", ".".join([found[1], *parts[i:]]))
            else:
                return ("unknown", dotted)
        return found

    def public_names(self, mod: str) -> list[str]:
        if mod in self._public:
            return self._public[mod]
        if mod in self._public_busy:
            return []
        self._public_busy.add(mod)
        raw = self.modules[mod]
        names: list[str] = []
        if raw.all_names is not None and not raw.all_dynamic:
            names = list(raw.all_names)
            for ref in raw.all_refs:
                target = self.resolve_dotted(mod, ref)
                if target[0] == "module" and target[1] in self.modules:
                    names += self.public_names(target[1])
        else:
            for name, entry in raw.ns.items():
                if not _is_public_name(name):
                    continue
                if isinstance(entry, ImportRef):
                    inside = entry.module.split(".")[0] in self.tops
                    if not (inside and (raw.is_package or entry.explicit)):
                        continue
                    if entry.name is None and not entry.explicit:
                        continue  # "import pkg.sub" only binds the top-level package
                elif isinstance(entry, RawAttr) and entry.attr.kind == "internal":
                    continue
                names.append(name)
            if raw.is_package:
                for star in raw.stars:
                    if star in self.modules:
                        names += [n for n in self.public_names(star) if _is_public_name(n)]
        result = list(dict.fromkeys(names))
        self._public_busy.discard(mod)
        self._public[mod] = result
        return result

    # -- classes -------------------------------------------------------------
    def _dataclass_kind(self, mod: str, raw: RawClass) -> tuple[str | None, dict]:
        for name, flags in raw.decorators:
            target = self.resolve_dotted(mod, name)
            full = target[1] if target[0] == "external" else name
            kind = _DATACLASS_DECORATORS.get(full)
            if kind:
                return kind, flags
        return None, {}

    def finish_class(self, mod: str, raw: RawClass) -> Class | None:
        origin = f"{mod}.{raw.name}"
        if origin in self._classes:
            return self._classes[origin]  # None while in progress: a cycle
        self._classes[origin] = None
        cls = Class(
            name=raw.name,
            origin=origin,
            file=raw.file,
            line=raw.line,
            decorators=[name for name, _ in raw.decorators],
            deprecated=any("deprecat" in name.split(".")[-1].lower() for name, _ in raw.decorators),
            opaque_bases=list(raw.opaque),
        )
        members: dict[str, Func | Attr] = {}
        for name, member in raw.members.items():
            member.origin = f"{origin}.{name}"
            members[name] = member
        ancestors: list[str] = []
        inherited_fields: list[FieldSpec] = []
        fields_known = True
        named_tuple = False
        for base in raw.bases:
            target = self.resolve_dotted(mod, base)
            if target[0] == "def" and isinstance(target[2], RawClass):
                parent = self.finish_class(target[1], target[2])
                if parent is None:
                    cls.bases.append(base)
                    cls.opaque_bases.append(base)
                    fields_known = False
                    continue
                cls.bases.append(parent.origin)
                ancestors += [parent.origin, *parent.ancestors]
                cls.opaque_bases += parent.opaque_bases
                for name, member in parent.members.items():
                    members.setdefault(name, member)
                parent_fields = self._fields.get(parent.origin)
                if parent_fields:
                    inherited_fields += parent_fields
                elif parent_fields is None and (parent.bases or parent.opaque_bases):
                    fields_known = fields_known and "__init__" not in parent.members
            elif target[0] == "external":
                full = target[1]
                if full in ("typing.NamedTuple", "typing_extensions.NamedTuple"):
                    named_tuple = True
                    cls.bases.append(full)
                    ancestors += [full, "builtins.tuple"]
                    continue
                mro = stdlib_mro(full)
                if mro is None:
                    cls.bases.append(full)
                    ancestors.append(full)
                    if full.split(".")[-1] not in ("Generic", "Protocol", "object"):
                        cls.opaque_bases.append(full)
                        fields_known = False
                else:
                    if mro:
                        cls.bases.append(mro[0])
                    ancestors += mro
            else:
                cls.bases.append(base)
                cls.opaque_bases.append(base)
                fields_known = False
        cls.ancestors = list(dict.fromkeys(ancestors))
        cls.opaque_bases = list(dict.fromkeys(cls.opaque_bases))
        cls.is_enum = "enum.Enum" in cls.ancestors
        cls.is_exception = "builtins.BaseException" in cls.ancestors
        if cls.is_enum:
            for name, member in raw.members.items():
                is_value = isinstance(member, Attr) and member.kind == "attribute" and _is_public_name(name)
                if is_value and (member.annotation is None or member.value is not None):
                    member.kind = "enum-member"

        kind, flags = self._dataclass_kind(mod, raw)
        if named_tuple:
            kind = "namedtuple"
        if kind:
            merged: dict[str, FieldSpec] = {}
            for spec in [*inherited_fields, *raw.fields]:
                merged[spec.name] = spec
            self._fields[origin] = list(merged.values())
            wants_init = flags.get("init", True)
            if "__init__" not in raw.members and wants_init and fields_known and not raw.opaque:
                members["__init__"] = self._synth_init(origin, raw, kind, flags, list(merged.values()))
        else:
            self._fields[origin] = None

        cls.members = {
            name: member
            for name, member in members.items()
            if _is_public_name(name) or (_is_dunder(name) and isinstance(member, Func))
        }
        cls.has_getattr = "__getattr__" in members or "__getattribute__" in members
        self._classes[origin] = cls
        return cls

    @staticmethod
    def _synth_init(origin: str, raw: RawClass, kind: str, flags: dict, fields: list[FieldSpec]) -> Func:
        all_kw = bool(flags.get("kw_only", False))
        positional: list[Param] = []
        keyword: list[Param] = []
        for spec in fields:
            if not spec.init:
                continue
            name = spec.name.lstrip("_") if kind.startswith("attrs") else spec.name
            if all_kw or spec.kw_only:
                keyword.append(Param(name, KWONLY, spec.default, spec.annotation))
            else:
                positional.append(Param(name, POS, spec.default, spec.annotation))
        return Func(
            name="__init__",
            params=positional + keyword,
            kind="method",
            synthesized=True,
            origin=f"{origin}.__init__",
            file=raw.file,
            line=raw.line,
        )

    # -- the snapshot ----------------------------------------------------------
    def build(self) -> Snapshot:
        snap = Snapshot(packages=sorted(self.tops))
        for mod in sorted(self.modules):
            raw = self.modules[mod]
            snap.files += 1
            snap.lines += raw.lines
            if not is_public_module(mod, self.private_modules):
                continue
            public = self.public_names(mod)
            info = ModuleInfo(
                mod, raw.file, raw.all_names is not None and not raw.all_dynamic, raw.has_getattr
            )
            for name in public:
                target = self.resolve_name(mod, name)
                path = f"{mod}.{name}"
                if target is None:
                    origin = f"ext:?{path}"
                    snap.symbols[origin] = External(
                        name, "a name breakcheck could not resolve", origin, raw.file
                    )
                elif target[0] == "module":
                    if is_public_module(target[1], self.private_modules) and target[1] == path:
                        continue  # the submodule is listed as a module already
                    origin = f"ext:module:{target[1]}"
                    snap.symbols[origin] = External(name, f"module {target[1]}", origin, raw.file)
                elif target[0] == "external":
                    origin = f"ext:{target[1]}"
                    snap.symbols[origin] = External(name, target[1], origin, raw.file)
                else:
                    _, defmod, entry = target
                    if isinstance(entry, RawClass):
                        cls = self.finish_class(defmod, entry)
                        if cls is None:
                            continue
                        origin = cls.origin
                        snap.symbols[origin] = cls
                    elif isinstance(entry, Func):
                        origin = entry.origin = f"{defmod}.{entry.name}"
                        snap.symbols[origin] = entry
                    elif isinstance(entry, RawAttr):
                        origin = entry.attr.origin = f"{defmod}.{entry.attr.name}"
                        snap.symbols[origin] = entry.attr
                    else:
                        continue
                snap.paths[path] = origin
            shown = set(public)
            info.hidden = sorted(n for n in raw.ns if n not in shown and not _is_dunder(n))
            snap.modules[mod] = info
        return snap


# --------------------------------------------------------------------------
# Reading a package folder from disk
# --------------------------------------------------------------------------


def _module_files(root: Path, top: str):
    """Yield (module name, path, is_package) for a package folder or a single module file."""
    if root.is_file():
        yield top, root, False
        return
    count = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(
            d
            for d in dirs
            if d.isidentifier() and d != "__pycache__" and not os.path.islink(os.path.join(folder, d))
        )
        rel = Path(folder).relative_to(root).parts
        for file_name in sorted(files):
            if not file_name.endswith(".py"):
                continue
            stem = file_name[:-3]
            path = Path(folder) / file_name
            if not stem.isidentifier() or path.is_symlink():
                continue
            count += 1
            if count > MAX_FILES:
                return
            if stem == "__init__":
                yield ".".join([top, *rel]), path, True
            else:
                yield ".".join([top, *rel, stem]), path, False


def load_modules(
    roots: list[tuple[str, Path]], display_root: Path | None = None
) -> tuple[dict, list[str], list[str]]:
    """Parse every module under the given (import name, path) roots.

    Returns (modules, messages about skipped files, names of skipped modules).
    """
    modules: dict[str, RawModule] = {}
    skipped: list[str] = []
    skipped_modules: list[str] = []
    for top, root in roots:
        for name, path, is_package in _module_files(root, top):
            try:
                shown = path.relative_to(display_root).as_posix() if display_root else path.name
            except ValueError:
                shown = path.name
            before = len(skipped)
            try:
                if path.stat().st_size > MAX_SOURCE_BYTES:
                    skipped.append(f"{shown}: larger than {MAX_SOURCE_BYTES} bytes")
                else:
                    modules[name] = parse_module(path.read_bytes(), name, shown, is_package)
            except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
                reason = exc.msg if isinstance(exc, SyntaxError) else exc.__class__.__name__
                skipped.append(f"{shown}: cannot parse ({reason})")
            except OSError as exc:
                skipped.append(f"{shown}: cannot read ({exc.strerror or exc.__class__.__name__})")
            if len(skipped) > before:
                skipped_modules.append(name)
    return modules, skipped, skipped_modules


def extract_api(
    roots: list[tuple[str, Path]],
    version: str | None = None,
    private_modules: tuple[str, ...] = (),
    display_root: Path | None = None,
) -> Snapshot:
    """Build the public API snapshot for the packages at ``roots``."""
    modules, skipped, skipped_modules = load_modules(roots, display_root)
    snap = Resolver(modules, private_modules).build()
    snap.version = version
    snap.skipped = skipped
    snap.skipped_modules = skipped_modules
    return snap
