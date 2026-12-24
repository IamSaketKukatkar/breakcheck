## breakcheck: public API changes

**werkzeug 3.1.1** -> **werkzeug 3.1.2**

**Semver verdict: VIOLATION.** 3.1.1 -\> 3.1.2 is a patch bump, but 1 breaking change was detected. Semver asks for a major bump.

1 breaking, 0 warnings, 0 additions

### Breaking changes

| Rule | Symbol | What changed | Old | New |
| --- | --- | --- | --- | --- |
| BC030 base-class-removed | `werkzeug.datastructures.Headers` | \`werkzeug.datastructures.Headers\` no longer inherits from \`collections.abc.MutableMapping\` (and 5 more above it). isinstance / issubclass checks against that base become False and inherited members disappear. | `class Headers(collections.abc.MutableMapping)` | `class Headers` |
