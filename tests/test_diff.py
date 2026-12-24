import pytest
from conftest import rules_of

from breakcheck.diff import annotation_change, annotation_members


def only(findings, rule):
    found = [f for f in findings if f.rule == rule]
    assert found, f"{rule} not in {[f.rule for f in findings]}"
    return found[0]


# (rule, old source, new source): each pair must produce exactly that one breaking rule.
BREAKING_CASES = [
    ("BC002", "class A: ...\n", ""),
    ("BC003", "def f(): ...\n", ""),
    ("BC004", "LIMIT = 1\n", ""),
    ("BC005", "class A:\n    def m(self): ...\n", "class A: ...\n"),
    ("BC005", "class A:\n    def __iter__(self): ...\n", "class A: ...\n"),
    ("BC006", "class A:\n    x = 1\n", "class A: ...\n"),
    ("BC006", "class A:\n    def __init__(self):\n        self.x = 1\n", "class A:\n    def __init__(self): ...\n"),
    ("BC007", "import enum\nclass E(enum.Enum):\n    A = 1\n    B = 2\n", "import enum\nclass E(enum.Enum):\n    A = 1\n"),
    ("BC008", "class A: ...\n", "def A(): ...\n"),
    ("BC010", "def f(a, b): ...\n", "def f(a): ...\n"),
    ("BC010", "def f(a, *, key=None): ...\n", "def f(a): ...\n"),
    ("BC011", "def f(a): ...\n", "def f(a, b): ...\n"),
    ("BC011", "def f(a): ...\n", "def f(a, *, b): ...\n"),
    ("BC012", "def f(a, b): ...\n", "def f(b, a): ...\n"),
    ("BC013", "def f(a, b=1): ...\n", "def f(a, *, b=1): ...\n"),
    ("BC014", "def f(a, b=1): ...\n", "def f(a, b): ...\n"),
    ("BC015", "def f(a, b): ...\n", "def f(a, /, b): ...\n"),
    ("BC018", "def f(a, name): ...\n", "def f(a, label): ...\n"),
    ("BC019", "def f(a, b=1): ...\n", "def f(a, new=0, b=1): ...\n"),
    ("BC020", "def f(): ...\n", "async def f(): ...\n"),
    ("BC021", "async def f(): ...\n", "def f(): ...\n"),
    ("BC022", "class A:\n    @property\n    def x(self): ...\n", "class A:\n    def x(self): ...\n"),
    ("BC022", "class A:\n    def x(self): ...\n", "class A:\n    @property\n    def x(self): ...\n"),
    ("BC022", "class A:\n    x = 5\n", "class A:\n    def x(self): ...\n"),
    ("BC023", "class A:\n    @staticmethod\n    def m(a): ...\n", "class A:\n    def m(self, a): ...\n"),
    ("BC030", "class B: ...\nclass A(B): ...\n", "class B: ...\nclass A: ...\n"),
    ("BC030", "class A(dict): ...\n", "class A: ...\n"),
    ("BC031", "class E(ValueError): ...\n", "class E(Exception): ...\n"),
    ("BC031", "class Base(Exception): ...\nclass E(Base): ...\n", "class Base(Exception): ...\nclass E(Exception): ...\n"),
    ("BC011", "from dataclasses import dataclass\n@dataclass\nclass P:\n    x: int\n", "from dataclasses import dataclass\n@dataclass\nclass P:\n    x: int\n    y: int\n"),
]  # fmt: skip


@pytest.mark.parametrize(("rule", "old", "new"), BREAKING_CASES)
def test_each_breaking_rule(changes, rule, old, new):
    assert rules_of(changes(old, new), "breaking") == [rule]


WARNING_CASES = [
    ("BC101", "def f(a=1): ...\n", "def f(a=2): ...\n"),
    ("BC102", "def f() -> int: ...\n", "def f() -> int | None: ...\n"),
    ("BC103", "from typing import Optional\ndef f() -> Optional[int]: ...\n", "def f() -> int: ...\n"),
    ("BC105", "def f(a: int | str): ...\n", "def f(a: int): ...\n"),
    ("BC107", "LIMIT = 1\n", "LIMIT = 2\n"),
    ("BC108", "def f(): ...\n", "f = make()\n"),
    ("BC109", "def f(): ...\n", "def __getattr__(name): ...\n"),
    ("BC110", "def f(): ...\n", "from warnings import deprecated\n@deprecated('x')\ndef f(): ...\n"),
    ("BC111", "def f(a, old=None): ...\n", "def f(a, **kwargs): ...\n"),
    ("BC112", "def f(a, *args): ...\n", "def f(a): ...\n"),
    ("BC113", "def f(a, b): ...\n", "@wrapper\ndef f(): ...\n"),
    ("BC150", "__all__ = ['f', 'g']\ndef f(): ...\ndef g(): ...\n", "__all__ = ['f']\ndef f(): ...\ndef g(): ...\n"),
]  # fmt: skip


@pytest.mark.parametrize(("rule", "old", "new"), WARNING_CASES)
def test_each_warning_rule(changes, rule, old, new):
    found = changes(old, new)
    assert rules_of(found, "breaking") == []
    assert rule in rules_of(found, "warning")


MINOR_CASES = [
    ("BC202", "", "class A: ...\n"),
    ("BC203", "", "def f(): ...\n"),
    ("BC204", "", "X = 1\n"),
    ("BC205", "class A: ...\n", "class A:\n    def m(self): ...\n"),
    ("BC206", "def f(a): ...\n", "def f(a, b=None): ...\n"),
    ("BC206", "def f(a): ...\n", "def f(a, *, b=None): ...\n"),
    ("BC207", "import enum\nclass E(enum.Enum):\n    A = 1\n", "import enum\nclass E(enum.Enum):\n    A = 1\n    B = 2\n"),
    ("BC208", "class A: ...\n", "class A:\n    x = 1\n"),
]  # fmt: skip


@pytest.mark.parametrize(("rule", "old", "new"), MINOR_CASES)
def test_additions_are_minor_only(changes, rule, old, new):
    found = changes(old, new)
    assert rules_of(found) == [rule] and found[0].level == "minor"


COMPATIBLE_CASES = [
    ("def f(a, b): ...\n", "def f(a, b): ...\n"),
    ("def f(a, b): ...\n", "def f(a, b=1): ...\n"),  # required -> optional
    ("def f(a, *, b): ...\n", "def f(a, b): ...\n"),  # keyword-only -> either
    ("def f(a, /): ...\n", "def f(a): ...\n"),  # positional-only -> either
    ("def f(a, /): ...\n", "def f(b, /): ...\n"),  # renaming a positional-only parameter
    ("def f(a, _cache={}): ...\n", "def f(a, _memo=None): ...\n"),  # private parameters
    ("def f(a: int) -> int: ...\n", "def f(a: int | str) -> int: ...\n"),  # parameter type widened
    ("from typing import List\ndef f() -> List[int]: ...\n", "def f() -> list[int]: ...\n"),
    ("def f() -> 'int': ...\n", "def f() -> int: ...\n"),
    ("class A:\n    def __init__(self, a): ...\n", "class A:\n    def __init__(self, a, b=None): ...\n"),
    ("class A:\n    def __repr__(self): ...\n    def __del__(self): ...\n", "class A: ...\n"),
    ("class A:\n    def __getitem__(self, key, _fast=len): ...\n", "class A:\n    def __getitem__(self, key): ...\n"),
    ("class A:\n    x = 1\n", "class A:\n    @property\n    def x(self): ...\n"),  # attribute -> property
    ("class A(IOError): ...\n", "class A(OSError): ...\n"),  # the same class under two names
    ("class A(Exception): ...\n", "class A(ValueError): ...\n"),  # a more specific base keeps the old one
    ("class _B: ...\nclass A(_B): ...\n", "class A: ...\n"),  # private base class
    ("class _B:\n    def m(self): ...\nclass A(_B): ...\n", "class _B: ...\nclass A(_B):\n    def m(self): ...\n"),
    ("class A(dict):\n    def keys(self): ...\n", "class A(dict): ...\n"),  # still inherited from dict
    ("async def f():\n    yield 1\n", "from typing import AsyncIterator\ndef f() -> AsyncIterator[int]: ...\n"),
    ("from typing import Awaitable\ndef f() -> Awaitable[int]: ...\n", "async def f() -> int: ...\n"),
    ("def f(): ...\n", "class f:\n    def __init__(self): ...\n"),  # function -> class with the same call
    ("__version__ = '1.0'\nVERSION = (1, 0)\n", "__version__ = '1.1'\nVERSION = (1, 1)\n"),
    ("from typing import TypeVar\nT = TypeVar('T')\n", ""),
    ("def f(*args, **kwargs): ...\n", "def f(a, b=None, *args, **kwargs): ...\n"),
    ("class A:\n    def m(self): ...\n    old = m\n", "class A:\n    def m(self): ...\n    def old(self): ...\n"),
]  # fmt: skip


@pytest.mark.parametrize(("old", "new"), COMPATIBLE_CASES)
def test_compatible_changes_are_not_breaking(changes, old, new):
    assert rules_of(changes(old, new), "breaking") == []


def test_removed_module_is_one_finding_not_one_per_name(changes):
    old = {"__init__.py": "", "gone.py": "def a(): ...\ndef b(): ...\nclass C: ...\n"}
    found = changes(old, {"__init__.py": ""})
    assert rules_of(found) == ["BC001"] and "3 public names" in found[0].message
    assert rules_of(changes({"__init__.py": ""}, old)) == ["BC201"]


def test_module_turned_into_package_is_not_a_removal(changes):
    old = {"__init__.py": "", "mod.py": "def f(): ...\n"}
    new = {"__init__.py": "", "mod/__init__.py": "from ._impl import f\n", "mod/_impl.py": "def f(): ...\n"}
    assert rules_of(changes(old, new)) == []


def test_moving_a_definition_behind_a_reexport_is_not_a_change(changes):
    old = {"__init__.py": "class Client:\n    def get(self, url): ...\n"}
    new = {
        "__init__.py": "from ._client import Client\n",
        "_client.py": "class Client:\n    def get(self, url): ...\n",
    }
    assert rules_of(changes(old, new)) == []


def test_change_reachable_by_two_paths_is_reported_once_with_aliases(changes):
    old = {"__init__.py": "from .core import f\n", "core.py": "def f(a, b): ...\n"}
    new = {"__init__.py": "from .core import f\n", "core.py": "def f(a): ...\n"}
    found = changes(old, new)
    assert rules_of(found) == ["BC010"]
    assert found[0].symbol == "pkg.f" and found[0].aliases == ["pkg.core.f"]


def test_losing_one_of_two_paths_is_a_removal_of_that_path(changes):
    old = {"__init__.py": "from .core import f\n", "core.py": "def f(): ...\n"}
    new = {"__init__.py": "", "core.py": "def f(): ...\n"}
    found = changes(old, new)
    assert [(f.rule, f.symbol) for f in found] == [("BC003", "pkg.f")]


def test_inherited_member_change_is_reported_once_on_the_defining_class(changes):
    old = (
        "class Base:\n    def run(self, a, b): ...\nclass A(Base): ...\nclass B(Base): ...\nclass C(B): ...\n"
    )
    new = "class Base:\n    def run(self, a): ...\nclass A(Base): ...\nclass B(Base): ...\nclass C(B): ...\n"
    found = changes(old, new)
    assert [(f.rule, f.symbol) for f in found] == [("BC010", "pkg.Base.run")]


def test_subclass_does_not_repeat_the_base_class_loss_of_its_parent(changes):
    old = "class Parent(dict): ...\nclass Child(Parent): ...\n"
    new = "class Parent: ...\nclass Child(Parent): ...\n"
    found = [f for f in changes(old, new) if f.rule == "BC030"]
    assert [f.symbol for f in found] == ["pkg.Parent"]
    assert "builtins.dict" in found[0].message


def test_member_removal_is_skipped_when_a_new_unknown_base_may_provide_it(changes):
    old = "class A:\n    def m(self): ...\n"
    new = "from thirdparty import Mixin\nclass A(Mixin): ...\n"
    assert rules_of(changes(old, new), "breaking") == []


def test_class_getattr_downgrades_member_removal(changes):
    old = "class A:\n    def m(self): ...\n"
    new = "class A:\n    def __getattr__(self, name): ...\n"
    assert "BC109" in rules_of(changes(old, new), "warning")


def test_unparsed_module_is_not_reported_as_removed(changes):
    old = {"__init__.py": "", "mod.py": "def f(): ...\n"}
    new = {"__init__.py": "", "mod.py": "def f(:\n"}
    assert rules_of(changes(old, new)) == []
    assert rules_of(changes(new, old)) == []


def test_rename_with_kwargs_is_only_a_warning(changes):
    found = changes("def f(a, old=1): ...\n", "def f(a, new=1, **kwargs): ...\n")
    assert rules_of(found, "breaking") == [] and "BC111" in rules_of(found)


def test_multiple_signature_changes_at_once(changes):
    old = "def f(url, retries=3, *, stream=False): ...\n"
    new = "def f(uri, *, retries, stream=False, proxy): ...\n"
    assert rules_of(changes(old, new), "breaking") == ["BC011", "BC013", "BC014", "BC018"]


def test_finding_text_names_symbol_signatures_and_reason(changes):
    f = only(changes("def fetch(url, timeout=5): ...\n", "def fetch(url): ...\n"), "BC010")
    assert f.symbol == "pkg.fetch" and f.slug == "parameter-removed"
    assert f.old == "def fetch(url, timeout=5)" and f.new == "def fetch(url)"
    assert "`timeout`" in f.message and "TypeError" in f.message
    assert f.file.endswith("__init__.py") and f.line == 1
    assert len(f.fingerprint) == 16


def test_fingerprint_is_stable_and_distinct(changes):
    a = changes("def f(a, b, c): ...\n", "def f(a): ...\n")
    b = changes("def f(a, b, c): ...\n", "def f(a): ...\n")
    assert [x.fingerprint for x in a] == [x.fingerprint for x in b]
    assert len({x.fingerprint for x in a}) == 2


def test_unicode_symbols_survive(changes):
    found = changes("def grüße(名前, 🙂=1): ...\n".replace("🙂", "π"), "def grüße(): ...\n")
    assert rules_of(found, "breaking") == ["BC010", "BC010"] and found[0].symbol == "pkg.grüße"


def test_annotation_members_and_change():
    assert annotation_members("Optional[int]") == {"int", "None"}
    assert annotation_members("typing.Union[int, t.List[str], None]") == {"int", "list[str]", "None"}
    assert annotation_members("int | 'str'") == {"int", "str"}
    assert annotation_members("Dict[str, Union[int, str]]") == {"dict[str,Union[int,str]]"}
    assert annotation_members(None) is None and annotation_members("abc...") is None
    assert annotation_change("int", "int | None") == "widened"
    assert annotation_change("int | None", "int") == "narrowed"
    assert annotation_change("int", "str") is None
    assert annotation_change("int", None) is None
