import pytest

from breakcheck.semver import judge


@pytest.mark.parametrize(
    ("old", "new", "breaking", "additions", "status"),
    [
        ("1.2.3", "1.2.4", 0, 0, "ok"),
        ("1.2.3", "1.2.4", 1, 0, "violation"),
        ("1.2.3", "1.3.0", 2, 5, "violation"),
        ("1.2.3", "2.0.0", 9, 9, "ok"),
        ("1.2.3", "1.3.0", 0, 5, "ok"),
        ("1.2.3", "1.2.4", 0, 5, "ok"),  # additions in a patch: note only by default
        ("0.3.1", "0.4.0", 3, 0, "ok"),  # shift policy: 0.MINOR may break
        ("0.3.1", "0.3.2", 3, 0, "violation"),
        ("0.9.0", "1.0.0", 3, 0, "ok"),
        ("2.0.0rc1", "2.0.0", 4, 0, "ok"),  # pre-releases are unstable
        ("2.0.0", "2.0.0.post1", 1, 0, "violation"),
        ("1.0", "1!1.0", 5, 0, "ok"),
    ],
)
def test_default_policy(old, new, breaking, additions, status):
    assert judge(old, new, breaking, additions).status == status


def test_zero_policies_differ():
    assert judge("0.3.1", "0.3.2", 1, 0, zero_policy="anything").status == "ok"
    assert judge("0.3.1", "0.4.0", 1, 0, zero_policy="strict").status == "violation"
    assert judge("0.3.1", "0.4.0", 1, 0, zero_policy="shift").status == "ok"


def test_strict_additions_makes_patch_additions_a_violation():
    assert judge("1.0.0", "1.0.1", 0, 2, strict_additions=True).status == "violation"
    note = judge("1.0.0", "1.0.1", 0, 2).notes
    assert note and "minor bump" in note[0]


def test_unknown_when_a_version_is_missing_or_invalid():
    assert judge(None, "1.0", 1, 0).status == "unknown"
    assert judge("1.0", "", 1, 0).status == "unknown"
    verdict = judge("1.0", "not-a-version", 1, 0)
    assert verdict.status == "unknown" and "not a valid" in verdict.reason
    assert verdict.required == "major"


def test_same_and_downgrade_are_not_judged():
    assert judge("1.0", "1.0.0", 1, 0).bump == "same"
    assert judge("2.0", "1.0", 1, 0).status == "unknown"


def test_required_bump_and_reason_text():
    verdict = judge("1.2.3", "1.2.4", 1, 0)
    assert (
        verdict.required == "major"
        and "patch bump" in verdict.reason
        and "1 breaking change was" in verdict.reason
    )
    assert judge("1.2.3", "1.3.0", 0, 1).required == "minor"
    assert judge("1.2.3", "1.2.4", 0, 0).required == "patch"


def test_calendar_versions_get_a_note():
    verdict = judge("2024.1.0", "2024.2.0", 1, 0)
    assert any("calendar" in note for note in verdict.notes)


def test_bad_policy_is_rejected():
    with pytest.raises(ValueError):
        judge("1.0", "1.1", 0, 0, zero_policy="whatever")
