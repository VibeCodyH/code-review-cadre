"""Seat specs, model lineage classification, quota pools, and roster parsing."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
from typing import Mapping, Sequence

from .errors import UsageError
from .paths import CadreEnv

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")
_SOL_MODEL_RE = re.compile(r"(^|[/._-])sol([0-9._-]|$)")
_POSITIVE_INT_RE = re.compile(r"^[0-9]+$")


def spec_agent(spec: str) -> str:
    """Return the adapter portion of `agent` or `agent:provider/model`."""
    return spec.split(":", 1)[0]


def spec_model(spec: str) -> str:
    """Return the model portion of `agent:provider/model`, or empty string."""
    if ":" not in spec:
        return ""
    return spec.split(":", 1)[1]


def spec_family(spec: str) -> str:
    """Classify the underlying model lineage for a seat spec.

    Classifies by model when named, otherwise by adapter. Unknown values fall
    through to a normalized copy of themselves so unrelated models never collide.
    """
    agent = spec_agent(spec)
    model = spec_model(spec)
    key = (model or agent).lower()

    if "nemotron" in key:
        return "nvidia"
    if any(tok in key for tok in ("claude", "opus", "sonnet", "haiku", "fable")):
        return "anthropic"
    if (
        any(tok in key for tok in ("codex", "gpt-", "gpt5", "o1-", "o3-", "o4-"))
        or _SOL_MODEL_RE.search(key) is not None
    ):
        return "openai"
    if "grok" in key:
        return "xai"
    if "qwen" in key:
        return "alibaba"
    if "kimi" in key or "moonshot" in key:
        return "moonshot"
    if "deepseek" in key:
        return "deepseek"
    if "composer" in key:
        return "cursor"
    if "minimax" in key:
        return "minimax"
    if "swe-1" in key or "inkling" in key:
        return "cognition"
    if "glm" in key:
        return "zhipu"
    if "hunyuan" in key or "hy3" in key:
        return "tencent"
    if "mimo" in key:
        return "xiaomi"
    if "gemini" in key or "gemma" in key:
        return "google"
    if "llama" in key or "muse-" in key:
        return "meta"
    if any(
        tok in key
        for tok in ("mistral", "magistral", "ministral", "codestral", "pixtral", "mixtral")
    ):
        return "mistral"
    if key == "vibe":
        return "mistral"
    if key == "copilot":
        return "openai"
    return _NON_ALNUM_RE.sub("-", key)


def lineage_summary(specs: Sequence[str]) -> tuple[int, int, list[tuple[str, list[str]]]]:
    """Return `(independent_lineages, seat_count, duplicate_families)`.

    `duplicate_families` preserves roster order and includes only families
    holding two or more seats.
    """
    if not specs:
        return 0, 0, []
    families = [spec_family(sp) for sp in specs]
    unique_count = len(set(families))
    dups: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for fam in families:
        if fam in seen:
            continue
        seen.add(fam)
        members = [sp for sp, f in zip(specs, families) if f == fam]
        if len(members) >= 2:
            dups.append((fam, members))
    return unique_count, len(specs), dups


def quota_pool_key(spec: str) -> str:
    """Return the shared account/quota pool key for a seat spec.

    Matches `bin/cadre`: `agent:provider` when the model contains `/`, otherwise
    just `agent` so e.g. `kiro:glm-5` and `kiro:minimax-m2.5` share `kiro`.
    """
    agent = spec_agent(spec)
    model = spec_model(spec)
    if "/" in model:
        return f"{agent}:{model.split('/', 1)[0]}"
    return agent


@dataclass(frozen=True)
class SeatEntry:
    """One validated roster entry."""

    spec: str
    gates: tuple[str, ...] = ()
    rolls: int = 1

    @property
    def agent(self) -> str:
        return spec_agent(self.spec)

    @property
    def model(self) -> str:
        return spec_model(self.spec)


@dataclass(frozen=True)
class RosterSelection:
    """Selected raw roster source before parsing."""

    raw: str
    source: str
    layer: str  # explicit | environment | project | global
    path: Path | None = None


def select_roster(
    explicit: str | None,
    target: Path | str | None,
    cadre_env: CadreEnv,
    env: Mapping[str, str] | None = None,
) -> RosterSelection | None:
    """Resolve roster text in priority order: explicit -> $CADRE_ROSTER -> .cadre/roster -> $CADRE_HOME/roster."""
    e = os.environ if env is None else env
    if explicit:
        return RosterSelection(raw=explicit, source="--roster", layer="explicit", path=None)
    env_roster = e.get("CADRE_ROSTER", "")
    if env_roster:
        return RosterSelection(
            raw=env_roster, source="$CADRE_ROSTER", layer="environment", path=None
        )

    target_dir = Path(target or ".")
    if target_dir.is_file():
        target_dir = target_dir.parent

    project_root = ""
    try:
        proc = subprocess.run(
            ["git", "-C", str(target_dir), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            project_root = proc.stdout.strip()
    except OSError:
        project_root = ""

    roster_path: Path | None = None
    layer = ""
    if project_root:
        project_file = Path(project_root) / ".cadre" / "roster"
        if project_file.exists() or project_file.is_symlink():
            layer = "project"
            roster_path = project_file

    if not layer:
        global_file = cadre_env.home / "roster"
        if global_file.is_file() and global_file.stat().st_size > 0:
            layer = "global"
            roster_path = Path(os.path.realpath(os.path.abspath(global_file)))
        else:
            return None

    assert roster_path is not None
    if not roster_path.is_file() or not os.access(roster_path, os.R_OK):
        raise UsageError(f"cannot read {layer} roster: {roster_path}")
    try:
        raw = roster_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise UsageError(f"cannot read {layer} roster: {roster_path}") from exc
    return RosterSelection(raw=raw, source=str(roster_path), layer=layer, path=roster_path)


def parse_roster(raw: str, source: str) -> list[SeatEntry]:
    """Parse roster text (commas or newlines, `#` comments, gates, `x2..x4` repeats).

    Rejects duplicate specs and malformed gates/repeats with `UsageError`.
    """
    entries: list[SeatEntry] = []
    seen: set[str] = set()

    # Match bin/cadre: tr ',' '\n' then read line by line (1-based).
    lines = raw.replace(",", "\n").splitlines()
    for line_no, raw_line in enumerate(lines, start=1):
        stripped = raw_line.split("#", 1)[0].strip()
        if not stripped:
            continue
        fields = stripped.split()
        spec = fields[0]
        gates: list[str] = []
        rolls = 1

        for token in fields[1:]:
            if token.startswith("?min-lines=") or token.startswith("?min-files="):
                val = token.split("=", 1)[1]
                if not _POSITIVE_INT_RE.match(val) or int(val) <= 0:
                    raise UsageError(f"roster line {line_no} ({source}): malformed gate '{token}'")
                gates.append(token)
            elif token == "?untested":
                gates.append(token)
            elif token.startswith("?paths="):
                if not token.split("=", 1)[1]:
                    raise UsageError(f"roster line {line_no} ({source}): malformed gate '{token}'")
                gates.append(token)
            elif len(token) >= 2 and token[0] == "x" and token[1].isdigit():
                suffix = token[1:]
                if suffix not in ("2", "3", "4"):
                    raise UsageError(
                        f"roster line {line_no} ({source}): malformed repeat '{token}' (x2, x3 or x4)"
                    )
                rolls = int(suffix)
                gates.append(token)
            else:
                raise UsageError(f"roster line {line_no} ({source}): malformed gate '{token}'")

        if spec in seen:
            raise UsageError(f"roster: '{spec}' listed twice ({source})")
        seen.add(spec)
        entries.append(SeatEntry(spec=spec, gates=tuple(gates), rolls=rolls))

    if not entries:
        raise UsageError(
            f"every line in {source} is empty or commented out. Uncomment the reviewers you want."
        )
    return entries
