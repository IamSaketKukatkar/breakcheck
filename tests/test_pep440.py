import pytest

from breakcheck.pep440 import InvalidVersion, Version, classify_bump


def V(text):
    return Version.parse(text)


def test_parses_every_part():
    v = V("1!2.3.4rc5.post6.dev7+Ubuntu-1")
    assert (v.epoch, v.release, v.pre, v.post, v.dev, v.local) == (1, (2, 3, 4), ("rc", 5), 6, 7, "ubuntu.1")
    assert str(v) == "1!2.3.4rc5.post6.dev7+ubuntu.1"


@pytest.mark.parametrize(
    ("text", "normal"),
    [
        ("v1.0", "1.0"),
        ("1.0alpha1", "1.0a1"),
        ("1.0-beta.2", "1.0b2"),
        ("1.0c1", "1.0rc1"),
        ("1.0preview3", "1.0rc3"),
        ("1.0-1", "1.0.post1"),
        ("1.0.rev2", "1.0.post2"),
        ("1.0.DEV", "1.0.dev0"),
        ("  2.0  ", "2.0"),
        ("1.0a", "1.0a0"),
    ],
)
def test_normalises_alternative_spellings(text, normal):
    assert str(V(text)) == normal


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "abc",
        "1.0.x",
        "1..0",
        "1.0+",
        "1.0 beta",
        "１.０",
        "1.0\n2.0",
        "🙂",
        "1.0+a..b",
        "latest",
        "9" * 300,
    ],
)
def test_rejects_invalid_versions(bad):
    with pytest.raises(InvalidVersion):
        V(bad)


def test_rejects_non_string():
    with pytest.raises(InvalidVersion):
        Version.parse(None)  # type: ignore[arg-type]


def test_ordering_follows_pep_440_example():
    # The total-order example from PEP 440 ("Summary of permitted suffixes and relative ordering").
    ordered = [
        "1.dev0", "1.0.dev456", "1.0a1", "1.0a2.dev456", "1.0a12.dev456", "1.0a12", "1.0b1.dev456",
        "1.0b2", "1.0b2.post345.dev456", "1.0b2.post345", "1.0rc1.dev456", "1.0rc1", "1.0",
        "1.0+abc.5", "1.0+abc.7", "1.0+5", "1.0.post456.dev34", "1.0.post456", "1.0.15", "1.1.dev1",
    ]  # fmt: skip
    versions = [V(t) for t in ordered]
    assert sorted(versions) == versions
    assert sorted(reversed(versions)) == versions


def test_trailing_zeros_do_not_matter():
    assert V("1.0") == V("1.0.0") == V("1")
    assert hash(V("1.0")) == hash(V("1.0.0"))
    assert V("1.0.0.1") > V("1.0")


def test_epoch_beats_everything():
    assert V("1!0.1") > V("2025.12")


def test_helpers():
    assert V("1.0rc1").is_prerelease and not V("1.0rc1").is_final
    assert V("1.0.post1").is_final is False
    assert V("1.2").part(2) == 0


@pytest.mark.parametrize(
    ("old", "new", "kind"),
    [
        ("1.2.3", "2.0.0", "major"),
        ("1.2.3", "1.3.0", "minor"),
        ("1.2.3", "1.2.4", "patch"),
        ("1.2", "1.2.0.1", "patch"),
        ("1.2.3rc1", "1.2.3", "same-release"),
        ("1.2.3", "1.2.3.post1", "same-release"),
        ("1.2.3", "1.2.3", "same"),
        ("1.2", "1.2.0", "same"),
        ("1.3", "1.2.9", "downgrade"),
        ("5.0", "1!1.0", "epoch"),
        ("0.9.1", "0.10.0", "minor"),
        ("1.9", "1.10", "minor"),
    ],
)
def test_classify_bump(old, new, kind):
    assert classify_bump(V(old), V(new)) == kind
