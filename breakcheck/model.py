"""The data model: what a public API snapshot is made of.

Everything here is plain data that can be written to JSON and read back, so a
snapshot can be saved once (``breakcheck dump``) and compared later.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

SNAPSHOT_FORMAT = 1

# Parameter kinds, in the order Python requires them in a signature.
POSONLY = "posonly"
POS = "pos"
VARARG = "vararg"
KWONLY = "kwonly"
VARKW = "varkw"


@dataclass
class Param:
    name: str
    kind: str = POS
    default: str | None = None  # source text of the default, None = required
    annotation: str | None = None

    def render(self) -> str:
        text = self.name
        if self.kind == VARARG:
            text = "*" + text
        elif self.kind == VARKW:
            text = "**" + text
        if self.annotation:
            text += f": {self.annotation}"
        if self.default is not None:
            text += (" = " if self.annotation else "=") + self.default
        return text


@dataclass
class Func:
    name: str
    params: list[Param] = field(default_factory=list)
    returns: str | None = None
    is_async: bool = False
    is_generator: bool = False  # the body contains `yield`
    kind: str = "function"  # function | method | staticmethod | classmethod | property
    decorators: list[str] = field(default_factory=list)
    deprecated: bool = False
    overloads: int = 0
    synthesized: bool = False  # __init__ built from dataclass / attrs / NamedTuple fields
    origin: str = ""
    file: str = ""
    line: int = 0
    type: str = "func"

    def signature(self, name: str | None = None) -> str:
        label = name or self.name
        if self.kind == "property":
            return f"property {label}" + (f" -> {self.returns}" if self.returns else "")
        parts: list[str] = []
        seen_posonly = False
        star_done = False
        for p in self.params:
            if p.kind != POSONLY and seen_posonly:
                parts.append("/")
                seen_posonly = False
            if p.kind == POSONLY:
                seen_posonly = True
            if p.kind == VARARG:
                star_done = True
            if p.kind == KWONLY and not star_done:
                parts.append("*")
                star_done = True
            parts.append(p.render())
        if seen_posonly:
            parts.append("/")
        prefix = "async def " if self.is_async else "def "
        if self.kind in ("staticmethod", "classmethod"):
            prefix = f"@{self.kind} " + prefix
        text = f"{prefix}{label}({', '.join(parts)})"
        if self.returns:
            text += f" -> {self.returns}"
        return text


@dataclass
class Attr:
    name: str
    value: str | None = None  # repr of a literal value, when it is one
    annotation: str | None = None
    kind: str = "attribute"  # attribute | constant | instance | class | enum-member
    origin: str = ""
    file: str = ""
    line: int = 0
    type: str = "attr"

    def signature(self, name: str | None = None) -> str:
        text = name or self.name
        if self.annotation:
            text += f": {self.annotation}"
        if self.value is not None:
            text += f" = {self.value}"
        return text


@dataclass
class Class:
    name: str
    bases: list[str] = field(default_factory=list)  # as written, resolved to dotted names
    ancestors: list[str] = field(default_factory=list)  # every class above this one
    opaque_bases: list[str] = field(default_factory=list)  # bases whose members we cannot see
    members: dict[str, Func | Attr] = field(default_factory=dict)  # own + inherited
    decorators: list[str] = field(default_factory=list)
    is_enum: bool = False
    is_exception: bool = False
    deprecated: bool = False
    has_getattr: bool = False
    origin: str = ""
    file: str = ""
    line: int = 0
    type: str = "class"

    def signature(self, name: str | None = None) -> str:
        label = name or self.name
        return f"class {label}({', '.join(self.bases)})" if self.bases else f"class {label}"


@dataclass
class External:
    """A public name that points outside the analysed package (or could not be resolved)."""

    name: str
    target: str = ""
    origin: str = ""
    file: str = ""
    line: int = 0
    type: str = "external"

    def signature(self, name: str | None = None) -> str:
        return f"{name or self.name} (re-export of {self.target})"


Symbol = Func | Attr | Class | External


@dataclass
class ModuleInfo:
    name: str
    file: str = ""
    has_all: bool = False
    has_getattr: bool = False
    hidden: list[str] = field(default_factory=list)  # names that exist but are not public


@dataclass
class Snapshot:
    """The public API of one version of one distribution."""

    packages: list[str] = field(default_factory=list)
    version: str | None = None
    modules: dict[str, ModuleInfo] = field(default_factory=dict)  # public modules only
    symbols: dict[str, Symbol] = field(default_factory=dict)  # origin -> definition
    paths: dict[str, str] = field(default_factory=dict)  # public dotted path -> origin
    files: int = 0
    lines: int = 0
    skipped: list[str] = field(default_factory=list)  # files that could not be parsed
    skipped_modules: list[str] = field(default_factory=list)  # their module names

    def lookup(self, path: str) -> Symbol | None:
        origin = self.paths.get(path)
        return self.symbols.get(origin) if origin else None

    def to_dict(self) -> dict:
        return {
            "format": SNAPSHOT_FORMAT,
            "packages": self.packages,
            "version": self.version,
            "files": self.files,
            "lines": self.lines,
            "skipped": self.skipped,
            "skipped_modules": self.skipped_modules,
            "modules": {k: asdict(v) for k, v in sorted(self.modules.items())},
            "symbols": {k: asdict(v) for k, v in sorted(self.symbols.items())},
            "paths": dict(sorted(self.paths.items())),
        }

    @classmethod
    def from_dict(cls, data: dict) -> Snapshot:
        if not isinstance(data, dict) or data.get("format") != SNAPSHOT_FORMAT:
            raise ValueError("not a breakcheck snapshot (wrong or missing 'format')")
        snap = cls(
            packages=list(data.get("packages", [])),
            version=data.get("version"),
            files=int(data.get("files", 0)),
            lines=int(data.get("lines", 0)),
            skipped=list(data.get("skipped", [])),
            skipped_modules=list(data.get("skipped_modules", [])),
        )
        for name, raw in data.get("modules", {}).items():
            snap.modules[name] = ModuleInfo(**raw)
        for origin, raw in data.get("symbols", {}).items():
            snap.symbols[origin] = _symbol_from_dict(raw)
        snap.paths = dict(data.get("paths", {}))
        return snap


def _func_from_dict(raw: dict) -> Func:
    raw = dict(raw)
    raw["params"] = [Param(**p) for p in raw.get("params", [])]
    return Func(**raw)


def _symbol_from_dict(raw: dict) -> Symbol:
    kind = raw.get("type")
    if kind == "func":
        return _func_from_dict(raw)
    if kind == "attr":
        return Attr(**raw)
    if kind == "external":
        return External(**raw)
    if kind == "class":
        raw = dict(raw)
        members = {}
        for name, m in raw.get("members", {}).items():
            members[name] = _func_from_dict(m) if m.get("type") == "func" else Attr(**m)
        raw["members"] = members
        return Class(**raw)
    raise ValueError(f"unknown symbol type in snapshot: {kind!r}")
