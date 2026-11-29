"""Which unknown the supersession gate reports, and which one PR Readiness stamps.

The gate answers ``ok=false`` for two different reasons. An UNREADABLE history is
a read failure: a recompute whose reads succeed resolves it, so it carries the
``[read-failed]`` token the readiness sweep re-fires on age. A head NO LANE has
posted on yet (``cause: no-lanes``) re-derives the same empty reading on every
recompute, so it is an ordinary lane-pending, re-fired on the evidence a lane's
completed check leaves. Stamped as a read failure, it is re-fired every sweep
interval for the life of the head, until the head's 1,000-status cap refuses
every publish.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_prepare_pr_supersession import _readiness_step, _run_gate_step, _stub, needs_posix_shell


@needs_posix_shell
@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        ("no-lanes", "no-lanes"),
        ("unreadable", "unreadable"),
        # Anything else is not a value the verdict step knows, and must not reach
        # GITHUB_OUTPUT as written.
        ("no-lanes\nok=true", ""),
        (None, ""),
    ],
)
def test_an_unknown_reading_says_which_unknown_it_is(
    tmp_path: Path, reported: "str | None", expected: str
) -> None:
    """The verdict step stamps only an UNREADABLE reading as a read failure.

    A head no lane has posted on re-derives the same empty reading on every
    recompute, so it must reach the verdict as `no-lanes` -- not as the
    `[read-failed]` the sweep re-fires every interval for the life of the head.
    """
    payload = {"ok": False, "blocking_dropped": [], "lanes_seen": 0, "error": "x"}
    if reported is not None:
        payload["cause"] = reported
    proc, out = _run_gate_step(tmp_path, _stub(payload))
    assert proc.returncode == 0, proc.stderr
    assert out["ok"] == "false"
    assert out["cause"] == expected


@needs_posix_shell
def test_a_clean_reading_carries_no_cause(tmp_path: Path) -> None:
    proc, out = _run_gate_step(
        tmp_path, _stub({"ok": True, "blocking_dropped": [], "lanes_seen": 2, "cause": ""})
    )
    assert proc.returncode == 0, proc.stderr
    assert out["ok"] == "true"
    assert out["cause"] == ""


def test_only_an_unreadable_supersession_reading_is_stamped_a_read_failure() -> None:
    """`no-lanes` is a lane-pending: the sweep re-fires it on evidence, not on age."""
    env = _readiness_step("verdict")["env"]
    assert env["SUPERSESSION_CAUSE"] == "${{ steps.supersessions.outputs.cause }}"
    script = _readiness_step("verdict")["run"]
    test = '"${SUPERSESSION_CAUSE:-}" = "no-lanes"'
    assert script.count(test) == 1, "the no-lanes arm must be one branch"
    branch = re.split(r"\n\s*fi\n", script.split(test, 1)[1], maxsplit=1)[0]
    no_lanes, unreadable = re.split(r"\n\s*else\n", branch, maxsplit=1)
    assert "pending+=(" in no_lanes
    assert "read_failure=true" not in no_lanes
    assert "read_failure=true" in unreadable
