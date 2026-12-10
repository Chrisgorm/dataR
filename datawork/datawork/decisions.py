"""Decision points: every fork in a run is asked, answered and recorded.

A run never silently picks a branch. Each fork is a `Decision` with the
options, the suggested option, the evidence behind the suggestion and who
answered (the person, `--yes`, or the saved workflow). The log ends up in
the report and in `decisions.json`, so a result can always be traced back
to the choices that produced it.
"""
from __future__ import annotations

import datetime as _dt
import sys
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Sequence


@dataclass
class Decision:
    step: str
    key: str
    question: str
    options: list[str]
    suggested: Any
    choice: Any
    reason: str = ""
    answered_by: str = "auto"  # auto | person | workflow
    at: str = field(default_factory=lambda: _dt.datetime.now().isoformat(timespec="seconds"))

    def to_dict(self) -> dict:
        return asdict(self)


_MISSING = object()


class Asker:
    """Asks questions on a terminal, or takes the suggestion when non-interactive."""

    def __init__(self, interactive: bool = True, stream_in=None, stream_out=None,
                 answers: dict[str, Any] | None = None):
        self.interactive = interactive
        self.inp = stream_in or sys.stdin
        self.out = stream_out or sys.stdout
        # preset answers (tests, --set): "step.key" or a bare "key"
        self.answers = answers or {}
        self.log: list[Decision] = []

    def say(self, text: str = "") -> None:
        print(text, file=self.out)

    def _read(self, prompt: str) -> str:
        self.out.write(prompt)
        self.out.flush()
        line = self.inp.readline()
        if not line:
            raise EOFError("input closed")
        return line.strip()

    def choose(self, step: str, key: str, question: str, options: Sequence[str],
               suggested: str, reason: str = "",
               describe: dict[str, str] | None = None) -> str:
        """Pick one of `options`. Enter takes the suggestion."""
        options = list(options)
        preset = self._preset(step, key)
        if preset is not _MISSING:
            return self._record(step, key, question, options, suggested, preset, reason, "person")
        if not self.interactive:
            return self._record(step, key, question, options, suggested, suggested, reason, "auto")
        self.say("")
        self.say(f"? {question}")
        if reason:
            self.say(f"  suggested: {suggested}  ({reason})")
        for i, opt in enumerate(options, 1):
            mark = "*" if opt == suggested else " "
            extra = f" - {describe[opt]}" if describe and opt in describe else ""
            self.say(f"  {mark}{i}. {opt}{extra}")
        while True:
            raw = self._read("  choice [Enter = suggested]: ")
            if raw == "":
                pick = suggested
            elif raw.isdigit() and 1 <= int(raw) <= len(options):
                pick = options[int(raw) - 1]
            elif raw in options:
                pick = raw
            else:
                self.say("  not one of the options; try again")
                continue
            return self._record(step, key, question, options, suggested, pick, reason, "person")

    def confirm(self, step: str, key: str, question: str, suggested: bool,
                reason: str = "") -> bool:
        pick = self.choose(step, key, question, ["yes", "no"],
                           "yes" if suggested else "no", reason)
        return pick in (True, "yes", "y", "true", 1)

    def ask_text(self, step: str, key: str, question: str, suggested: Any,
                 reason: str = "", parse: Callable[[str], Any] | None = None) -> Any:
        """Free answer (a column list, a number). Enter takes the suggestion."""
        preset = self._preset(step, key)
        if preset is not _MISSING:
            if isinstance(preset, str) and parse:
                preset = parse(preset)
            return self._record(step, key, question, [], suggested, preset, reason, "person")
        if not self.interactive:
            return self._record(step, key, question, [], suggested, suggested, reason, "auto")
        self.say("")
        self.say(f"? {question}")
        if reason:
            self.say(f"  ({reason})")
        shown = ", ".join(map(str, suggested)) if isinstance(suggested, (list, tuple)) else suggested
        while True:
            raw = self._read(f"  [Enter = {shown}]: ")
            if raw == "":
                return self._record(step, key, question, [], suggested, suggested, reason, "person")
            try:
                val = parse(raw) if parse else raw
            except ValueError as exc:
                self.say(f"  {exc}; try again")
                continue
            return self._record(step, key, question, [], suggested, val, reason, "person")

    def _preset(self, step: str, key: str):
        for k in (f"{step}.{key}", key):
            if k in self.answers:
                return self.answers[k]
        return _MISSING

    def decide(self, step: str, key: str, question: str, options: Sequence[str], suggested: Any,
               reason: str = "") -> Any:
        """A fork settled from evidence without asking; a preset answer (--set) still wins."""
        preset = self._preset(step, key)
        if preset is not _MISSING:
            return self._record(step, key, question, list(options), suggested, preset, reason, "person")
        return self._record(step, key, question, list(options), suggested, suggested, reason, "auto")

    def record_workflow(self, step: str, key: str, question: str, choice: Any, reason: str = "") -> Any:
        """A fork already settled by the saved workflow file."""
        return self._record(step, key, question, [], choice, choice, reason, "workflow")

    def _record(self, step, key, question, options, suggested, choice, reason, by) -> Any:
        self.log.append(Decision(step, key, question, list(options), suggested, choice, reason, by))
        return choice


def csv_list(raw: str) -> list[str]:
    items = [x.strip() for x in raw.split(",") if x.strip()]
    if raw.strip() in ("-", "none"):
        return []
    return items
