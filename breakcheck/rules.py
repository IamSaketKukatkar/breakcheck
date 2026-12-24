"""The rule catalogue: every kind of change breakcheck reports, with a stable id.

Three levels:

* ``breaking``: a caller written against the old version can fail on the new
  one. These decide the semantic-versioning verdict.
* ``warning``: behaviour may change, or the break cannot be confirmed from
  source alone. Reported, but never counted as a violation.
* ``minor``: something was added. Fine in a minor release.
"""

from __future__ import annotations

from dataclasses import dataclass

BREAKING = "breaking"
WARNING = "warning"
MINOR = "minor"
LEVELS = (BREAKING, WARNING, MINOR)


@dataclass(frozen=True)
class Rule:
    id: str
    slug: str
    level: str
    title: str
    why: str  # one plain sentence: how a caller breaks


_RULES = [
    Rule("BC001", "module-removed", BREAKING, "Public module removed", "`import` of this module raises ModuleNotFoundError."),
    Rule("BC002", "class-removed", BREAKING, "Public class removed", "Importing or using the class raises ImportError or AttributeError."),
    Rule("BC003", "function-removed", BREAKING, "Public function removed", "Importing or calling the function raises ImportError or AttributeError."),
    Rule("BC004", "attribute-removed", BREAKING, "Public module attribute removed", "Importing or reading the name raises ImportError or AttributeError."),
    Rule("BC005", "method-removed", BREAKING, "Method or property removed from a class", "Calling it raises AttributeError."),
    Rule("BC006", "class-attribute-removed", BREAKING, "Attribute removed from a class", "Reading it raises AttributeError."),
    Rule("BC007", "enum-member-removed", BREAKING, "Enum member removed", "Code that names the member raises AttributeError."),
    Rule("BC008", "class-became-function", BREAKING, "Class replaced by something that is not a class", "isinstance checks, subclassing and class attributes stop working."),
    Rule("BC010", "parameter-removed", BREAKING, "Parameter removed", "Callers that pass this argument get TypeError."),
    Rule("BC011", "required-parameter-added", BREAKING, "New required parameter", "Existing calls do not pass it, so they raise TypeError."),
    Rule("BC012", "positional-parameters-reordered", BREAKING, "Positional parameters changed order", "Calls that pass arguments by position now bind them to different parameters."),
    Rule("BC013", "parameter-became-keyword-only", BREAKING, "Parameter became keyword-only", "Calls that pass it by position raise TypeError."),
    Rule("BC014", "parameter-default-removed", BREAKING, "Optional parameter became required", "Calls that relied on the default raise TypeError."),
    Rule("BC015", "parameter-became-positional-only", BREAKING, "Parameter became positional-only", "Calls that pass it by keyword raise TypeError."),
    Rule("BC018", "parameter-renamed", BREAKING, "Parameter renamed", "Calls that pass it by its old keyword name raise TypeError."),
    Rule("BC019", "positional-parameter-inserted", BREAKING, "New parameter inserted before existing positional parameters", "Calls that pass the later arguments by position now bind them one place off."),
    Rule("BC020", "function-became-async", BREAKING, "Function became async", "A plain call now returns a coroutine that nobody awaits."),
    Rule("BC021", "function-no-longer-async", BREAKING, "Function stopped being async", "`await` on the result raises TypeError (unless it still returns an awaitable)."),
    Rule("BC022", "method-property-swap", BREAKING, "Method and property/attribute swapped", "`obj.x()` and `obj.x` are not interchangeable; one of them now fails."),
    Rule("BC023", "static-became-instance", BREAKING, "Static or class method became an instance method", "Calling it on the class now needs an instance."),
    Rule("BC030", "base-class-removed", BREAKING, "Base class removed", "isinstance / issubclass checks against that base become False and inherited members disappear."),
    Rule("BC031", "exception-base-changed", BREAKING, "Exception no longer inherits from a base it had", "`except OldBase:` no longer catches it."),
    Rule("BC101", "default-value-changed", WARNING, "Default value changed", "Calls that rely on the default now behave differently."),
    Rule("BC102", "return-annotation-widened", WARNING, "Return annotation widened", "Callers may receive a type they do not handle (type comparison is approximate)."),
    Rule("BC103", "return-annotation-narrowed", WARNING, "Return annotation narrowed", "Subclasses that override it, and code expecting the dropped type, may be affected (approximate)."),
    Rule("BC105", "parameter-annotation-narrowed", WARNING, "Parameter annotation narrowed", "A type that was accepted is no longer declared as accepted (approximate)."),
    Rule("BC107", "constant-value-changed", WARNING, "Constant value changed", "Code that depends on the old value behaves differently."),
    Rule("BC108", "kind-changed", WARNING, "Symbol changed kind", "It may still work the same way; breakcheck cannot tell from source."),
    Rule("BC109", "removed-behind-getattr", WARNING, "Name removed, but a __getattr__ hook may still provide it", "The name is no longer defined; a dynamic __getattr__ exists, so it may still resolve (often a deprecation shim)."),
    Rule("BC110", "newly-deprecated", WARNING, "Newly marked as deprecated", "It still works but now warns."),
    Rule("BC111", "parameter-absorbed", WARNING, "Parameter removed from the signature but **kwargs still accepts it", "The call no longer fails at the signature, but the argument may be ignored or rejected inside."),
    Rule("BC112", "variadic-removed", WARNING, "*args or **kwargs removed", "Calls that passed extra arguments raise TypeError."),
    Rule("BC113", "signature-changed-under-decorator", WARNING, "Signature changed, but a new decorator may replace the function", "The written signature is incompatible, but the new decorator can wrap or replace it, so the real signature is unknown."),
    Rule("BC150", "unexported", WARNING, "Name dropped from the public list but still importable", "`from module import *` no longer provides it; a direct import still works."),
    Rule("BC201", "module-added", MINOR, "Module added", "New functionality."),
    Rule("BC202", "class-added", MINOR, "Class added", "New functionality."),
    Rule("BC203", "function-added", MINOR, "Function added", "New functionality."),
    Rule("BC204", "attribute-added", MINOR, "Module attribute added", "New functionality."),
    Rule("BC205", "method-added", MINOR, "Method or property added", "New functionality."),
    Rule("BC206", "optional-parameter-added", MINOR, "Optional parameter added", "New functionality; existing calls keep working."),
    Rule("BC207", "enum-member-added", MINOR, "Enum member added", "New functionality (code that matches every member may need a new branch)."),
    Rule("BC208", "class-attribute-added", MINOR, "Class attribute added", "New functionality."),
]  # fmt: skip

RULES: dict[str, Rule] = {rule.id: rule for rule in _RULES}
SLUGS: dict[str, Rule] = {rule.slug: rule for rule in _RULES}


def find_rule(text: str) -> Rule | None:
    """Look a rule up by id (``BC010``) or slug (``parameter-removed``)."""
    return RULES.get(text.upper()) or SLUGS.get(text.lower())
