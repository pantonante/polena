"""Run Claude Code headless to research ideas.

Polena calls the ``claude`` command line with skills bundled in
``claude_plugin/``:

- ``polena:ideas`` reads Polena's signals and the owner's context, runs the
  ``deep-research`` skill and any skills the owner picked, and answers with
  core and tilt ideas matching ``IDEAS_SCHEMA``.
- ``polena:build`` takes the ideas and limits the owner set and builds the
  allocation: it picks ETFs for each idea, chooses the objective, and runs
  Polena's optimizer through the tools Polena serves over MCP while the
  run lasts (see ``robo_advisor.web.build``), trial after trial. It raises
  concerns as it finds them and asks for limit changes it cannot make
  itself, then answers with its setup, matching ``BUILD_SCHEMA``.

Claude runs in its own folder with only the tools its skill needs. It may
search and read the web, start research subagents, write inside that
folder and call Polena's own tools; it cannot run commands or write
anywhere else. Every event it streams is kept in ``events.jsonl`` next to
the report.
"""

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

PLUGIN_DIR = Path(__file__).parent / "claude_plugin"
SKILL = "polena:ideas"
BUILD_SKILL = "polena:build"
MCP_SERVER = "polena"
DEFAULT_BUDGET_USD = 10.0
MAX_BUDGET_USD = 100.0
TIME_LIMIT_SECONDS = 90 * 60
MODELS = ("", "opus", "sonnet", "fable")
CONFIDENCE = ("low", "medium", "high")
KINDS = ("core", "tilt")
ASSET_CLASSES = ("equity", "bond", "commodity", "real_estate", "alternative", "cash")

# Built-in tools the run may use at all, and what it may do without asking.
# There is nobody to ask, so anything else is refused.
TOOLS = ["Task", "Agent", "Skill", "WebSearch", "WebFetch", "Read", "Write", "Edit", "Glob", "Grep", "TodoWrite"]
ALLOWED = [
    "Task",
    "Agent",
    "Skill",
    "WebSearch",
    "WebFetch",
    "TodoWrite",
    "Glob",
    "Grep",
    "Read(./**)",
    "Edit(./**)",
    "Write(./**)",
    "Read(~/.claude/skills/**)",
    "Read(~/.claude/plugins/**)",
    f"Read(/{PLUGIN_DIR}/**)",
]

IDEAS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["summary", "ideas", "report"],
    "properties": {
        "summary": {"type": "string"},
        "report": {"type": "string"},
        "ideas": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "required": ["title", "kind", "thesis", "tickers", "risks", "invalidation", "confidence"],
                "properties": {
                    "title": {"type": "string", "maxLength": 80},
                    "kind": {"enum": list(KINDS)},
                    "thesis": {"type": "string", "maxLength": 1200},
                    "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6},
                    "max_weight": {"type": "number", "minimum": 0, "maximum": 1},
                    "risks": {"type": "string", "maxLength": 1200},
                    "invalidation": {
                        "type": "string", "maxLength": 400,
                        "description": "One observable fact, with a figure and a date where possible, that would prove the idea wrong.",
                    },
                    "confidence": {"enum": list(CONFIDENCE)},
                    "sources": {
                        "type": "array",
                        "maxItems": 8,
                        "items": {
                            "type": "object",
                            "required": ["url"],
                            "properties": {"title": {"type": "string"}, "url": {"type": "string"}},
                        },
                    },
                },
            },
        },
        "checks": {
            "type": "array",
            "maxItems": 20,
            "description": "For each idea in track_record that is held: whether it still holds.",
            "items": {
                "type": "object",
                "required": ["id", "state", "evidence"],
                "properties": {
                    "id": {"type": "string"},
                    "state": {"enum": ["holding", "weakening", "broken", "unknown"]},
                    "evidence": {"type": "string", "maxLength": 600},
                    "url": {"type": "string"},
                },
            },
        },
    },
}

VERDICTS = ("sound", "adjust", "rethink")
SEVERITIES = ("low", "medium", "high")
METHODS = ("mean_variance", "risk_parity", "min_cvar")

# The setup of one optimization: Claude sends it to the optimize tool for
# each trial and returns the one it settles on. Owner's limits may only be
# tightened here; the server refuses a setup that loosens one.
SETUP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["etfs", "objective"],
    "properties": {
        "etfs": {
            "type": "array",
            "minItems": 1,
            "maxItems": 40,
            "description": "Every candidate ETF, each under the id of the selected idea it expresses. "
            "The optimizer decides how much of each to hold, including none.",
            "items": {
                "type": "object",
                "required": ["ticker", "idea", "asset_class"],
                "properties": {
                    "ticker": {"type": "string"},
                    "idea": {"type": "string", "description": "The id of a selected idea."},
                    "asset_class": {"enum": list(ASSET_CLASSES)},
                },
            },
        },
        "objective": {
            "type": "object",
            "required": ["method"],
            "properties": {
                "method": {"enum": list(METHODS)},
                "mvo_mode": {"enum": ["max_sharpe", "risk_aversion"]},
                "risk_aversion": {"type": "number", "minimum": 0.01, "maximum": 100},
                "target_volatility": {"type": ["number", "null"], "minimum": 0.001, "maximum": 1},
                "cvar_confidence": {"type": "number", "minimum": 0.5, "maximum": 0.999},
                "min_expected_return": {"type": "number", "minimum": 0, "maximum": 1},
                "cvar_min_tail_obs": {"type": "integer", "minimum": 1, "maximum": 1000},
            },
        },
        "estimates": {
            "type": "object",
            "properties": {
                "lookback_years": {"type": "integer", "minimum": 1, "maximum": 20},
                "return_estimator": {"enum": ["shrunk", "historical"]},
                "shrink_covariance": {"type": "boolean"},
                "prior_sharpe": {"type": "number", "minimum": 0, "maximum": 3},
                "prior_years": {"type": "number", "minimum": 0, "maximum": 200},
                "max_correlation": {"type": "number", "minimum": 0.1, "maximum": 1},
            },
        },
        "sell_outside_ideas": {
            "type": "boolean",
            "description": "Sell every holding that is under no idea. False (the default): such holdings may "
            "be kept or reduced, never added to, and are sold only when that pays for its cost and tax.",
        },
        "tighter": {
            "type": "object",
            "description": "Limits tighter than the owner's. Never looser.",
            "properties": {
                "max_position_weight": {"type": "number", "minimum": 0.01, "maximum": 1},
                "min_position_weight": {"type": "number", "minimum": 0, "maximum": 1},
                "min_positions": {"type": "integer", "minimum": 1, "maximum": 200},
                "max_positions": {"type": "integer", "minimum": 1, "maximum": 200},
                "ideas": {
                    "type": "object",
                    "description": "By idea id: a narrower min and max for the idea's combined weight.",
                    "additionalProperties": {
                        "type": "object",
                        "properties": {
                            "min": {"type": "number", "minimum": 0, "maximum": 1},
                            "max": {"type": "number", "minimum": 0, "maximum": 1},
                        },
                    },
                },
            },
        },
    },
}

BUILD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["setup", "summary", "objective_why", "verdict", "strengths", "etfs", "holdings"],
    "properties": {
        "setup": SETUP_SCHEMA,
        "trial": {"type": "integer", "description": "The trial this setup was tried in."},
        "summary": {"type": "string", "maxLength": 1500},
        "objective_why": {"type": "string", "maxLength": 800},
        "verdict": {"enum": list(VERDICTS)},
        "strengths": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 400}},
        "etfs": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["ticker", "why"],
                "properties": {
                    "ticker": {"type": "string"},
                    "name": {"type": "string", "maxLength": 120},
                    "why": {"type": "string", "maxLength": 800},
                },
            },
        },
        "holdings": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["ticker", "note"],
                "properties": {"ticker": {"type": "string"}, "note": {"type": "string", "maxLength": 400}},
            },
        },
        "report": {"type": "string"},
    },
}

SCHEMAS = {SKILL: IDEAS_SCHEMA, BUILD_SKILL: BUILD_SCHEMA}


def build_command(
    claude: list[str], budget_usd: float, model: str = "", skill: str = SKILL, mcp_url: str | None = None
) -> list[str]:
    """The command line for one run of a bundled skill.

    Args:
        claude: The program to call, e.g. ``["claude"]``.
        budget_usd: Spending cap for the run, as Claude Code counts it.
        model: A model alias, or "" for Claude Code's default.
        skill: ``SKILL`` for ideas or ``BUILD_SKILL`` for the allocation.
        mcp_url: Address of Polena's tools for this run, if it has any.
            They are the only MCP server the run sees.
    """
    allowed = [*ALLOWED, f"mcp__{MCP_SERVER}"] if mcp_url else ALLOWED
    command = [
        *claude,
        "-p",
        f"/{skill} The context is in context.json in the working directory.",
        "--output-format", "stream-json",
        "--verbose",
        "--json-schema", json.dumps(SCHEMAS[skill]),
        "--max-budget-usd", f"{budget_usd:.2f}",
        "--permission-mode", "dontAsk",
        "--tools", ",".join(TOOLS),
        "--allowedTools", *allowed,
        "--plugin-dir", str(PLUGIN_DIR),
        "--strict-mcp-config",
        "--no-session-persistence",
        # Readable summaries of Claude's thinking, streamed as it thinks, for the live log.
        "--settings", json.dumps({"showThinkingSummaries": True}),
        "--include-partial-messages",
    ]
    if mcp_url:
        config = {"mcpServers": {MCP_SERVER: {"type": "http", "url": mcp_url}}}
        command += ["--mcp-config", json.dumps(config)]
    if model:
        command += ["--model", model]
    return command


def _short(text: str, limit: int = 90) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_tool(name: str, payload: dict[str, Any]) -> tuple[str | None, str | None]:
    """A line for the activity list and the counter it adds to, if any."""
    if name == "Skill":
        return f"Using the {payload.get('skill', 'a')} skill", "skills"
    if name in ("Task", "Agent"):
        return f"Researcher: {_short(payload.get('description') or payload.get('prompt') or 'started')}", "researchers"
    if name == "WebSearch":
        return f"Searching: {_short(payload.get('query', ''))}", "searches"
    if name == "WebFetch":
        host = urlparse(str(payload.get("url", ""))).netloc or "a page"
        return f"Reading {host}", "pages"
    if name in ("Write", "Edit"):
        return f"Writing {Path(str(payload.get('file_path', ''))).name or 'notes'}", None
    if name == "StructuredOutput":
        return "Writing up the answer", None
    if name == "Read":
        return f"Reading {Path(str(payload.get('file_path', ''))).name or 'a file'}", None
    if name in ("Glob", "Grep"):
        return f"Looking through files for {_short(str(payload.get('pattern', '')), 60)}", None
    if name.startswith(f"mcp__{MCP_SERVER}__"):
        tool = name.removeprefix(f"mcp__{MCP_SERVER}__")
        if tool == "optimize":
            method = (payload.get("objective") or {}).get("method", "")
            what = payload.get("note") or f"{method.replace('_', ' ')} with {len(payload.get('etfs') or [])} ETFs"
            return f"Trial: {_short(what)}", "trials"
        if tool == "fund_facts":
            return f"Checking {_short(', '.join(str(t) for t in payload.get('tickers') or []), 60)}", None
        if tool == "raise_concern":
            return f"Concern: {_short(payload.get('title', ''))}", None
        if tool == "request_change":
            return f"Asks you: {_short(payload.get('reason', ''))}", None
    return None, None


def _result_text(content: Any) -> str:
    """A tool result's text, whether it came as a string or as content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return ""


def _tail(text: str, limit: int) -> str:
    """The end of text, from a word boundary: what Claude is thinking right now."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    return "…" + cut[cut.find(" ") + 1:] if " " in cut else "…" + cut


def _pct(value: Any) -> str:
    return f"{value * 100:.1f}%" if isinstance(value, (int, float)) else "n/a"


def describe_result(name: str, payload: dict[str, Any], text: str, is_error: bool) -> str | None:
    """A line for what a tool gave back, when it says something worth seeing."""
    if name == f"mcp__{MCP_SERVER}__optimize":
        if text.startswith("Refused"):
            first = next((line.lstrip("- ").strip() for line in text.splitlines()[1:] if line.strip()), text)
            return f"Polena refused the setup: {_short(first, 160)}"
        try:
            trial = json.loads(text)
        except json.JSONDecodeError:
            return _short(text, 160) if is_error else None
        if not isinstance(trial, dict):
            return None
        n = trial.get("trial", "?")
        if not trial.get("solved"):
            return f"Trial {n}: no portfolio. {_short(str(trial.get('message') or ''), 140)}"
        expected = trial.get("expected") or {}
        concentration = trial.get("concentration") or {}
        parts = [
            f"Sharpe {expected['sharpe']:.2f}" if isinstance(expected.get("sharpe"), (int, float)) else "",
            f"volatility {_pct(expected.get('volatility'))}" if expected.get("volatility") is not None else "",
            f"largest {_pct(concentration.get('largest'))}" if concentration.get("largest") is not None else "",
            f"{concentration['effective_positions']:.1f} effective positions" if isinstance(concentration.get("effective_positions"), (int, float)) else "",
        ]
        binds = [i.get("name") or i.get("title") for i in trial.get("ideas") or [] if isinstance(i, dict) and i.get("binds")]
        line = f"Trial {n}: " + ", ".join(p for p in parts if p)
        return line + (f"; at its limit: {_short(', '.join(str(b) for b in binds), 80)}" if binds else "")
    if is_error:
        return f"{name.removeprefix(f'mcp__{MCP_SERVER}__')} failed: {_short(text, 160)}"
    return None


class Progress:
    """What a running Claude run has done so far, and what it is doing now, for the page."""

    KEEP = 120

    def __init__(self) -> None:
        self.activity: list[dict[str, Any]] = []
        self.counts = {"researchers": 0, "searches": 0, "pages": 0, "skills": 0, "trials": 0}
        self.skills: list[str] = []
        self.model: str | None = None
        self.now = "Starting Claude Code"  # what Claude is doing at this moment
        self.thinking = 0  # estimated tokens of the thinking under way
        self.thought = 0  # estimated thinking tokens over the whole run
        self.todos: list[dict[str, str]] = []
        self.calls: dict[str, tuple[str, dict[str, Any], str]] = {}  # tool_use id: name, input, line
        self.live = ""  # the thinking being streamed, as far as it has come

    def add(self, text: str, counter: str | None, kind: str = "tool") -> None:
        if counter:
            self.counts[counter] += 1
        self.activity = (self.activity + [{"at": time.time(), "text": text, "kind": kind}])[-self.KEEP:]

    def _done_thinking(self, summary: str = "") -> None:
        summary = " ".join(summary.split())
        if summary:
            self.add(summary if len(summary) <= 700 else summary[:699] + "…", None, "thinking")
        elif self.thinking >= 200:  # short pauses are not worth a line
            self.add(f"Thought it over (about {self.thinking:,} tokens)", None, "thinking")
        self.thinking = 0
        self.live = ""

    def _stream(self, event: dict[str, Any]) -> None:
        """A piece of a message as it is written: only Claude's own thinking is followed."""
        if event.get("parent_tool_use_id"):
            return
        inner = event.get("event") or {}
        if inner.get("type") == "content_block_start" and (inner.get("content_block") or {}).get("type") == "thinking":
            self.live = ""
            self.now = "Thinking"
        delta = inner.get("delta") or {}
        if delta.get("type") == "thinking_delta":
            self.live = (self.live + delta.get("thinking", ""))[-4000:]
            self.now = "Thinking: " + _tail(self.live, 220)

    def read(self, event: dict[str, Any]) -> None:
        """Take in one streamed event."""
        kind = event.get("type")
        if kind == "stream_event":
            self._stream(event)
            return
        if kind == "system" and event.get("subtype") == "init":
            self.skills = list(event.get("skills") or [])
            self.model = event.get("model")
            servers = [s.get("name") for s in event.get("mcp_servers") or [] if s.get("status") != "connected"]
            self.add(f"Claude Code started{f' with {self.model}' if self.model else ''}", None)
            if servers:
                self.add(f"Could not reach {', '.join(str(s) for s in servers)}", None, "warning")
            self.now = "Reading the context"
            return
        if kind == "system" and event.get("subtype") == "thinking_tokens":
            delta = event.get("estimated_tokens_delta") or 0
            self.thinking += delta
            self.thought += delta
            if not self.live:
                self.now = f"Thinking (about {self.thinking:,} tokens so far)"
            return
        if kind == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            if info.get("status") not in (None, "allowed", "allowed_warning"):
                self.add("Waiting on a usage limit", None, "warning")
            return
        if kind == "user":
            content = (event.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                name, payload, line = self.calls.pop(block.get("tool_use_id", ""), ("", {}, ""))
                said = describe_result(name, payload, _result_text(block.get("content")), bool(block.get("is_error")))
                if said:
                    self.add(said, None, "result")
                if not event.get("parent_tool_use_id"):
                    self.now = "Reading the result" if name else self.now
            return
        if kind == "result":
            self._done_thinking()
            self.now = "Finished"
            return
        if kind != "assistant":
            return
        nested = bool(event.get("parent_tool_use_id"))
        for block in (event.get("message") or {}).get("content") or []:
            if block.get("type") == "thinking":
                if not nested:
                    self._done_thinking(block.get("thinking") or self.live)
                continue
            if not nested:
                self._done_thinking()
            if block.get("type") == "text" and not nested:
                # What Claude itself says between steps.
                said = " ".join((block.get("text") or "").split())
                if said:
                    self.add(said if len(said) <= 400 else said[:399] + "…", None, "text")
                    self.now = "Writing"
            elif block.get("type") == "tool_use":
                name, payload = block.get("name", ""), block.get("input") or {}
                if name == "TodoWrite":
                    self._read_todos(payload)
                    continue
                text, counter = describe_tool(name, payload)
                if text:
                    self.add(text, counter)
                    if not nested:
                        self.now = text
                self.calls[block.get("id", "")] = (name, payload, text or "")

    def _read_todos(self, payload: dict[str, Any]) -> None:
        todos = [t for t in payload.get("todos") or [] if isinstance(t, dict)]
        before = {t.get("content"): t.get("status") for t in self.todos}
        self.todos = [{"content": str(t.get("content", "")), "status": str(t.get("status", ""))} for t in todos]
        if not before and self.todos:
            self.add(f"{_short('; '.join(t['content'] for t in self.todos), 300)}", None, "plan")
        for t in self.todos:
            if t["status"] == "in_progress" and before.get(t["content"]) != "in_progress":
                self.add(f"Working on: {_short(t['content'], 160)}", None, "plan")
                self.now = _short(t["content"], 120)

    def snapshot(self) -> dict[str, Any]:
        return {
            "activity": list(self.activity),
            "counts": dict(self.counts),
            "model": self.model,
            "now": self.now,
            "thought_tokens": self.thought,
            "thinking": _tail(self.live, 600) if self.live else "",
            "todos": list(self.todos),
        }


class ResearchFailed(RuntimeError):
    """The run ended without ideas; ``result`` holds what came back."""

    def __init__(self, message: str, result: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.result = result or {}


def run_claude(
    command: list[str],
    folder: Path,
    progress: Progress,
    stop: threading.Event,
    on_start: Callable[[subprocess.Popen], None] | None = None,
    time_limit: float = TIME_LIMIT_SECONDS,
) -> dict[str, Any]:
    """Run one research session and return Claude Code's final result event.

    Args:
        command: From ``build_command``.
        folder: Working folder holding ``context.json``; the report, notes and
            ``events.jsonl`` are written here.
        progress: Updated as events arrive.
        stop: Set it to end the run early.
        on_start: Called with the process once it exists.
        time_limit: Seconds before the run is ended.

    Raises:
        ResearchFailed: The run was stopped, failed or returned no ideas.
    """
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
    with open(folder / "events.jsonl", "w") as events, open(folder / "stderr.txt", "w") as errors:
        try:
            process = subprocess.Popen(
                command, cwd=folder, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=errors, text=True, bufsize=1,
            )
        except FileNotFoundError as error:
            raise ResearchFailed(
                f"Could not start {command[0]}. Install Claude Code or pass --claude with its path."
            ) from error
        if on_start:
            on_start(process)
        started = time.monotonic()
        watchdog = threading.Thread(
            target=_watch, args=(process, stop, started, time_limit), daemon=True
        )
        watchdog.start()

        result: dict[str, Any] | None = None
        assert process.stdout is not None
        for line in process.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                events.write(line)
                continue
            if event.get("type") != "stream_event":  # the pieces add up to the messages written anyway
                events.write(line)
            progress.read(event)
            if event.get("type") == "result":
                result = event
        process.wait()

    if stop.is_set():
        raise ResearchFailed("Stopped.", result)
    if time.monotonic() - started >= time_limit:
        raise ResearchFailed(f"Stopped after {time_limit / 60:.0f} minutes.", result)
    if result is None:
        tail = (folder / "stderr.txt").read_text()[-400:].strip()
        raise ResearchFailed(f"Claude Code ended without a result (exit code {process.returncode}). {tail}".strip())
    if result.get("subtype") == "error_max_budget_usd":
        raise ResearchFailed("Claude stopped at the spending cap before finishing. Raise the cap and run again.", result)
    if result.get("is_error") or not isinstance(result.get("structured_output"), dict):
        message = _short(str(result.get("result") or result.get("subtype") or "no ideas came back"), 300)
        raise ResearchFailed(f"Claude did not finish: {message}", result)
    return result


def _watch(process: subprocess.Popen, stop: threading.Event, started: float, limit: float) -> None:
    while process.poll() is None:
        if stop.is_set() or time.monotonic() - started >= limit:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
            return
        time.sleep(0.5)


def find_report(folder: Path, claimed: str | None) -> Path | None:
    """The report inside ``folder``: the path Claude gave, else the newest one."""
    folder = folder.resolve()
    if claimed:
        path = Path(claimed)
        path = (path if path.is_absolute() else folder / path).resolve()
        if path.is_file() and path.is_relative_to(folder):
            return path
    for pattern in ("reports/*.md", "*.md"):
        reports = sorted(folder.glob(pattern), key=lambda p: p.stat().st_mtime)
        if reports:
            return reports[-1]
    return None


# ---------- Installed skills ----------

ALWAYS_USED = ("deep-research", SKILL, BUILD_SKILL)
# Words that mark a skill as about markets. Whole words only: "theme" or
# "financial" alone also describe styling and payment skills.
RELEVANT = re.compile(
    r"\b(markets?|trading|traders?|stocks?|equit(y|ies)|etfs?|macro\w*|econom(y|ic|ics)|"
    r"invest(ing|ment|ments|or|ors)|portfolios?|sectors?|breadth|earnings|bonds?|yields?|"
    r"regimes?|inflation|central banks?)\b",
    re.IGNORECASE,
)


def _frontmatter(path: Path) -> dict[str, str]:
    """``name`` and ``description`` from a SKILL.md header."""
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, str] = {}
    key = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line[:1].isspace() and key:
            fields[key] = f"{fields[key]} {line.strip()}".strip()
            continue
        name, sep, value = line.partition(":")
        if not sep:
            continue
        key = name.strip()
        value = value.strip()
        fields[key] = "" if value in ("|", ">", "|-", ">-") else value.strip("\"'")
    return {k: fields[k] for k in ("name", "description") if k in fields}


def skill_descriptions(plugins: list[dict[str, Any]], home: Path | None = None) -> dict[str, str]:
    """Descriptions by skill name, read from the SKILL.md files on disk.

    Plugin skills are keyed ``plugin:name``; others by their bare name.
    """
    home = home or Path.home()
    found: dict[str, str] = {}
    roots = [home / ".claude" / "skills"]
    for root in roots:
        if root.is_dir():
            for path in root.rglob("SKILL.md"):
                meta = _frontmatter(path)
                if meta.get("name") and meta.get("description"):
                    found.setdefault(meta["name"], meta["description"])
    for plugin in plugins:
        folder = Path(str(plugin.get("path", "")))
        if not folder.is_dir():
            continue
        for path in folder.glob("skills/*/SKILL.md"):
            meta = _frontmatter(path)
            name = meta.get("name") or path.parent.name
            if meta.get("description"):
                found[f"{plugin.get('name')}:{name}"] = meta["description"]
    return found


def relevance(name: str, description: str) -> int:
    """How many market and finance words a skill mentions; 0 for none."""
    return len(RELEVANT.findall(f"{name.replace('-', ' ')} {description}"))


def list_skills(claude: list[str], timeout: float = 30) -> dict[str, Any]:
    """The skills Claude Code would load for a research run.

    Starts Claude Code with the same plugins as a run, reads its first event,
    which lists the skills, and stops it before any request reaches a model,
    so it costs no usage.

    Returns:
        Dictionary with ``skills`` (name, description, suggested, always) and
        ``auth`` (how Claude Code is signed in, as it reports it).
    """
    command = [
        *claude, "-p", "ok", "--output-format", "stream-json", "--verbose",
        "--tools", "", "--strict-mcp-config", "--no-session-persistence",
        "--max-budget-usd", "0.05", "--plugin-dir", str(PLUGIN_DIR),
    ]
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
    try:
        process = subprocess.Popen(
            command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True,
        )
    except FileNotFoundError as error:
        raise ResearchFailed(f"Could not start {claude[0]}.") from error
    timer = threading.Timer(timeout, process.kill)
    timer.start()
    init: dict[str, Any] | None = None
    try:
        assert process.stdout is not None
        for line in process.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "system" and event.get("subtype") == "init":
                init = event
                break
    finally:
        timer.cancel()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
    if init is None:
        raise ResearchFailed("Claude Code did not report its skills. Check that it is installed and signed in.")

    descriptions = skill_descriptions(init.get("plugins") or [])
    skills = []
    for name in dict.fromkeys(init.get("skills") or []):
        if name in (SKILL, BUILD_SKILL):  # Polena's own, never picked by the owner
            continue
        description = descriptions.get(name) or descriptions.get(name.split(":")[-1], "")
        skills.append({
            "name": name,
            "description": _short(description, 300),
            "always": name.split(":")[-1] in ALWAYS_USED,
            "suggested": relevance(name, description) > 0 and name.split(":")[-1] not in ALWAYS_USED,
        })
    skills.sort(key=lambda s: (not s["always"], not s["suggested"], not s["description"], s["name"]))
    return {"skills": skills, "auth": init.get("apiKeySource")}
