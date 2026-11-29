"""Artifact classification, severity extraction, refusal detection, and reset-window parsing.

Single authoritative Python implementation matching `lib/common.sh`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Single source of truth shared between `review_findings()` and `extract_severity_lines()`.
SEVERITY_WORDS = r"blocking|should[ -]fix|must[ -]fix|nit|critical|major"
SEVERITY_WORDS_RE = re.compile(SEVERITY_WORDS, re.IGNORECASE)
# Put the full-line title-tail alternative FIRST: POSIX ERE `grep -oEi` picks
# the longest alternation match, whereas Python's NFA `re` picks the leftmost.
# Ordering the end-anchored title-tail form first gives exact POSIX ERE parity
# for headings like `### 3. Critical path skips lock (`nit`)` -> `nit`.
SEVERITY_RE = re.compile(
    r"^ *(#{1,6} +|[0-9]+[.)] +\*\*).*\(`("
    + SEVERITY_WORDS
    + r")`\)\** *$"
    r"|^ *(#{1,6} *)?[*_`]*([0-9]+[.)]|[-*+])? *"
    r"(\*\*[A-Za-z][A-Za-z ]{0,18}:?\*\*:? *)?[*_[(`]*("
    + SEVERITY_WORDS
    + r")\**",
    re.IGNORECASE,
)

ANSI_ESCAPE_RE = re.compile("\033" + r"\[[0-9;?]*[a-zA-Z]")

_VERDICT_HEAD_RE = re.compile(
    r"^[-*_#> `]*(findings *[:=] *[0-9]+|(overall +)?verdict)",
    re.IGNORECASE,
)
_VERDICT_TAIL_RE = re.compile(
    r"(ship[ -]it|lgtm|looks good|approved?"
    r"|no (defects|issues|problems|concerns|bugs|blockers)"
    r"|nothing (worth )?(to )?(flag|report|fix|filing|flagging|flagged)"
    r"|all (good|clear)|(safe|ready|ok) to merge|recommend merging"
    r"|^[-*_#> `]*((overall +)?verdict|conclusion|recommendation)"
    r"|no (blocking|defects)[a-z ]*(found|here)?)",
    re.IGNORECASE,
)
_EXPLICIT_VERDICT_RE = re.compile(
    r"(^[-*_#> `]*(overall +)?verdict[: *_]"
    r"|\b(ship[ -]it|lgtm|safe to merge|recommend merging"
    r"|no (defects|issues|problems|bugs|blockers) (found|here))\b)",
    re.IGNORECASE,
)

_RATE_LIMITED_RE = re.compile(
    r"(\b(429|529)\b|too many requests"
    r"|rate[ _-]?limit[a-z]*([ _-](exceeded|reached|hit|error))?"
    r"|quota (exceeded|exhausted)|exceeded your [a-z ]{0,20}quota"
    r"|resource[ _-]exhausted|retry[- ]after|slow down|overloaded"
    r"|capacity constraints|AI_RetryError)",
    re.IGNORECASE,
)

_ENV_BLOCKED_ERR_RE = re.compile(
    r"(bwrap:|sandbox|operation not permitted|permission denied|EPERM|EACCES"
    r"|execution environment|tool call(s)? (failed|error)|command(s)? failed)",
    re.IGNORECASE,
)
_ENV_BLOCKED_MSG_RE = re.compile(
    r"\bI (could ?n[o']t|was unable to|am unable to|cannot|can ?not) "
    r"(review|inspect|read|access|open|examine|see) "
    r"(the |this |any )?(change|changes|diff|code|files?|source|repo|repository)"
    r"|(^|\bI am |\bI was )unable to (complete|perform|do) (the |a |this )?review"
    r"|\b(my |this |the )review (was |is )?blocked|failed before execution",
    re.IGNORECASE | re.MULTILINE,
)

_QUOTA_EXHAUSTED_RE = re.compile(
    r"(spend limit|usage limit|monthly limit|plan limit"
    r"|insufficient (balance|funds|credit|quota)|recharge your account"
    r"|credit balance is too low"
    r"|(account|organization|org)[a-z0-9 _<>-]{0,40}(is )?(suspended|deactivated|disabled)"
    r"|payment required|\b402\b|billing (details|issue|problem)|purchase (more )?credits"
    r"|exceeded your (monthly|daily|weekly|annual|yearly|plan)[a-z ]{0,20}quota"
    r"|(monthly|daily|weekly|annual|yearly) (quota|allowance)"
    r"|quota (exceeded|exhausted)[^.]{0,40}(month|billing period|plan))",
    re.IGNORECASE,
)

_MODEL_TIER_LIMIT_RE = re.compile(r"reached your [a-z0-9. ]{0,20}limit", re.IGNORECASE)
_SWITCH_MODEL_RE = re.compile(
    r"(^|[.!?][ \t\r\n]+)switch to another model",
    re.IGNORECASE | re.MULTILINE,
)
_WINDOW_LABEL_RE = re.compile(
    r"(session|weekly|daily|hourly|usage|[0-9]+[ -]?hour) (limit|window)|quota (reached|exhausted)",
    re.IGNORECASE,
)
_RESET_WORD_RE = re.compile(r"reset", re.IGNORECASE)

_ISO_TS_PATTERN = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:?[0-9]{2})"
_RESET_ISO_RE = re.compile(rf"resets?(?: at| on)? ({_ISO_TS_PATTERN})", re.IGNORECASE)
_ANY_ISO_RE = re.compile(_ISO_TS_PATTERN)
_RESET_REL_RE = re.compile(
    r"resets? in((?: ?[0-9]+ ?(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)[, ]*)+)",
    re.IGNORECASE,
)
_REL_H_RE = re.compile(r"([0-9]+) ?h", re.IGNORECASE)
_REL_M_RE = re.compile(r"([0-9]+) ?m", re.IGNORECASE)
_REL_S_RE = re.compile(r"([0-9]+) ?s", re.IGNORECASE)
_RESET_CLOCK_RE = re.compile(
    r"resets? (?:at )?([0-9]{1,2})(?::([0-9]{2}))? ?([ap])\.?m\.?(?: ?\(([A-Za-z0-9_/+-]+)\))?",
    re.IGNORECASE,
)

CADRE_MISCONF_RE = re.compile(
    r"^(NOT INSTALLED: [^ ]+ is not on PATH"
    r"|agentcall: (unknown agent '|[^ ]+ takes no model, drop|no such directory: "
    r"|mode must be ro or rw|no prompt \()"
    r"|DID NOT RUN, misconfigured: )"
)
_ADAPTER_FAIL_HEAD_RE = re.compile(r"^(DID NOT RUN|DID NOT COMPLETE)")
_ADAPTER_TIMEOUT_HEAD_RE = re.compile(r"^(DID NOT RUN|DID NOT COMPLETE).*[0-9]+s timeout")
_TRUNCATED_TAIL_RE = re.compile(r"^_TRUNCATED")


def _read_text_lossy(path: Path | str) -> str:
    try:
        return Path(path).read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _file_size(path: Path | str) -> int:
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0


def strip_ansi(text: str) -> str:
    """Remove ANSI CSI colour/cursor escape sequences."""
    return ANSI_ESCAPE_RE.sub("", text)


def content_empty(path: Path | str) -> bool:
    """Return True when the artifact is missing or contains only ANSI chrome and whitespace."""
    if _file_size(path) <= 0:
        return True
    cleaned = strip_ansi(_read_text_lossy(path))
    return cleaned.strip() == ""


def extract_severity_lines(path: Path | str) -> list[tuple[int, str, str]]:
    """Return `(line_no, severity, line_text)` for every severity-tagged finding line.

    1-based line numbers; `severity` is the last `SEVERITY_WORDS` token inside the
    `SEVERITY_RE` match (matching `engine_severity_lines()` in `lib/engine/synthesize.sh`).
    """
    text = _read_text_lossy(path)
    out: list[tuple[int, str, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        match = SEVERITY_RE.search(line)
        if match is None:
            continue
        words = SEVERITY_WORDS_RE.findall(match.group(0))
        if not words:
            continue
        out.append((lineno, words[-1], line))
    return out


def review_findings(path: Path | str) -> int:
    """Count lines matching `SEVERITY_RE` in `path`."""
    return len(extract_severity_lines(path))


def has_verdict(path: Path | str) -> bool:
    """Return True if the review states a bottom line in its first 6 or last 12 lines."""
    lines = _read_text_lossy(path).splitlines()
    if not lines:
        return False
    for line in lines[:6]:
        if _VERDICT_HEAD_RE.search(strip_ansi(line)):
            return True
    for line in lines[-12:]:
        if _VERDICT_TAIL_RE.search(strip_ansi(line)):
            return True
    return False


def explicit_verdict(path: Path | str) -> bool:
    """Narrow verdict check used to exempt short zero-finding reviews from rate-limit scans."""
    lines = _read_text_lossy(path).splitlines()
    for line in lines[-12:]:
        if _EXPLICIT_VERDICT_RE.search(line.strip()):
            return True
    return False


def _short_text(path: Path | str, max_bytes: int = 2000) -> str | None:
    size = _file_size(path)
    if size <= 0 or size > max_bytes:
        return None
    return _read_text_lossy(path)


def rate_limited(path: Path | str) -> bool:
    """Return True when a <=2000-byte artifact matches provider rate-limit signatures."""
    text = _short_text(path)
    if text is None:
        return False
    return _RATE_LIMITED_RE.search(text) is not None


def env_blocked(path: Path | str) -> bool:
    """Return True when a <=2000-byte artifact shows a sandbox/tool failure stopping the review."""
    text = _short_text(path)
    if text is None:
        return False
    return _ENV_BLOCKED_ERR_RE.search(text) is not None and _ENV_BLOCKED_MSG_RE.search(text) is not None


def quota_exhausted(path: Path | str) -> bool:
    """Return True when a <=2000-byte artifact indicates an exhausted account budget."""
    text = _short_text(path)
    if text is None:
        return False
    return _QUOTA_EXHAUSTED_RE.search(text) is not None


def provider_window_closed(path: Path | str) -> bool:
    """Return True when a <=2000-byte artifact reports a closed usage or model-tier window."""
    text = _short_text(path)
    if text is None:
        return False
    if (
        _MODEL_TIER_LIMIT_RE.search(text) is not None
        and _SWITCH_MODEL_RE.search(text) is not None
        and not _RATE_LIMITED_RE.search(text)
        and not _QUOTA_EXHAUSTED_RE.search(text)
    ):
        return True
    return _WINDOW_LABEL_RE.search(text) is not None and _RESET_WORD_RE.search(text) is not None


def _parse_iso_epoch(raw: str) -> int | None:
    iso = raw
    if iso.endswith("Z"):
        iso = iso[:-1] + "+00:00"
    elif re.search(r"[+-][0-9]{4}$", iso):
        iso = iso[:-2] + ":" + iso[-2:]
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def window_reset_epoch(path: Path | str, *, now: int | None = None) -> int:
    """Parse a stated usage-window reset time as Unix epoch, defaulting to `now + 3600`."""
    now_ts = int(time.time()) if now is None else int(now)
    text = _read_text_lossy(path)

    # 1. ISO-8601 timestamp (preferring one adjacent to "reset").
    iso_match = _RESET_ISO_RE.search(text)
    iso_str = iso_match.group(1) if iso_match else None
    if not iso_str:
        any_iso = _ANY_ISO_RE.search(text)
        iso_str = any_iso.group(0) if any_iso else None
    if iso_str:
        parsed = _parse_iso_epoch(iso_str)
        if parsed is not None and parsed > now_ts:
            return parsed

    # 2. Relative duration ("Resets in 4h22m55s").
    rel_match = _RESET_REL_RE.search(text)
    if rel_match:
        chunk = rel_match.group(1)
        hm = _REL_H_RE.search(chunk)
        mm = _REL_M_RE.search(chunk)
        sm = _REL_S_RE.search(chunk)
        delta = (
            (int(hm.group(1)) if hm else 0) * 3600
            + (int(mm.group(1)) if mm else 0) * 60
            + (int(sm.group(1)) if sm else 0)
        )
        if delta > 0:
            return now_ts + delta

    # 3. Clock time ("resets 7:10pm (America/New_York)").
    clk_match = _RESET_CLOCK_RE.search(text)
    if clk_match:
        hour = int(clk_match.group(1))
        minute = int(clk_match.group(2) or "0")
        ampm = clk_match.group(3).lower()
        tz_name = clk_match.group(4) or "UTC"
        if 1 <= hour <= 12 and 0 <= minute <= 59:
            hour24 = 0 if hour == 12 else hour
            if ampm == "p":
                hour24 += 12
            try:
                tz = ZoneInfo(tz_name)
            except (ZoneInfoNotFoundError, KeyError, ValueError):
                tz = timezone.utc
            now_local = datetime.fromtimestamp(now_ts, tz=tz)
            candidate = now_local.replace(hour=hour24, minute=minute, second=0, microsecond=0)
            if int(candidate.timestamp()) <= now_ts:
                tomorrow = (now_local + timedelta(days=1)).date()
                candidate = datetime(
                    tomorrow.year, tomorrow.month, tomorrow.day, hour24, minute, 0, tzinfo=tz
                )
            return int(candidate.timestamp())

    return now_ts + 3600


def epoch_iso(epoch: int) -> str:
    """Format a Unix epoch as UTC ISO-8601 `YYYY-MM-DDTHH:MM:SSZ`."""
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def provider_refused(path: Path | str, rc: int) -> bool:
    """Synth-context refusal check: believe rate-limit keywords only on nonzero rc or <500 bytes."""
    if not rate_limited(path):
        return False
    if rc != 0:
        return True
    return _file_size(path) < 500


def misconfigured_line(path: Path | str) -> str:
    """Return the first matching harness/adapter misconfiguration marker in lines 1..3, or ''."""
    for line in _read_text_lossy(path).splitlines()[:3]:
        if CADRE_MISCONF_RE.search(line):
            return line
    return ""


def failure_kind(path: Path | str, rc: int | None = None) -> str:
    """Classify a failed artifact as `misconfigured | no-output | timed-out | failed`."""
    if misconfigured_line(path):
        return "misconfigured"
    if content_empty(path):
        return "no-output"
    for line in _read_text_lossy(path).splitlines()[:3]:
        if _ADAPTER_TIMEOUT_HEAD_RE.search(line):
            return "timed-out"
    if rc in (124, 137):
        return "timed-out"
    return "failed"


def failure_phrase(
    path: Path | str,
    rc: int | None = None,
    secs: int | None = None,
    *,
    timeout: int = 900,
) -> str:
    """Build the operator-facing failure line matching `failure_phrase()` in `lib/common.sh`."""
    after = f" after {secs}s" if secs is not None else ""
    rcp = f" (rc={rc})" if rc is not None and rc != 0 else ""
    kind = failure_kind(path, rc)
    if kind == "no-output":
        burned = f", burning the full {timeout}s CADRE_TIMEOUT" if rc in (124, 137) else ""
        return f"NO OUTPUT{after}{rcp}: the provider returned nothing{burned}"
    if kind == "timed-out":
        return (
            f"TIMED OUT{after}{rcp}: killed at the {timeout}s CADRE_TIMEOUT, "
            "so this is cadre's clock and not a verdict on the model -- raise CADRE_TIMEOUT and re-run"
        )
    if kind == "misconfigured":
        quote = misconfigured_line(path)[:160]
        return (
            f"MISCONFIGURED{after}: {quote} -- a fault on this box, "
            "not a verdict on the model; fix the roster or the install and re-run"
        )
    return f"FAILED{after}{rcp}"


def _read_declared_state(path: Path | str) -> str | None:
    meta = Path(f"{path}.meta")
    if not meta.is_file() or meta.stat().st_size == 0:
        return None
    declared: str | None = None
    for line in _read_text_lossy(meta).splitlines():
        if line.startswith("state="):
            declared = line[len("state=") :]
    if declared in ("ok", "degraded", "inconclusive", "failed"):
        return declared
    return None


def classify_run(path: Path | str, rc: int, ctx: str = "run") -> str:
    """Classify an agent artifact as `ok | degraded | inconclusive | failed`.

    Matches `classify_run()` in `lib/common.sh` in precedence and guards.
    """
    if content_empty(path):
        return "failed"

    declared = _read_declared_state(path)
    if declared is not None:
        return declared

    lines = _read_text_lossy(path).splitlines()
    for line in lines[:3]:
        if _ADAPTER_FAIL_HEAD_RE.search(line):
            return "failed"

    if ctx == "run":
        for line in lines[-3:]:
            if _TRUNCATED_TAIL_RE.search(line):
                return "degraded"

        findings_count = review_findings(path)
        if rate_limited(path) and findings_count == 0 and not explicit_verdict(path):
            return "failed"
        if env_blocked(path) and findings_count == 0:
            return "failed"
        if provider_window_closed(path) and findings_count == 0 and not has_verdict(path):
            return "failed"
    else:
        if provider_refused(path, rc) or (
            provider_window_closed(path) and review_findings(path) == 0 and not has_verdict(path)
        ):
            return "failed"

    if rc != 0:
        return "failed"

    if ctx == "run" and review_findings(path) == 0 and not has_verdict(path):
        return "inconclusive"

    return "ok"
