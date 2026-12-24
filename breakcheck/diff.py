"""Compare two API snapshots and list every change, each with a stable rule id.

The comparison is by *public path* (``package.module.Name``): a caller wrote
that path in an import, so that path must keep working. When one definition is
reachable through several paths (defined in ``pkg.core`` and re-exported from
``pkg``), a change inside it is reported once, under its shortest path, with
the other paths listed as aliases.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from .extract import OBJECT_DUNDERS, stdlib_class
from .model import KWONLY, POS, POSONLY, VARARG, VARKW, Attr, Class, External, Func, Snapshot
from .rules import BREAKING, MINOR, RULES, WARNING

_IGNORED_BASES = frozenset({"Generic", "Protocol", "object", "ABC"})
# Decorators that do not change how a function is called.
_TRANSPARENT_DECORATORS = frozenset(
    {
        "staticmethod", "classmethod", "property", "cached_property", "overload", "abstractmethod", "override",
        "final", "cache", "lru_cache", "wraps", "contextmanager", "asynccontextmanager", "deprecated",
        "no_type_check", "abstractproperty", "abstractclassmethod", "abstractstaticmethod", "coroutine",
    }
)  # fmt: skip
# Dunder methods whose removal a caller can notice (used through syntax or `with`).
_PROTOCOL_DUNDERS = frozenset(
    {
        "__call__", "__iter__", "__next__", "__getitem__", "__setitem__", "__delitem__", "__contains__",
        "__len__", "__enter__", "__exit__", "__aenter__", "__aexit__", "__aiter__", "__anext__", "__await__",
    }
)  # fmt: skip
# Dunder methods that callers invoke with named arguments.
_CALLED_DUNDERS = frozenset({"__init__", "__new__", "__call__", "__init_subclass__", "__class_getitem__"})
_AWAITABLE = re.compile(
    r"Awaitable|Coroutine|Future|Task|AsyncIterator|AsyncGenerator|AsyncIterable|AsyncContextManager"
)
_VERSION_NAME = re.compile(r"version|release|revision|build|copyright|date|year", re.IGNORECASE)
_ANNOTATION_PREFIX = re.compile(r"\b(?:typing_extensions|typing|collections\.abc|t|te|_t)\.")
_BUILTIN_GENERICS = {
    "List": "list",
    "Dict": "dict",
    "Tuple": "tuple",
    "Set": "set",
    "FrozenSet": "frozenset",
    "Type": "type",
    "Text": "str",
    "NoneType": "None",
}


@dataclass
class Finding:
    rule: str
    level: str
    symbol: str  # public dotted path, with ".member" for class members
    message: str  # what changed and why it breaks a caller
    old: str | None = None  # old signature
    new: str | None = None  # new signature
    file: str = ""
    line: int = 0
    aliases: list[str] = field(default_factory=list)
    key: str = ""  # extra detail that makes the fingerprint unique (parameter name)
    suppressed_by: str | None = None

    @property
    def slug(self) -> str:
        return RULES[self.rule].slug

    @property
    def title(self) -> str:
        return RULES[self.rule].title

    @property
    def fingerprint(self) -> str:
        text = f"{self.rule}|{self.symbol}|{self.key}"
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict:
        return {
            "rule": self.rule,
            "slug": self.slug,
            "level": self.level,
            "symbol": self.symbol,
            "message": self.message,
            "old": self.old,
            "new": self.new,
            "file": self.file,
            "line": self.line,
            "aliases": self.aliases,
            "fingerprint": self.fingerprint,
        }


# -- annotations (approximate on purpose) -----------------------------------


def _split_top(text: str, sep: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


def annotation_members(text: str | None) -> frozenset[str] | None:
    """The members of a union annotation as a set of normalised strings.

    ``Optional[int]``, ``Union[int, None]`` and ``int | None`` all give
    ``{"int", "None"}``. Returns None when the text is missing or was clipped.
    This is string work, not type checking: ``Sequence[str]`` and ``list[str]``
    are simply two different strings.
    """
    if not text or text.endswith("..."):
        return None
    text = _ANNOTATION_PREFIX.sub("", text.replace(" ", "").replace('"', "").replace("'", ""))
    members: set[str] = set()
    stack = [text]
    while stack:
        item = stack.pop()
        pieces = _split_top(item, "|")
        if len(pieces) > 1:
            stack.extend(pieces)
        elif item.startswith("Optional[") and item.endswith("]"):
            stack.append(item[9:-1])
            members.add("None")
        elif item.startswith("Union[") and item.endswith("]"):
            stack.extend(_split_top(item[6:-1], ","))
        elif item:
            head, bracket, rest = item.partition("[")
            members.add(_BUILTIN_GENERICS.get(head, head) + bracket + rest)
    return frozenset(members)


def annotation_change(old: str | None, new: str | None) -> str | None:
    """``"widened"``, ``"narrowed"`` or None (same, unknown, or not comparable)."""
    a, b = annotation_members(old), annotation_members(new)
    if a is None or b is None or a == b:
        return None
    if a < b:
        return "widened"
    if b < a:
        return "narrowed"
    return None


# -- the differ -----------------------------------------------------------------


class _Differ:
    def __init__(self, old: Snapshot, new: Snapshot) -> None:
        self.old = old
        self.new = new
        self.findings: list[Finding] = []
        self.old_paths_of: dict[str, list[str]] = {}
        for path, origin in old.paths.items():
            self.old_paths_of.setdefault(origin, []).append(path)
        self.new_paths_of: dict[str, list[str]] = {}
        for path, origin in new.paths.items():
            self.new_paths_of.setdefault(origin, []).append(path)
        self._compared: set[tuple[str, str]] = set()
        self._members_done: set[tuple[str, str]] = set()
        self._aliases: list[str] = []

    def emit(
        self,
        rule: str,
        symbol: str,
        detail: str,
        old: str | None = None,
        new: str | None = None,
        where: object = None,
        key: str = "",
    ) -> None:
        info = RULES[rule]
        aliases = [a for a in self._aliases if a != symbol]
        for owner in self._aliases:
            if symbol.startswith(owner + "."):  # a class member: show the member under each class path
                tail = symbol[len(owner) :]
                aliases = [a + tail for a in self._aliases if a != owner]
                break
        self.findings.append(
            Finding(
                rule=rule,
                level=info.level,
                symbol=symbol,
                message=f"{detail} {info.why}",
                old=old,
                new=new,
                file=getattr(where, "file", "") or "",
                line=getattr(where, "line", 0) or 0,
                aliases=aliases[:8],
                key=key,
            )
        )

    # -- top level ---------------------------------------------------------
    def run(self) -> list[Finding]:
        old, new = self.old, self.new
        self.unparsed = set(old.skipped_modules) | set(new.skipped_modules)
        removed_modules = sorted(m for m in old.modules if m not in new.modules and not self._unparsed(m))
        for mod in removed_modules:
            count = sum(1 for p in old.paths if p.rsplit(".", 1)[0] == mod)
            self._aliases = []
            self.emit(
                "BC001",
                mod,
                f"Module `{mod}` existed in the old version ({count} public names) and is gone.",
                old=f"module {mod}",
                where=old.modules[mod],
            )
        for path in sorted(old.paths, key=lambda p: (p.count("."), p)):
            mod = path.rsplit(".", 1)[0]
            if mod not in new.modules or self._unparsed(mod):
                continue
            old_sym = old.symbols[old.paths[path]]
            self._aliases = sorted(self.old_paths_of[old.paths[path]], key=lambda p: (p.count("."), p))
            if path not in new.paths:
                self._removed(path, mod, old_sym)
                continue
            new_sym = new.symbols[new.paths[path]]
            pair = (old.paths[path], new.paths[path])
            if pair in self._compared:
                continue
            self._compared.add(pair)
            self._compare(path, old_sym, new_sym)
        self._added()
        order = {BREAKING: 0, WARNING: 1, MINOR: 2}
        self.findings.sort(key=lambda f: (order[f.level], f.symbol, f.rule, f.key))
        return self.findings

    def _unparsed(self, module: str) -> bool:
        """True when this module (or a package above it) could not be parsed on one side."""
        parts = module.split(".")
        return any(".".join(parts[:i]) in self.unparsed for i in range(1, len(parts) + 1))

    def _removed(self, path: str, mod: str, old_sym: object) -> None:
        name = path.rsplit(".", 1)[1]
        info = self.new.modules[mod]
        sig = old_sym.signature(name)
        if isinstance(old_sym, External):
            if old_sym.origin.startswith("ext:?"):
                return  # the old name could not be resolved either; nothing certain to say
            if name not in info.hidden:
                self.emit("BC004", path, f"`{path}` (a re-exported name) is gone.", old=sig, where=old_sym)
            return
        if name in info.hidden:
            self.emit(
                "BC150",
                path,
                f"`{name}` is still defined in `{mod}` but is no longer in its public list.",
                old=sig,
                where=old_sym,
            )
            return
        if info.has_getattr:
            self.emit(
                "BC109", path, f"`{path}` is no longer defined in the module source.", old=sig, where=old_sym
            )
            return
        rule = "BC002" if isinstance(old_sym, Class) else "BC003" if isinstance(old_sym, Func) else "BC004"
        self.emit(rule, path, f"`{path}` existed in the old version and is gone.", old=sig, where=old_sym)

    def _added(self) -> None:
        old, new = self.old, self.new
        self._aliases = []
        for mod in sorted(m for m in new.modules if m not in old.modules and not self._unparsed(m)):
            self.emit("BC201", mod, f"Module `{mod}` is new.", new=f"module {mod}", where=new.modules[mod])
        seen: set[str] = set()
        for path in sorted(new.paths, key=lambda p: (p.count("."), p)):
            if path in old.paths or path.rsplit(".", 1)[0] not in old.modules:
                continue
            if self._unparsed(path.rsplit(".", 1)[0]):
                continue
            origin = new.paths[path]
            if origin in seen:
                continue
            seen.add(origin)
            sym = new.symbols[origin]
            if origin in old.symbols and self.old_paths_of.get(origin):
                continue  # an existing definition gained one more public path
            name = path.rsplit(".", 1)[1]
            rule = "BC202" if isinstance(sym, Class) else "BC203" if isinstance(sym, Func) else "BC204"
            self.emit(rule, path, f"`{path}` is new.", new=sym.signature(name), where=sym)

    # -- symbol against symbol ------------------------------------------------
    def _compare(self, path: str, old_sym: object, new_sym: object) -> None:
        name = path.rsplit(".", 1)[1]
        if isinstance(old_sym, External) or isinstance(new_sym, External):
            return
        if isinstance(old_sym, Class) and isinstance(new_sym, Class):
            self._compare_classes(path, old_sym, new_sym)
        elif isinstance(old_sym, Func) and isinstance(new_sym, Func):
            self._compare_funcs(path, name, old_sym, new_sym)
        elif isinstance(old_sym, Attr) and isinstance(new_sym, Attr):
            self._compare_attrs(path, name, old_sym, new_sym)
        elif isinstance(old_sym, Class) and isinstance(new_sym, Func):
            self.emit(
                "BC008",
                path,
                f"`{path}` was a class and is now a function.",
                old=old_sym.signature(name),
                new=new_sym.signature(name),
                where=new_sym,
            )
        elif isinstance(old_sym, Class | Func) and isinstance(new_sym, Attr):
            what = "class" if isinstance(old_sym, Class) else "function"
            self.emit(
                "BC108",
                path,
                f"`{path}` was a {what} defined with `{'class' if what == 'class' else 'def'}` "
                "and is now assigned as a value.",
                old=old_sym.signature(name),
                new=new_sym.signature(name),
                where=new_sym,
            )
        elif isinstance(old_sym, Func) and isinstance(new_sym, Class):
            init = new_sym.members.get("__init__")
            if isinstance(init, Func) and not _stub_only(old_sym):
                self._compare_params(path, name, old_sym, init, new_sym, old_sym.signature(name))

    def _compare_attrs(self, path: str, name: str, old: Attr, new: Attr) -> None:
        if old.value is None or new.value is None or old.value == new.value:
            return
        if _VERSION_NAME.search(name):
            return
        if old.kind not in ("constant", "enum-member") and not name.isupper():
            return
        self.emit(
            "BC107",
            path,
            f"`{path}` changed from {old.value} to {new.value}.",
            old=old.signature(name),
            new=new.signature(name),
            where=new,
            key="value",
        )

    def _compare_funcs(self, path: str, name: str, old: Func, new: Func) -> None:
        old_sig, new_sig = old.signature(name), new.signature(name)
        if new.deprecated and not old.deprecated:
            self.emit(
                "BC110",
                path,
                f"`{path}` gained a deprecation decorator.",
                old_sig,
                new_sig,
                new,
                "deprecated",
            )
        old_prop, new_prop = old.kind == "property", new.kind == "property"
        if old_prop != new_prop:
            was, now = ("property", "method") if old_prop else ("method", "property")
            self.emit(
                "BC022", path, f"`{path}` was a {was} and is now a {now}.", old_sig, new_sig, new, "kind"
            )
            return
        old_flavour, new_flavour = _flavour(old), _flavour(new)
        if old_flavour != new_flavour and not old_prop:
            # a plain function that returns an awaitable is used the same way as `async def`
            if old_flavour == "sync" and not _AWAITABLE.search(old.returns or ""):
                self.emit("BC020", path, f"`{path}` is now `async def`.", old_sig, new_sig, new, "async")
            elif old_flavour != "sync" and not _AWAITABLE.search(new.returns or ""):
                what = (
                    "is no longer `async def`"
                    if new_flavour == "sync"
                    else f"changed from {old_flavour} to {new_flavour}"
                )
                self.emit("BC021", path, f"`{path}` {what}.", old_sig, new_sig, new, "async")
        if old_prop:
            self._compare_returns(path, old, new, old_sig, new_sig)
            return
        if old.kind in ("staticmethod", "classmethod") and new.kind == "method":
            self.emit(
                "BC023",
                path,
                f"`{path}` was a {old.kind} and is now an instance method.",
                old_sig,
                new_sig,
                new,
            )
        if _stub_only(old) or _stub_only(new):
            return  # only @overload stubs are visible: no single signature to compare
        if name.startswith("__") and name not in _CALLED_DUNDERS:
            return  # __getitem__ and friends are used through syntax, never by argument name
        mark = len(self.findings)
        self._compare_params(path, name, old, new, new, old_sig)
        known = {d.rsplit(".", 1)[-1] for d in old.decorators} | _TRANSPARENT_DECORATORS
        added = [
            d for d in new.decorators if d.rsplit(".", 1)[-1] not in known and "deprecat" not in d.lower()
        ]
        if added and any(f.level == BREAKING for f in self.findings[mark:]):
            kept = [f for f in self.findings[mark:] if f.level != BREAKING]
            del self.findings[mark:]
            self.findings.extend(kept)
            self.emit(
                "BC113",
                path,
                f"The written signature of `{path}` changed and it gained the decorator `@{added[0]}`.",
                old_sig,
                new_sig,
                new,
                "decorator",
            )
        self._compare_returns(path, old, new, old_sig, new_sig)

    def _compare_returns(self, path: str, old: Func, new: Func, old_sig: str, new_sig: str) -> None:
        change = annotation_change(old.returns, new.returns)
        if change:
            rule = "BC102" if change == "widened" else "BC103"
            self.emit(
                rule,
                path,
                f"Return annotation of `{path}` {change} from `{old.returns}` to `{new.returns}`.",
                old_sig,
                new_sig,
                new,
                "return",
            )

    def _compare_params(
        self, path: str, name: str, old: Func, new: Func, where: object, old_sig: str
    ) -> None:
        new_sig = new.signature(name)

        def emit(rule: str, detail: str, key: str) -> None:
            self.emit(rule, path, detail, old_sig, new_sig, where, key)

        o_named = [p for p in old.params if p.kind not in (VARARG, VARKW)]
        n_named = [p for p in new.params if p.kind not in (VARARG, VARKW)]
        o_by = {p.name: p for p in o_named}
        n_by = {p.name: p for p in n_named}
        o_pos = [p for p in o_named if p.kind in (POSONLY, POS)]
        n_pos = [p for p in n_named if p.kind in (POSONLY, POS)]
        o_var = any(p.kind == VARARG for p in old.params)
        o_kw = any(p.kind == VARKW for p in old.params)
        n_var = any(p.kind == VARARG for p in new.params)
        n_kw = any(p.kind == VARKW for p in new.params)

        # A parameter with a new name in the same position is a rename, not remove + add.
        renamed: dict[str, str] = {}
        for i, p in enumerate(o_pos):
            if p.name not in n_by and i < len(n_pos) and n_pos[i].name not in o_by:
                renamed[p.name] = n_pos[i].name

        for p in o_named:
            q = n_by.get(p.name)
            if p.name.startswith("_"):
                continue  # a private parameter is not part of the contract
            if q is None and p.name in renamed:
                q = n_by[renamed[p.name]]
                if p.kind != POSONLY:
                    rule = "BC111" if n_kw else "BC018"
                    emit(rule, f"Parameter `{p.name}` of `{path}` is now called `{q.name}`.", p.name)
                if p.default is not None and q.default is None:
                    emit("BC014", f"Parameter `{q.name}` of `{path}` lost its default `{p.default}`.", p.name)
                continue
            if q is None:
                if n_kw or (p.kind == POSONLY and n_var):
                    emit("BC111", f"Parameter `{p.name}` of `{path}` is no longer in the signature.", p.name)
                else:
                    emit("BC010", f"Parameter `{p.name}` of `{path}` was removed.", p.name)
                continue
            if (p.kind == POS and q.kind == KWONLY) or (p.kind == POSONLY and q.kind == KWONLY):
                emit(
                    "BC013", f"Parameter `{p.name}` of `{path}` can no longer be passed by position.", p.name
                )
            elif p.kind in (POS, KWONLY) and q.kind == POSONLY:
                emit("BC015", f"Parameter `{p.name}` of `{path}` can no longer be passed by keyword.", p.name)
            if p.default is not None and q.default is None:
                emit("BC014", f"Parameter `{p.name}` of `{path}` lost its default `{p.default}`.", p.name)
            elif (
                p.default is not None
                and q.default is not None
                and p.default != q.default
                and not (p.default.endswith("...") or q.default.endswith("..."))  # clipped text
            ):
                emit(
                    "BC101",
                    f"Default of `{p.name}` in `{path}` changed from `{p.default}` to `{q.default}`.",
                    p.name + ":default",
                )
            if annotation_change(p.annotation, q.annotation) == "narrowed":
                emit(
                    "BC105",
                    f"Annotation of `{p.name}` in `{path}` narrowed from `{p.annotation}` to `{q.annotation}`.",
                    p.name + ":annotation",
                )

        targets = set(renamed.values())
        still_pos = {p.name for p in n_pos}
        o_order = [p.name for p in o_pos if p.name in still_pos]
        was_pos = {p.name for p in o_pos}
        n_order = [p.name for p in n_pos if p.name in was_pos]
        if o_order != n_order:
            emit(
                "BC012",
                f"Positional order of `{path}` changed from ({', '.join(o_order)}) to ({', '.join(n_order)}).",
                "order",
            )
        else:
            survivors = [j for j, q in enumerate(n_pos) if q.name in was_pos or q.name in targets]
            last = max(survivors) if survivors else -1
            inserted = [
                q.name
                for j, q in enumerate(n_pos)
                if j < last and q.name not in o_by and q.name not in targets
            ]
            if inserted:
                emit(
                    "BC019",
                    f"`{path}` gained positional parameter(s) {', '.join('`' + n + '`' for n in inserted)} "
                    "before existing ones.",
                    "inserted",
                )

        for q in n_named:
            if q.name in o_by or q.name in targets or (q.name.startswith("_") and q.default is not None):
                continue
            was_accepted = (o_kw and q.kind != POSONLY) or (o_var and q.kind in (POS, POSONLY))
            if was_accepted:
                continue  # the old *args / **kwargs already took it; nothing certain to say
            if q.default is None:
                emit("BC011", f"`{path}` gained required parameter `{q.name}`.", q.name)
            else:
                emit("BC206", f"`{path}` gained optional parameter `{q.name}`.", q.name)
        if o_var and not n_var:
            emit("BC112", f"`{path}` no longer accepts extra positional arguments (*args).", "*args")
        if o_kw and not n_kw:
            emit("BC112", f"`{path}` no longer accepts extra keyword arguments (**kwargs).", "**kwargs")

    # -- classes -------------------------------------------------------------
    def _compare_classes(self, path: str, old: Class, new: Class) -> None:
        name = path.rsplit(".", 1)[1]
        old_sig, new_sig = old.signature(name), new.signature(name)
        if new.deprecated and not old.deprecated:
            self.emit(
                "BC110",
                path,
                f"`{path}` gained a deprecation decorator.",
                old_sig,
                new_sig,
                new,
                "deprecated",
            )
        new_opaque = [b for b in new.opaque_bases if b not in old.opaque_bases]
        if not new_opaque:
            self._compare_bases(path, old, new, old_sig, new_sig)
        for member_name, old_member in old.members.items():
            label = f"{path}.{member_name}"
            new_member = new.members.get(member_name)
            # An inherited member is the same object in every subclass: report it once,
            # under the class that defines it when that class is public.
            done_key = (old_member.origin, new_member.origin if new_member is not None else "")
            if done_key in self._members_done:
                continue
            self._members_done.add(done_key)
            owner = old_member.origin.rsplit(".", 1)[0]
            owner_paths = self.old_paths_of.get(owner)
            same_owner = new_member is None or new_member.origin.rsplit(".", 1)[0] == owner
            if owner_paths and same_owner:
                label = min(owner_paths, key=lambda p: (p.count("."), p)) + "." + member_name
            if new_member is None:
                self._member_removed(label, member_name, old, new, old_member, bool(new_opaque))
            elif isinstance(old_member, Func) and isinstance(new_member, Func):
                self._compare_funcs(label, member_name, old_member, new_member)
            elif isinstance(old_member, Attr) and isinstance(new_member, Attr):
                if old.is_enum or member_name.isupper():
                    self._compare_attrs(label, member_name, old_member, new_member)
            elif (
                isinstance(old_member, Attr)
                and isinstance(new_member, Func)
                and new_member.kind != "property"
                and old_member.value is not None  # the old attribute clearly held data, not a callable
            ):
                self.emit(
                    "BC022",
                    label,
                    f"`{label}` was an attribute and is now a method.",
                    old_member.signature(member_name),
                    new_member.signature(member_name),
                    new_member,
                    "kind",
                )
        for member_name, new_member in new.members.items():
            if member_name in old.members or member_name.startswith("__"):
                continue
            label = f"{path}.{member_name}"
            if isinstance(new_member, Func):
                rule = "BC205"
            elif new.is_enum and new_member.kind == "enum-member":
                rule = "BC207"
            else:
                rule = "BC208"
            self.emit(
                rule, label, f"`{label}` is new.", new=new_member.signature(member_name), where=new_member
            )

    def _member_removed(
        self, label: str, name: str, old: Class, new: Class, member: Func | Attr, new_opaque: bool
    ) -> None:
        if name in OBJECT_DUNDERS or (name.startswith("__") and name not in _PROTOCOL_DUNDERS):
            return  # still inherited from object, or not something callers use directly
        if new_opaque:
            return  # the class gained a base we cannot see into; it may provide the member
        for ancestor in new.ancestors:
            cls = stdlib_class(ancestor)
            if cls is not None and hasattr(cls, name):
                return  # inherited from a standard-library base
        sig = member.signature(name)
        if new.has_getattr:
            self.emit("BC109", label, f"`{label}` is no longer defined on the class.", old=sig, where=new)
        elif isinstance(member, Func):
            self.emit(
                "BC005", label, f"`{label}` existed in the old version and is gone.", old=sig, where=new
            )
        elif old.is_enum and member.kind == "enum-member":
            self.emit(
                "BC007", label, f"`{label}` existed in the old version and is gone.", old=sig, where=new
            )
        else:
            self.emit(
                "BC006", label, f"`{label}` existed in the old version and is gone.", old=sig, where=new
            )

    def _lost_bases(self, old: Class, new: Class) -> list[str]:
        """Public or outside ancestors that ``old`` had and ``new`` does not, nearest first."""
        new_ancestors = set(new.ancestors)
        new_last = {a.rsplit(".", 1)[-1] for a in new.ancestors}
        tops = set(self.old.packages)
        lost: list[str] = []
        for ancestor in old.ancestors:
            if ancestor in new_ancestors:
                continue
            last = ancestor.rsplit(".", 1)[-1]
            if last in _IGNORED_BASES:
                continue
            if ancestor.split(".")[0] in tops:
                public = self.old_paths_of.get(ancestor)
                if not public:
                    continue  # a private base class: not part of the contract
                if any(self.new.paths.get(p) in new_ancestors for p in public):
                    continue  # the same public class is still a base (its definition moved)
                if not any(p in self.new.paths for p in public):
                    continue  # the base class itself was removed; reported on its own
            elif last in new_last:
                continue  # same class name from a different module path
            lost.append(ancestor)
        return lost

    def _compare_bases(self, path: str, old: Class, new: Class, old_sig: str, new_sig: str) -> None:
        lost = self._lost_bases(old, new)
        if not lost:
            return
        # A subclass loses whatever its parent lost; say it once, on the parent.
        explained: set[str] = set()
        for ancestor in old.ancestors:
            parent_old = self.old.symbols.get(ancestor)
            for parent_path in self.old_paths_of.get(ancestor, []):
                parent_new = self.new.lookup(parent_path)
                if isinstance(parent_old, Class) and isinstance(parent_new, Class):
                    explained.update(self._lost_bases(parent_old, parent_new))
                    break
        lost = [a for a in lost if a not in explained]
        if not lost:
            return
        first = lost[0]
        shown = first
        public = self.old_paths_of.get(first)
        if public:
            shown = min(public, key=lambda p: (p.count("."), p))
        more = f" (and {len(lost) - 1} more above it)" if len(lost) > 1 else ""
        rule = "BC031" if old.is_exception else "BC030"
        self.emit(
            rule, path, f"`{path}` no longer inherits from `{shown}`{more}.", old_sig, new_sig, new, shown
        )


def _flavour(func: Func) -> str:
    if not func.is_async:
        return "sync"
    return "async generator" if func.is_generator else "coroutine"


def _stub_only(func: Func) -> bool:
    return any(d.rsplit(".", 1)[-1] == "overload" for d in func.decorators)


def diff_snapshots(old: Snapshot, new: Snapshot) -> list[Finding]:
    """Every change from ``old`` to ``new``, breaking ones first."""
    return _Differ(old, new).run()


def count_levels(findings: list[Finding]) -> dict[str, int]:
    counts = {BREAKING: 0, WARNING: 0, MINOR: 0}
    for f in findings:
        counts[f.level] += 1
    return counts
