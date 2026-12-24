import contextlib
import sys

import pytest

from breakcheck.check import Options, snapshot_from_dir
from breakcheck.extract import is_public_module, parse_module, stdlib_mro
from breakcheck.model import Attr, Class, External, Func, Snapshot


def test_function_parameters_kinds_defaults_and_annotations(api):
    snap = api({"__init__.py": "def f(a, /, b: int, c=1, *args, d, e: str = 'x', **kw) -> bool: ...\n"})
    f = snap.lookup("pkg.f")
    assert isinstance(f, Func)
    assert [(p.name, p.kind, p.default, p.annotation) for p in f.params] == [
        ("a", "posonly", None, None),
        ("b", "pos", None, "int"),
        ("c", "pos", "1", None),
        ("args", "vararg", None, None),
        ("d", "kwonly", None, None),
        ("e", "kwonly", "'x'", "str"),
        ("kw", "varkw", None, None),
    ]
    assert f.signature() == "def f(a, /, b: int, c=1, *args, d, e: str = 'x', **kw) -> bool"


def test_underscore_names_are_private(api):
    snap = api({"__init__.py": "def public(): ...\ndef _private(): ...\n_X = 1\nY = 2\n"})
    assert sorted(snap.paths) == ["pkg.Y", "pkg.public"]
    assert "_private" in snap.modules["pkg"].hidden


def test_all_wins_over_underscore_rule(api):
    snap = api({"__init__.py": "__all__ = ['_odd', 'a']\ndef _odd(): ...\ndef a(): ...\ndef b(): ...\n"})
    assert sorted(snap.paths) == ["pkg._odd", "pkg.a"]
    assert snap.modules["pkg"].has_all


def test_all_built_in_pieces(api):
    source = """
    from . import sub
    __all__ = ["a"]
    __all__ += ["b"]
    __all__.extend(["c"])
    __all__.append("d")
    __all__ += sub.__all__
    a = b = c = d = 1
    from .sub import *
    """
    snap = api({"__init__.py": source, "sub.py": "__all__ = ['e']\ndef e(): ...\ndef hidden(): ...\n"})
    assert {p for p in snap.paths if p.count(".") == 1} == {"pkg.a", "pkg.b", "pkg.c", "pkg.d", "pkg.e"}


def test_dynamic_all_falls_back_to_underscore_rule(api):
    snap = api({"__init__.py": "__all__ = [n for n in dir() if n.isupper()]\ndef f(): ...\n_g = 1\n"})
    assert sorted(snap.paths) == ["pkg.f"]
    assert not snap.modules["pkg"].has_all


def test_private_module_is_skipped_but_reexport_is_public(api):
    snap = api(
        {"__init__.py": "from ._impl import Thing\n", "_impl.py": "class Thing:\n    def go(self): ...\n"}
    )
    assert sorted(snap.paths) == ["pkg.Thing"]
    assert snap.paths["pkg.Thing"] == "pkg._impl.Thing"
    assert "pkg._impl" not in snap.modules


def test_imports_in_a_plain_module_are_not_public(api):
    snap = api(
        {
            "__init__.py": "",
            "mod.py": "import os\nfrom .other import helper\ndef f(): ...\n",
            "other.py": "def helper(): ...\n",
        }
    )
    assert "pkg.mod.helper" not in snap.paths and "pkg.mod.os" not in snap.paths
    assert "pkg.mod.f" in snap.paths


def test_explicit_reexport_form_is_public(api):
    snap = api(
        {
            "__init__.py": "",
            "mod.py": "from .other import helper as helper\n",
            "other.py": "def helper(): ...\n",
        }
    )
    assert snap.paths["pkg.mod.helper"] == "pkg.other.helper"


def test_star_import_and_chained_reexport(api):
    files = {
        "__init__.py": "from .a import *\n",
        "a.py": "from .b import deep\n__all__ = ['deep', 'A']\nclass A: ...\n",
        "b.py": "def deep(x): ...\n",
    }
    snap = api(files)
    assert snap.paths["pkg.deep"] == "pkg.b.deep" and snap.paths["pkg.A"] == "pkg.a.A"


def test_import_cycles_do_not_hang(api):
    files = {
        "__init__.py": "from .a import *\nfrom .b import x\n",
        "a.py": "from .b import *\nfrom . import *\n",
        "b.py": "from .a import *\nfrom .a import x\n",
    }
    assert isinstance(api(files), Snapshot)


def test_reexport_from_outside_is_external(api):
    snap = api({"__init__.py": "from json import JSONDecodeError\n__all__ = ['JSONDecodeError', 'ghost']\n"})
    assert isinstance(snap.lookup("pkg.JSONDecodeError"), External)
    assert snap.lookup("pkg.JSONDecodeError").target == "json.JSONDecodeError"
    assert snap.paths["pkg.ghost"].startswith("ext:?")


def test_tests_and_vendored_folders_are_private():
    assert is_public_module("pkg.api")
    for name in (
        "pkg._x",
        "pkg.tests.test_a",
        "pkg.vendor.six",
        "pkg.packages.six",
        "pkg.__main__",
        "pkg.testsuite",
    ):
        assert not is_public_module(name)
    assert not is_public_module("pkg.internal.x", ("pkg.internal*",))


def test_conditional_definitions_are_seen(api):
    source = """
    import sys
    try:
        import fast
        def speed(): ...
    except ImportError:
        def speed(slow=True): ...
    if sys.version_info >= (3, 12):
        def modern(a): ...
    else:
        def modern(a, b): ...
    with open(__file__) as fh:
        INSIDE = 1
    if __name__ == "__main__":
        def cli_only(): ...
    """
    snap = api({"__init__.py": source})
    assert snap.lookup("pkg.speed").signature() == "def speed()"
    assert snap.lookup("pkg.modern").signature() == "def modern(a)"
    assert "pkg.INSIDE" in snap.paths and "pkg.cli_only" not in snap.paths


def test_type_checking_branch_does_not_hide_the_runtime_one(api):
    source = """
    from typing import TYPE_CHECKING
    if TYPE_CHECKING:
        def f(a: int) -> int: ...
    else:
        def f(a, b=2): ...
    """
    assert api({"__init__.py": source}).lookup("pkg.f").signature() == "def f(a, b=2)"


def test_overloads_keep_the_implementation(api):
    source = """
    from typing import overload
    @overload
    def f(a: int) -> int: ...
    @overload
    def f(a: str) -> str: ...
    def f(a, flag=False): ...
    """
    f = api({"__init__.py": source}).lookup("pkg.f")
    assert f.overloads == 2 and f.signature() == "def f(a, flag=False)"


def test_class_members_kinds(api):
    source = """
    class C:
        LIMIT = 3
        name: str
        def __init__(self, a, b=1):
            self.a = a
            self._hidden = b
        def method(self, x): ...
        @staticmethod
        def s(x): ...
        @classmethod
        def c(cls, x): ...
        @property
        def p(self) -> int: ...
        @p.setter
        def p(self, value): ...
        def _private(self): ...
        async def co(self): ...
        old_name = method
    """
    cls = api({"__init__.py": source}).lookup("pkg.C")
    assert isinstance(cls, Class)
    kinds = {name: getattr(m, "kind", None) for name, m in cls.members.items()}
    assert kinds == {
        "LIMIT": "attribute", "name": "attribute", "__init__": "method", "method": "method", "s": "staticmethod",
        "c": "classmethod", "p": "property", "co": "method", "a": "instance", "old_name": "method",
    }  # fmt: skip
    assert cls.members["__init__"].signature() == "def __init__(a, b=1)"
    assert cls.members["c"].signature() == "@classmethod def c(x)"
    assert cls.members["co"].is_async


def test_inheritance_is_flattened_inside_the_package(api):
    files = {
        "__init__.py": "from .base import _Base\nclass Child(_Base):\n    def own(self): ...\n",
        "base.py": "class _Root:\n    def root(self): ...\nclass _Base(_Root):\n    def inherited(self): ...\n",
    }
    cls = api(files).lookup("pkg.Child")
    assert {"own", "inherited", "root"} <= set(cls.members)
    assert cls.ancestors == ["pkg.base._Base", "pkg.base._Root"]


def test_inheritance_cycle_does_not_recurse_forever(api):
    snap = api(
        {"__init__.py": "from .b import B\nclass A(B): ...\n", "b.py": "from . import A\nclass B(A): ...\n"}
    )
    assert isinstance(snap.lookup("pkg.A"), Class)


def test_exception_and_enum_detection(api):
    source = """
    import enum
    from enum import IntEnum
    class MyError(IOError): ...
    class Deep(MyError): ...
    class Color(enum.Enum):
        RED = 1
        def describe(self): ...
    class Level(IntEnum):
        LOW = 0
    class Plain: ...
    """
    snap = api({"__init__.py": source})
    err = snap.lookup("pkg.Deep")
    assert err.is_exception and "builtins.OSError" in err.ancestors and "builtins.Exception" in err.ancestors
    assert snap.lookup("pkg.Color").is_enum and snap.lookup("pkg.Level").is_enum
    assert snap.lookup("pkg.Color").members["RED"].kind == "enum-member"
    assert not snap.lookup("pkg.Plain").is_exception and not snap.lookup("pkg.Plain").is_enum


def test_stdlib_mro_lookup():
    assert stdlib_mro("builtins.IOError")[0] == "builtins.OSError"
    assert "collections.abc.Mapping" in stdlib_mro("collections.abc.MutableMapping")
    assert stdlib_mro("somewhere.else.Thing") is None
    assert stdlib_mro("builtins.len") is None


def test_dataclass_init_is_synthesised(api):
    source = """
    from dataclasses import dataclass, field, KW_ONLY
    from typing import ClassVar
    @dataclass
    class Point:
        x: int
        y: int = 0
        tags: list = field(default_factory=list)
        cache: dict = field(init=False, default_factory=dict)
        registry: ClassVar[dict] = {}
        _: KW_ONLY
        label: str = ""
    @dataclass(kw_only=True)
    class Child(Point):
        z: int = 0
    @dataclass
    class Manual:
        a: int
        def __init__(self, other): ...
    """
    snap = api({"__init__.py": source})
    init = snap.lookup("pkg.Point").members["__init__"]
    assert init.synthesized
    assert init.signature() == "def __init__(x: int, y: int = 0, tags: list = <factory>, *, label: str = '')"
    child = snap.lookup("pkg.Child").members["__init__"]
    assert [p.name for p in child.params] == ["x", "y", "tags", "label", "z"]
    assert snap.lookup("pkg.Manual").members["__init__"].signature() == "def __init__(other)"


def test_attrs_and_namedtuple_inits(api):
    source = """
    import attr
    from typing import NamedTuple
    @attr.s
    class A:
        _x = attr.ib()
        y = attr.ib(default=3)
    class N(NamedTuple):
        a: int
        b: str = "b"
    """
    snap = api({"__init__.py": source})
    assert snap.lookup("pkg.A").members["__init__"].signature() == "def __init__(x, y=3)"
    assert snap.lookup("pkg.N").members["__init__"].signature() == "def __init__(a: int, b: str = 'b')"


def test_constants_aliases_and_plumbing(api):
    source = """
    import logging
    from typing import TypeVar
    T = TypeVar("T")
    log = logging.getLogger(__name__)
    MAX = 10
    names = ("a", "b")
    def _impl(): ...
    run = _impl
    computed = len("abc")
    """
    snap = api({"__init__.py": source})
    assert "pkg.T" not in snap.paths and "pkg.log" not in snap.paths
    assert snap.lookup("pkg.MAX").kind == "constant" and snap.lookup("pkg.MAX").value == "10"
    assert isinstance(snap.lookup("pkg.run"), Func)
    assert isinstance(snap.lookup("pkg.computed"), Attr) and snap.lookup("pkg.computed").value is None


def test_deprecated_decorator_and_async_generator(api):
    source = """
    from warnings import deprecated
    @deprecated("use g")
    def f(): ...
    async def agen():
        yield 1
    async def coro():
        def inner():
            yield 1
    """
    snap = api({"__init__.py": source})
    assert snap.lookup("pkg.f").deprecated
    assert snap.lookup("pkg.agen").is_generator and not snap.lookup("pkg.coro").is_generator


def test_module_getattr_is_recorded(api):
    snap = api({"__init__.py": "def __getattr__(name): ...\n"})
    assert snap.modules["pkg"].has_getattr and "pkg.__getattr__" not in snap.paths


def test_source_is_never_executed(api, tmp_path):
    marker = tmp_path / "executed.txt"
    source = f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit(1)\ndef f(): ...\n"
    snap = api({"__init__.py": source})
    assert "pkg.f" in snap.paths and not marker.exists()
    assert "pkg" not in sys.modules


def test_broken_file_is_skipped_not_fatal(api):
    snap = api({"__init__.py": "def ok(): ...\n", "broken.py": "def (:\n", "py2.py": "print 'hello'\n"})
    assert "pkg.ok" in snap.paths
    assert sorted(snap.skipped_modules) == ["pkg.broken", "pkg.py2"]
    assert any("broken.py: cannot parse" in line for line in snap.skipped)


def test_empty_package_and_empty_file(api):
    snap = api({"__init__.py": "", "empty.py": ""})
    assert snap.paths == {} and sorted(snap.modules) == ["pkg", "pkg.empty"]


def test_crlf_bom_tabs_and_unicode(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    source = "# -*- coding: utf-8 -*-\r\ndef grüße(名前='🙂', *, π=3.14):\r\n\treturn 1\r\nSMILE = '🙂'\r\n"
    (pkg / "__init__.py").write_bytes(b"\xef\xbb\xbf" + source.encode("utf-8"))
    (pkg / "latin.py").write_bytes("# coding: latin-1\nNAME = 'caf\xe9'\n".encode("latin-1"))
    snap = snapshot_from_dir(pkg, None, Options())
    assert snap.lookup("pkg.grüße").signature() == "def grüße(名前='🙂', *, π=3.14)"
    assert snap.lookup("pkg.SMILE").value == "'🙂'"
    assert snap.lookup("pkg.latin.NAME").value == "'café'"
    assert snap.lookup("pkg.grüße").line == 2


def test_null_bytes_and_binary_junk_are_skipped(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    (pkg / "junk.py").write_bytes(b"\x00\xff\xfe\x00binary")
    snap = snapshot_from_dir(pkg, None, Options())
    assert snap.skipped_modules == ["pkg.junk"] and "pkg.X" in snap.paths


def test_huge_module_is_handled(api):
    source = "".join(f"def f{i}(a, b={i}, *, c=None) -> int: ...\n" for i in range(20_000))
    snap = api({"__init__.py": source})
    assert len(snap.paths) == 20_000 and snap.lines == 20_001


def test_deeply_nested_expression_does_not_crash():
    source = "X = " + "(" * 3000 + "1" + ")" * 3000 + "\n"
    # being rejected cleanly is fine; crashing the interpreter is not
    with contextlib.suppress(SyntaxError, RecursionError, MemoryError, ValueError):
        parse_module(source, "m", "m.py", False)


def test_long_default_is_clipped(api):
    snap = api({"__init__.py": f"def f(a={'x' * 500!r}): ...\n"})
    assert len(snap.lookup("pkg.f").params[0].default) <= 160


def test_snapshot_round_trips_through_json(api):
    source = """
    import enum
    class E(enum.Enum):
        A = 1
    class C(ValueError):
        def m(self, a, *, b=2) -> None: ...
    def f(): ...
    X = 1
    from os import path
    __all__ = ["E", "C", "f", "X", "path"]
    """
    snap = api({"__init__.py": source}, version="1.0")
    again = Snapshot.from_dict(snap.to_dict())
    assert again.to_dict() == snap.to_dict()
    with pytest.raises(ValueError):
        Snapshot.from_dict({"format": 99})


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need extra rights on Windows")
def test_symlinked_files_and_folders_are_not_followed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    (pkg / "linked").symlink_to(outside, target_is_directory=True)
    (pkg / "alias.py").symlink_to(outside / "secret.py")
    snap = snapshot_from_dir(pkg, None, Options())
    assert sorted(snap.paths) == ["pkg.X"]


def test_slots_declare_instance_attributes(api):
    source = """
    class A:
        __slots__ = ("name", "value", "_private", "__weakref__")
    class B:
        __slots__ = "only"
    class C:
        __slots__ = make_slots()
    """
    snap = api({"__init__.py": source})
    assert sorted(snap.lookup("pkg.A").members) == ["name", "value"]
    assert snap.lookup("pkg.A").members["name"].kind == "instance"
    assert list(snap.lookup("pkg.B").members) == ["only"] and snap.lookup("pkg.C").members == {}


def test_decorator_applied_by_hand_keeps_the_class(api):
    source = """
    class Attribute:
        def evolve(self, **changes): ...
    Attribute = _add_hash(_add_eq(Attribute))
    def helper(a): ...
    helper = cached(helper)
    Other = factory("Other")
    """
    snap = api({"__init__.py": source})
    assert (
        isinstance(snap.lookup("pkg.Attribute"), Class) and "evolve" in snap.lookup("pkg.Attribute").members
    )
    assert isinstance(snap.lookup("pkg.helper"), Func) and isinstance(snap.lookup("pkg.Other"), Attr)
