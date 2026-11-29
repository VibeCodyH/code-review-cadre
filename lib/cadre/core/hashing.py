"""Content hashing, adapter/harness identity, and input-lock verification."""

from __future__ import annotations

import hashlib
import json
import locale
import os
from pathlib import Path
from typing import Any, Iterable, Sequence

from .paths import CadreEnv, write_atomic

HARNESS_FILES: tuple[str, ...] = (
    "bin/agentcall",
    "lib/input-lock.py",
)

PI_REVIEW_FILES: tuple[str, ...] = (
    "cli.mjs",
    "review.mjs",
    "package.json",
    "package-lock.json",
)


def sha256_bytes(data: bytes) -> str:
    """Return 64-char lowercase hex SHA-256 of `data`."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str) -> str | None:
    """Return 64-char hex SHA-256 of `path`, or None if missing/unreadable/not a regular file."""
    p = Path(path)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    try:
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def content_sha(paths: Sequence[Path | str]) -> str:
    """12-char hex identity over ordered files' per-file SHA-256 digests.

    Returns empty string if `paths` is empty or any file is missing/unreadable
    (fail-closed: never hashes an empty read as a valid digest).
    Matches `content_sha()` in `lib/common.sh`.
    """
    if not paths:
        return ""
    digests: list[str] = []
    for p in paths:
        d = sha256_file(p)
        if not d:
            return ""
        digests.append(d)
    return sha256_bytes("".join(digests).encode("ascii"))[:12]


def _adapter_dir_scripts(directory: Path) -> list[Path]:
    """List non-hidden `*.sh` files in `directory` sorted in Bash glob order."""
    if not directory.is_dir():
        return []
    return sorted(
        (p for p in directory.glob("*.sh") if not p.name.startswith(".") and p.is_file()),
        key=lambda p: (locale.strxfrm(str(p)), os.fsencode(p)),
    )


def adapter_files(agent: str, env: CadreEnv) -> list[Path]:
    """Return adapter source files defining `agent` in `agentcall`'s load order."""
    out: list[Path] = []
    marker = f"_{agent}(".encode("utf-8")
    seen_dirs: set[str] = set()
    for directory in (env.root / "agents.d", env.agents_d):
        if not directory.is_dir():
            continue
        canon = os.path.realpath(os.path.abspath(directory))
        if canon in seen_dirs:
            continue
        seen_dirs.add(canon)
        for script in _adapter_dir_scripts(directory):
            if script.name == f"{agent}.sh":
                out.append(script)
                continue
            try:
                if marker in script.read_bytes():
                    out.append(script)
            except OSError:
                continue
    if agent == "pireview":
        for name in PI_REVIEW_FILES:
            out.append(env.root / "integrations" / "pi-review" / name)
    return out


def adapter_sha(agent: str, env: CadreEnv, *, files: Sequence[Path | str] | None = None) -> str:
    """Return 12-char content hash of the files backing `agent`."""
    resolved = list(files) if files is not None else adapter_files(agent, env)
    if not resolved:
        return ""
    return content_sha(resolved)


def harness_files(root: Path | str) -> list[Path]:
    """Return ordered harness files covered by `harness_sha` (excluding `bin/cadre`)."""
    root_path = Path(root)
    files: list[Path] = [root_path / rel for rel in HARNESS_FILES]
    pkg_dir = root_path / "lib" / "cadre"
    if pkg_dir.is_dir():
        py_files = sorted(
            (
                p
                for p in pkg_dir.rglob("*.py")
                if p.is_file() and "__pycache__" not in p.parts
            ),
            key=lambda p: str(p).encode("utf-8"),
        )
        files.extend(py_files)
    prompts_dir = root_path / "lib" / "prompts"
    if prompts_dir.is_dir():
        prompt_files = sorted(
            (p for p in prompts_dir.rglob("*.md") if p.is_file()),
            key=lambda p: str(p).encode("utf-8"),
        )
        files.extend(prompt_files)
    return files


def harness_sha(root: Path | str) -> str:
    """Return 12-char content hash over the core harness files and shipped prompts."""
    return content_sha(harness_files(root))


def lock_inventory(env: CadreEnv) -> dict[str, Path]:
    """Collect the exact `cadre/input-lock@1` file inventory."""
    files: dict[str, Path] = {}
    for path in _adapter_dir_scripts(env.root / "agents.d"):
        files["root:" + path.relative_to(env.root).as_posix()] = path
    prompts_dir = env.root / "lib" / "prompts"
    if prompts_dir.is_dir():
        for path in sorted(p for p in prompts_dir.rglob("*.md") if p.is_file()):
            files["root:" + path.relative_to(env.root).as_posix()] = path
    for name in PI_REVIEW_FILES:
        path = env.root / "integrations" / "pi-review" / name
        files["root:" + path.relative_to(env.root).as_posix()] = path
    for path in _adapter_dir_scripts(env.agents_d):
        files["user:" + path.name] = path
    if env.prompt_file is not None:
        files["custom:review-prompt"] = env.prompt_file
    if not any(k.startswith("root:agents.d/") for k in files):
        raise ValueError("no shipped adapters found")
    if not any(k.startswith("root:lib/prompts/") for k in files):
        raise ValueError("no shipped prompts found")
    return files


def read_lock(path: Path | str) -> dict[str, Any]:
    """Strictly parse and validate a `cadre/input-lock@1` JSON lockfile."""

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"duplicate lock key: {key}")
            obj[key] = value
        return obj

    lock = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(lock, dict) or lock.get("schema") != "cadre/input-lock@1":
        raise ValueError("unsupported input lock schema")
    entries = lock.get("files")
    if not isinstance(entries, dict) or not entries:
        raise ValueError("lock must contain a nonempty files object")
    for key, entry in entries.items():
        if not isinstance(entry, dict):
            raise ValueError(f"invalid lock entry: {key}")
        sha = entry.get("computedHash")
        if (
            not isinstance(sha, str)
            or len(sha) != 64
            or any(c not in "0123456789abcdef" for c in sha)
        ):
            raise ValueError(f"invalid computedHash: {key}")
        for field in ("source", "skillPath"):
            if field in entry and (
                not isinstance(entry[field], str) or not entry[field].strip()
            ):
                raise ValueError(f"invalid {field}: {key}")
    return lock


def build_lock_snapshot(
    files: dict[str, Path], previous: dict[str, dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Compute a fresh `cadre/input-lock@1` payload preserving optional metadata fields."""
    prev = previous or {}
    entries: dict[str, dict[str, str]] = {}
    for key, path in sorted(files.items()):
        old = prev.get(key, {})
        item = {field: old[field] for field in ("source", "skillPath") if field in old}
        item["computedHash"] = sha256_bytes(path.read_bytes())
        entries[key] = item
    return {"schema": "cadre/input-lock@1", "files": entries}


def check_lock(env: CadreEnv) -> list[str]:
    """Verify `env.lock_file` against current inputs; returns list of mismatch descriptions."""
    files = lock_inventory(env)
    expected = read_lock(env.lock_file)
    actual = build_lock_snapshot(files)
    problems: list[str] = []
    for key in sorted(expected["files"].keys() | actual["files"].keys()):
        if key not in expected["files"]:
            problems.append(f"unlocked input: {key}")
        elif key not in actual["files"]:
            problems.append(f"missing input: {key}")
        elif expected["files"][key]["computedHash"] != actual["files"][key]["computedHash"]:
            problems.append(f"modified input: {key}")
    return problems


def update_lock(env: CadreEnv) -> dict[str, Any]:
    """Atomically write an updated `cadre/input-lock@1` file."""
    files = lock_inventory(env)
    old = read_lock(env.lock_file)["files"] if env.lock_file.exists() else {}
    lock = build_lock_snapshot(files, old)
    write_atomic(env.lock_file, json.dumps(lock, indent=2, sort_keys=True) + "\n")
    return lock


def lock_receipt(env: CadreEnv, agent: str) -> dict[str, str]:
    """Compute `{lock_sha, lock_adapter_sha, lock_prompt_sha}` for a verified lockfile."""
    expected = read_lock(env.lock_file)["files"]
    keys: list[str] = []
    marker = f"_{agent}(".encode("utf-8")
    for prefix, directory in (("root:agents.d/", env.root / "agents.d"), ("user:", env.agents_d)):
        for path in _adapter_dir_scripts(directory):
            if path.name == f"{agent}.sh" or marker in path.read_bytes():
                keys.append(prefix + path.name)
    if agent == "pireview":
        keys.extend(f"root:integrations/pi-review/{name}" for name in PI_REVIEW_FILES)
    if not keys:
        raise ValueError(f"no locked adapter files for {agent}")

    def _entry_sha(selected_keys: Iterable[str]) -> str:
        return sha256_bytes(
            "".join(expected[k]["computedHash"] for k in selected_keys).encode("ascii")
        )[:12]

    prompt_key = "custom:review-prompt" if env.prompt_file is not None else "root:lib/prompts/review.md"
    return {
        "lock_sha": sha256_bytes(env.lock_file.read_bytes()),
        "lock_adapter_sha": _entry_sha(keys),
        "lock_prompt_sha": _entry_sha([prompt_key]),
    }
