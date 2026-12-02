"""The same-line variable-assignment reader of the ssh and git/tar self-target floors.

Split out of ``argv_floor_ssh`` to keep that file under the 2,000-line cap. This module
holds the one definition of a shell variable name and of the literal value the floors
read, the resolver that substitutes ``$name`` / ``${name}`` from same-line assignments
(case-exact when the caller passes the submitted-case text, lowered otherwise), and the
line check the exact-case reading uses. A change to how a variable name or its value is
read goes here.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads only the standard
library; ``argv_floor_ssh`` re-exports these names, so every caller keeps importing them
from there.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

# Same-line literal shell assignments.  bash substitutes ``$a`` /
# ``${a}`` from an assignment earlier on the SAME line before exec, so
# ``a=s; ${a}sh localhost`` runs ``ssh``. Only literal, separator-free values are
# modeled (optionally quoted); a value carrying ``$``, a backtick, spaces or a
# command separator stays unresolved -- the run-time residual. Resolution is
# position-aware: a reference takes the LATEST assignment whose text precedes it,
# like bash, so ``${a}sh; a=s`` does not resolve. The ONE definition of a shell
# variable name and of the literal value this resolver reads is shared by the
# assignment parser AND the flat-sequence grammar below, so they cannot drift: were
# the grammar to accept a value the parser cannot read, it would call a line flat
# while the parser skipped an assignment and a reference would resolve stale.
_SHELL_NAME_CLASS = "[a-z_][a-z0-9_]*"  # a shell variable name, on lowercased text
_SHELL_VALUE_CHARS = "a-z0-9._:@/-"  # a literal value; '-' stays LAST so it is literal in [...]
_SHELL_VALUE_CLASS = "[" + _SHELL_VALUE_CHARS + "]"
_LINE_ASSIGNMENT_RE = re.compile(
    r"(?:\A|[;&|`(\s])("
    + _SHELL_NAME_CLASS
    + r")=([\"']?)("
    + _SHELL_VALUE_CLASS
    + r"*)\2(?=\Z|[)\s;&|])"
)


_VAR_REFERENCE_RE = re.compile(r"\$\{(" + _SHELL_NAME_CLASS + r")\}|\$(" + _SHELL_NAME_CLASS + r")")

#: A FLAT SIMPLE SEQUENCE: plain ``name=value`` assignments and at most one
#: ordinary command, ASCII tokens split by spaces/tabs and segments by
#: ``;``/newline, ``name`` non-special, ``value`` only the assignment parser's
#: chars. Gates ONLY the exact-case reading; the lowered (main) read always runs,
#: so the exact read can only add a refusal.
_FLAT_ASSIGN_RE = re.compile(_SHELL_NAME_CLASS + "=" + _SHELL_VALUE_CLASS + "*")
_FLAT_WORD_RE = re.compile(_SHELL_VALUE_CLASS + "+")
#: A command argument: value chars plus the ``$ { } "`` a ``${name}`` or
#: ``"$name"`` reference carries, so the exact read reaches those spellings too.
_FLAT_ARG_RE = re.compile('[$"{}' + _SHELL_VALUE_CHARS + "]+")
_FLAT_SPECIAL_NAMES = frozenset(
    ("ifs", "path", "env", "cdpath", "globignore", "shellopts", "bashopts", "ps4")
)


def _flat_name_is_special(name: str) -> bool:
    return name in _FLAT_SPECIAL_NAMES or name.startswith("bash_")


def _flat_segment_is_assignments(tokens: "list[str]") -> bool:
    # Every token a plain name=value assignment to a non-special name.
    for token in tokens:
        if _FLAT_ASSIGN_RE.fullmatch(token) is None:
            return False
        if _flat_name_is_special(token[: token.index("=")]):
            return False
    return True


def _flat_segment_is_command(tokens: "list[str]") -> bool:
    # One command: a program word, then args that carry no name=value word.
    if _FLAT_WORD_RE.fullmatch(tokens[0]) is None:
        return False
    return all(_FLAT_ARG_RE.fullmatch(arg) is not None for arg in tokens[1:])


def _is_flat_simple_sequence(text: str) -> bool:
    # Split on ASCII spaces/tabs only; other whitespace stays in a token and fails.
    if any(ord(c) > 127 for c in text):
        return False
    seen_command = False
    for segment in re.split(r"[;\n]", text):
        tokens = [t for t in re.split(r"[ \t]+", segment) if t]
        if not tokens:
            continue
        if seen_command:
            return False  # nothing may follow the single final command
        if _flat_segment_is_assignments(tokens):
            continue
        if _flat_segment_is_command(tokens):
            seen_command = True
            continue
        return False
    return True


def _exact_read_may_add_refusal(text_lower: str, cased: "str | None") -> bool:
    """Whether the exact-case read can refuse where main's lowered read does not:
    only when *cased* has upper case AND *text_lower* has a ``name=value`` to resolve
    against. With no assignment, or all-lower *cased*, the two reads match."""
    return (
        cased is not None
        and cased != cased.lower()
        and _LINE_ASSIGNMENT_RE.search(text_lower) is not None
    )


def _resolved_references(
    text: str, aligned: "str | None"
) -> "Iterator[tuple[re.Match[str], re.Match[str]]]":
    """Each ``$name``/``${name}`` reference in *text* with the same-line assignment it
    resolves to, in increasing reference order; a reference with none is skipped.

    Names match in *aligned*'s case when given, lowered otherwise (as on main).
    """
    assignments = list(_LINE_ASSIGNMENT_RE.finditer(text))
    if not assignments:
        return

    def _name(m: "re.Match[str]", group: int) -> str:
        return aligned[m.start(group) : m.end(group)] if aligned is not None else m.group(group)

    # bash resolves a reference to the LAST same-line assignment of that name, so
    # one forward pointer over the assignments gives each reference its value in
    # increasing match order.
    last: "dict[str, re.Match[str]]" = {}
    swept = 0
    for match in _VAR_REFERENCE_RE.finditer(text):
        while swept < len(assignments) and assignments[swept].end() <= match.start():
            last[_name(assignments[swept], 1)] = assignments[swept]
            swept += 1
        assignment = last.get(_name(match, 1 if match.group(1) is not None else 2))
        if assignment is not None:
            yield match, assignment


def _reference_spelled_as_assigned(
    match: "re.Match[str]", assignment: "re.Match[str]", written: str
) -> bool:
    group = 1 if match.group(1) is not None else 2
    return (
        written[match.start(group) : match.end(group)]
        == written[assignment.start(1) : assignment.end(1)]
    )


def _folded_references_keep_case(text: str, written: str) -> bool:
    """Whether every reference *text*'s lowered names resolve is spelled in *written*
    exactly as the name it resolves to. A folded match pairs ``$o`` with ``O=-h``,
    whose written value bash never substitutes there, so a written reading taking
    its option case from that value would be wrong."""
    return all(
        _reference_spelled_as_assigned(match, assignment, written)
        for match, assignment in _resolved_references(text, None)
    )


def _resolve_line_assignments(
    text: str, cased: "str | None" = None, *, written: "str | None" = None
) -> str:
    """Substitute ``$var``/``${var}`` from literal same-line assignments.

    With aligned *cased* (same length, same transforms) a name is matched
    case-exactly, so ``H`` and ``h`` are two names; without it names fall back to
    the lowered match, exactly as on main. The caller judges BOTH readings and
    refuses on either, so this resolves one reading at a time: the exact-case
    reading only ever ADDS a refusal to main's.

    *written*, when it lowers to *text* at the same length, is the same line in the case it was
    written in: the names still match as above, but the result is *written* with
    each value spliced in as written, so a caller reading words in their written
    case resolves the same references the lowered reading does.
    """
    aligned = cased if cased is not None and len(cased) == len(text) else None
    shown = text
    if written is not None and len(written) == len(text) and written.lower() == text:
        shown = written
    pieces: "list[str]" = []
    copied = 0
    for match, assignment in _resolved_references(text, aligned):
        pieces += (shown[copied : match.start()], shown[assignment.start(3) : assignment.end(3)])
        copied = match.end()
    pieces.append(shown[copied:])
    return "".join(pieces)
