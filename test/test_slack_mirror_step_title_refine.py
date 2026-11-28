"""A linked Slack thread's step takes the refined title its call's update sends.

claude announces a call with a generic title (``Terminal``, ``Read File``) and
sends the real one in a later ``tool_call_update``. The dashboard row takes it;
the mirrored step in the linked thread must take it too, in place under the same
task id, as the channel's own step cards do. These drive a REAL dashboard turn
through ``turn_harness.run_turn`` with the chat linked to a Slack thread.
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from turn_harness import ScriptedProvider, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.slack.client import SlackClientOps
from kiro_crew.testing.synthetic_credentials import github_classic


class _Claude(ScriptedProvider):
    capabilities = capabilities_for(ACP_BACKEND_CLAUDE)


class _RecordingSlack:
    """Slack client that answers each port call with a ts and records it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        declared = getattr(SlackClientOps, name, None) if not name.startswith("_") else None
        if not inspect.iscoroutinefunction(declared):
            raise AttributeError(name)
        signature = inspect.signature(declared)

        async def _call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append((name, dict(signature.bind(self, *args, **kwargs).arguments)))
            return f"{name}-ts"

        return _call

    def steps(self) -> list[tuple[str, str, str]]:
        return [
            (a["task_id"], a["title"], a["status"]) for n, a in self.calls if n == "append_task"
        ]


def _call(tcid: str, title: str, **kw: Any) -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=tcid, title=title, **kw)


def _refine(tcid: str, command: str) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_TOOL_CALL_UPDATE,
        tool_call_id=tcid,
        title=command,
        tool_input=f'{{"command": "{command}"}}',
        raw_tool_params={"command": command},
        is_shell=True,
    )


_END = [
    AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
    AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
]


async def _run_linked(events: list[AcpEvent], provider: type = _Claude) -> _RecordingSlack:
    slack = _RecordingSlack()

    def _linked(ctx: Any) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    await run_turn(TurnScript(events=events + _END, setup=_linked, provider=provider))
    return slack


_TERMINAL = {"tool_kind": "execute", "is_shell": True}


class TestRefinedStepTitle:
    @pytest.mark.asyncio
    async def test_the_open_step_takes_the_refined_title_in_place(self) -> None:
        slack = await _run_linked(
            [_call("t1", "Terminal", **_TERMINAL), _refine("t1", "touch made.txt")]
        )
        assert slack.steps() == [
            ("tool_1", "Terminal", "in_progress"),
            ("tool_1", "touch made.txt", "in_progress"),
            ("tool_1", "touch made.txt", "complete"),
        ]

    @pytest.mark.asyncio
    async def test_a_step_closed_by_the_next_call_keeps_its_title(self) -> None:
        slack = await _run_linked(
            [
                _call("t1", "Terminal", **_TERMINAL),
                _call("t2", "Terminal", **_TERMINAL),
                _refine("t1", "touch made.txt"),
            ]
        )
        assert ("tool_1", "Terminal", "complete") in slack.steps()
        assert not [s for s in slack.steps() if s[1] == "touch made.txt"], slack.steps()

    @pytest.mark.asyncio
    async def test_a_step_titled_by_its_purpose_keeps_the_purpose(self) -> None:
        slack = await _run_linked(
            [
                _call("t1", "Terminal", tool_purpose="Create the marker file", **_TERMINAL),
                _refine("t1", "touch made.txt"),
            ]
        )
        assert slack.steps() == [
            ("tool_1", "Create the marker file", "in_progress"),
            ("tool_1", "Create the marker file", "complete"),
        ]

    @pytest.mark.asyncio
    async def test_an_update_repeating_the_title_sends_nothing_new(self) -> None:
        slack = await _run_linked(
            [_call("t1", "touch made.txt", **_TERMINAL), _refine("t1", "touch made.txt")]
        )
        assert slack.steps() == [
            ("tool_1", "touch made.txt", "in_progress"),
            ("tool_1", "touch made.txt", "complete"),
        ]

    @pytest.mark.asyncio
    async def test_a_backend_that_does_not_refine_titles_keeps_the_first_one(self) -> None:
        slack = await _run_linked(
            [_call("t1", "Terminal", **_TERMINAL), _refine("t1", "touch made.txt")],
            provider=ScriptedProvider,
        )
        assert slack.steps() == [
            ("tool_1", "Terminal", "in_progress"),
            ("tool_1", "Terminal", "complete"),
        ]

    @pytest.mark.asyncio
    async def test_a_refined_title_is_redacted_like_the_first(self) -> None:

        token = github_classic()
        slack = await _run_linked(
            [_call("t1", "Terminal", **_TERMINAL), _refine("t1", f"echo {token}")]
        )
        assert all(token not in title for _id, title, _status in slack.steps()), slack.steps()
        assert len(slack.steps()) == 3, slack.steps()
