"""Run Claude Code headless to research ideas.

Polena calls the ``claude`` command line with skills bundled in
``claude_plugin/``:

- ``polena:ideas`` reads Polena's signals and the owner's context, runs the
  ``deep-research`` skill and any skills the owner picked, and answers with
  core and tilt ideas matching ``IDEAS_SCHEMA``.
- ``polena:etfs`` takes the ideas the owner selected, with the owner's
  feedback, and proposes ETFs for each, with the reason for each one,
  matching ``ETFS_SCHEMA``.
- ``polena:review`` reads the optimized allocation with everything behind
  it (ideas, ETFs, parameters, risk figures and the backtest) and assesses
  it, matching ``REVIEW_SCHEMA``.

Claude runs in its own folder with only the tools research needs. It may
search and read the web, start research subagents and write inside that
folder; it cannot run commands or write anywhere else. Every event it
streams is kept in ``events.jsonl`` next to the report.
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
ETF_SKILL = "polena:etfs"
REVIEW_SKILL = "polena:review"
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
                "required": ["title", "kind", "thesis", "tickers", "risks", "confidence"],
                "properties": {
                    "title": {"type": "string", "maxLength": 80},
                    "kind": {"enum": list(KINDS)},
                    "thesis": {"type": "string", "maxLength": 1200},
                    "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6},
                    "max_weight": {"type": "number", "minimum": 0, "maximum": 1},
                    "risks": {"type": "string", "maxLength": 1200},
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
    },
}

ETFS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["summary", "ideas", "holdings"],
    "properties": {
        "summary": {"type": "string"},
        "holdings": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["ticker", "idea", "note"],
                "properties": {
                    "ticker": {"type": "string"},
                    "idea": {"type": "string"},
                    "note": {"type": "string", "maxLength": 400},
                },
            },
        },
        "ideas": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "etfs"],
                "properties": {
                    "id": {"type": "string"},
                    "note": {"type": "string", "maxLength": 800},
                    "etfs": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 5,
                        "items": {
                            "type": "object",
                            "required": ["ticker", "name", "asset_class", "why", "role"],
                            "properties": {
                                "ticker": {"type": "string"},
                                "name": {"type": "string", "maxLength": 120},
                                "asset_class": {"enum": list(ASSET_CLASSES)},
                                "why": {"type": "string", "maxLength": 800},
                                "role": {"enum": ["primary", "alternative"]},
                            },
                        },
                    },
                },
            },
        },
    },
}

VERDICTS = ("sound", "adjust", "rethink")
SEVERITIES = ("low", "medium", "high")
REVIEW_STEPS = ("ideas", "etfs", "parameters", "none")

REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["verdict", "summary", "strengths", "concerns"],
    "properties": {
        "verdict": {"enum": list(VERDICTS)},
        "summary": {"type": "string", "maxLength": 1500},
        "strengths": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 400}},
        "concerns": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "required": ["title", "detail", "severity", "step"],
                "properties": {
                    "title": {"type": "string", "maxLength": 120},
                    "detail": {"type": "string", "maxLength": 1000},
                    "suggestion": {"type": "string", "maxLength": 600},
                    "severity": {"enum": list(SEVERITIES)},
                    "step": {"enum": list(REVIEW_STEPS)},
                },
            },
        },
        "report": {"type": "string"},
    },
}

SCHEMAS = {SKILL: IDEAS_SCHEMA, ETF_SKILL: ETFS_SCHEMA, REVIEW_SKILL: REVIEW_SCHEMA}


def build_command(claude: list[str], budget_usd: float, model: str = "", skill: str = SKILL) -> list[str]:
    """The command line for one run of a bundled skill.

    Args:
        claude: The program to call, e.g. ``["claude"]``.
        budget_usd: Spending cap for the run, as Claude Code counts it.
        model: A model alias, or "" for Claude Code's default.
        skill: ``SKILL`` for ideas, ``ETF_SKILL`` for ETFs or
            ``REVIEW_SKILL`` for the assessment.
    """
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
        "--allowedTools", *ALLOWED,
        "--plugin-dir", str(PLUGIN_DIR),
        "--strict-mcp-config",
        "--no-session-persistence",
    ]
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
        return "Writing up the ideas", None
    return None, None


class Progress:
    """What a running research run has done so far, for the page."""

    KEEP = 40

    def __init__(self) -> None:
        self.activity: list[dict[str, Any]] = []
        self.counts = {"researchers": 0, "searches": 0, "pages": 0, "skills": 0}
        self.skills: list[str] = []
        self.model: str | None = None

    def add(self, text: str, counter: str | None, kind: str = "tool") -> None:
        if counter:
            self.counts[counter] += 1
        self.activity = (self.activity + [{"at": time.time(), "text": text, "kind": kind}])[-self.KEEP:]

    def read(self, event: dict[str, Any]) -> None:
        """Take in one streamed event."""
        if event.get("type") == "system" and event.get("subtype") == "init":
            self.skills = list(event.get("skills") or [])
            self.model = event.get("model")
            self.add("Claude Code started", None)
            return
        if event.get("type") != "assistant":
            return
        for block in (event.get("message") or {}).get("content") or []:
            if block.get("type") == "text" and not event.get("parent_tool_use_id"):
                # What Claude itself says between steps, first lines only.
                said = " ".join((block.get("text") or "").split())
                if said:
                    self.add(said if len(said) <= 300 else said[:299] + "…", None, "text")
            elif block.get("type") == "tool_use":
                text, counter = describe_tool(block.get("name", ""), block.get("input") or {})
                if text:
                    self.add(text, counter)

    def snapshot(self) -> dict[str, Any]:
        return {"activity": list(self.activity), "counts": dict(self.counts), "model": self.model}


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
            events.write(line)
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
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

ALWAYS_USED = ("deep-research", SKILL, ETF_SKILL)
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
        if name in (SKILL, ETF_SKILL, REVIEW_SKILL):  # Polena's own, never picked by the owner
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
