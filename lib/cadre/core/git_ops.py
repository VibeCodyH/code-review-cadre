"""Git operations, language detection, fail-closed secrets preflight, and isolated checkouts."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import fnmatch
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Sequence

from .errors import SecretsRefusalError, UsageError

_PRUNE_DIRS = frozenset({".git", "node_modules", "vendor", "target"})
_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist", ".tmpl")
_CREDENTIAL_EXACT = frozenset(
    {
        ".env",
        ".envrc",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "credentials",
        "terraform.tfstate",
    }
)
_CREDENTIAL_GLOBS = (
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*credentials*.json",
    "service-account*.json",
)
_CONFIG_FILES = frozenset({".npmrc", ".netrc", "_netrc", ".pypirc", ".dockercfg"})
_AUTH_LINE_RE = re.compile(r'_auth|_password|"auth"|password|machine[ \t]', re.IGNORECASE)
_ENV_REF_RE = re.compile(r'=[ \t]*"?\$\{?[A-Za-z_]')

_EXT_LANG: dict[str, str] = {
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".py": "python",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".swift": "swift",
    ".cs": "csharp",
    ".php": "php",
    ".scala": "scala",
    ".ex": "elixir",
    ".exs": "elixir",
    ".dart": "dart",
    ".lua": "lua",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    ".sql": "sql",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hh": "cpp",
    ".hpp": "cpp",
    ".m": "objective-c",
    ".mm": "objective-c",
}


def run_git(
    repo: Path | str,
    args: Sequence[str],
    *,
    check: bool = False,
    text: bool = True,
) -> subprocess.CompletedProcess:
    """Invoke `git -C <repo> <args...>` directly without a shell."""
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=text,
        check=check,
    )


def lang_of_path(path: str) -> str:
    """Map a file path to its Cadre language bucket, or '' for non-code/unrecognized files."""
    name = path.rsplit("/", 1)[-1]
    dot = name.rfind(".")
    if dot <= 0:
        return ""
    return _EXT_LANG.get(name[dot:], "")


def detect_language(repo: Path | str, base: str, head: str = "HEAD") -> str:
    """Return dominant changed language between `base` and `head`, or ''."""
    if not base:
        return ""
    proc = run_git(repo, ["diff", "-z", "--name-only", base, head], text=False)
    if proc.returncode != 0:
        return ""
    counts: Counter[str] = Counter()
    for raw_path in proc.stdout.split(b"\0"):
        if not raw_path:
            continue
        lang = lang_of_path(raw_path.decode("utf-8", errors="replace"))
        if lang:
            counts[lang] += 1
    if not counts:
        return ""
    # Deterministic: count desc, then language name asc.
    return min(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]


def changed_files(repo: Path | str, base: str, head: str = "HEAD") -> list[str]:
    """Return list of file paths changed between `base` and `head` (NUL-safe)."""
    proc = run_git(repo, ["diff", "-z", "--name-only", base, head], text=False)
    if proc.returncode != 0:
        return []
    return [
        raw.decode("utf-8", errors="replace")
        for raw in proc.stdout.split(b"\0")
        if raw
    ]


def _is_template_name(name: str) -> bool:
    return any(name.endswith(sfx) for sfx in _TEMPLATE_SUFFIXES)


def _is_credential_name(name: str) -> bool:
    if _is_template_name(name):
        return False
    if name in _CREDENTIAL_EXACT:
        return True
    return any(fnmatch.fnmatchcase(name, pat) for pat in _CREDENTIAL_GLOBS)


def _config_has_secret(path: Path) -> bool:
    """Return True if a config file is unreadable or holds a literal auth line."""
    try:
        if not os.access(path, os.R_OK):
            return True
        text = path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return True
    for line in text.splitlines():
        if _AUTH_LINE_RE.search(line) and not _ENV_REF_RE.search(line):
            return True
    return False


def secrets_preflight(directory: Path | str, *, allow_secrets: bool = False) -> None:
    """Fail-closed scan for credential-shaped files in `directory`.

    Raises `SecretsRefusalError` (exit 3) on unreadable directories/files or hits.
    Matches `secrets_preflight()` in `lib/common.sh`.
    """
    if allow_secrets or os.environ.get("CADRE_ALLOW_SECRETS") == "1":
        return
    root = Path(directory)
    if not root.is_dir() or not os.access(root, os.R_OK | os.X_OK):
        raise SecretsRefusalError(
            f"cannot read {directory} to run the secrets preflight, refusing"
        )

    errors: list[str] = []
    name_hits: list[str] = []
    config_hits: list[str] = []

    def _on_error(exc: OSError) -> None:
        errors.append(str(exc))

    for dirpath, dirnames, filenames in os.walk(root, topdown=True, onerror=_on_error, followlinks=False):
        # Prune ignored directories AND catch symlinks matching credential names inside dirnames.
        kept_dirs: list[str] = []
        for dname in dirnames:
            if dname in _PRUNE_DIRS:
                continue
            full = Path(dirpath) / dname
            if full.is_symlink():
                rel = "./" + full.relative_to(root).as_posix()
                if _is_credential_name(dname):
                    if len(name_hits) < 40:
                        name_hits.append(rel)
                elif dname in _CONFIG_FILES and not _is_template_name(dname):
                    if _config_has_secret(full) and len(config_hits) < 40:
                        config_hits.append(rel)
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in filenames:
            full = Path(dirpath) / fname
            try:
                st = os.lstat(full)
            except OSError as exc:
                errors.append(str(exc))
                continue
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
                continue
            rel = "./" + full.relative_to(root).as_posix()
            if _is_credential_name(fname):
                if len(name_hits) < 40:
                    name_hits.append(rel)
            elif fname in _CONFIG_FILES and not _is_template_name(fname):
                if _config_has_secret(full) and len(config_hits) < 40:
                    config_hits.append(rel)

    if errors:
        listed = "\n".join(f"  {e}" for e in errors[:10])
        raise SecretsRefusalError(
            f"refusing to run. The secrets preflight could not read all of {directory}:\n"
            f"{listed}\n"
            "A tree the preflight could not inspect is not a tree it can clear."
        )

    hits = name_hits + config_hits
    if hits:
        listed = "\n".join(f"  {h}" for h in hits)
        raise SecretsRefusalError(
            "refusing to run. Credential-shaped files in the checkout:\n"
            f"{listed}\n\n"
            "Reviewers run with tool auto-approval and several upload context to a\n"
            "third party. Remove them from the checkout, or set CADRE_ALLOW_SECRETS=1\n"
            "if you have decided these are safe to expose."
        )


def _copy_rel_file(src_root: Path, dst_root: Path, rel_bytes: bytes) -> None:
    rel_str = os.fsdecode(rel_bytes)
    src = src_root / rel_str
    dst = dst_root / rel_str
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        os.symlink(os.readlink(src), dst)
    else:
        shutil.copy2(src, dst)


def _commit_tree(tpl: Path, tree: str, message: str, parent: str | None = None) -> str:
    args = [
        "-c",
        "user.name=cadre",
        "-c",
        "user.email=cadre@localhost",
        "-c",
        "commit.gpgsign=false",
        "commit-tree",
        tree,
    ]
    if parent:
        args.extend(["-p", parent])
    args.extend(["-m", message])
    proc = run_git(tpl, args)
    if proc.returncode != 0:
        raise UsageError(f"could not build synthetic commit ({message}): {proc.stderr.strip()}")
    return proc.stdout.strip()


@dataclass
class DiffCheckout:
    """Synthetic history-stripped checkout for diff-mode reviews."""

    workdir: Path
    template: Path
    base: str
    snap: str
    real_base: str
    real_snap: str
    since: str = ""
    real_since: str = ""
    dirty: bool = False
    untracked_count: int = 0


def build_diff_checkout(
    repo: Path | str,
    base_rev: str,
    work_root: Path | str,
    *,
    since_rev: str = "",
) -> DiffCheckout:
    """Build a synthetic 2- or 3-commit checkout with zero source history or remotes."""
    repo_path = Path(repo)
    if run_git(repo_path, ["rev-parse", "--git-dir"]).returncode != 0:
        raise UsageError(f"not a git repo: {repo}")
    if run_git(repo_path, ["rev-parse", "--verify", "-q", "HEAD"]).returncode != 0:
        raise UsageError(f"{repo} has no commits yet. Nothing to review against.")

    base_proc = run_git(repo_path, ["rev-parse", "--verify", "-q", f"{base_rev}^{{commit}}"])
    if base_proc.returncode != 0:
        raise UsageError(f"base does not resolve to a commit: {base_rev}")
    real_base = base_proc.stdout.strip()

    stash_proc = run_git(repo_path, ["stash", "create", "cadre review"])
    if stash_proc.returncode != 0:
        raise UsageError(
            f"git stash create failed in {repo} (exit {stash_proc.returncode}).\n"
            "     Cadre cannot snapshot the working tree, and reviewing HEAD instead would\n"
            "     silently drop your changes. Check for an unresolved merge or a bad index."
        )
    snap = stash_proc.stdout.strip()
    dirty = bool(snap)
    if not snap:
        head_proc = run_git(repo_path, ["rev-parse", "--verify", "HEAD"])
        if head_proc.returncode != 0:
            raise UsageError("cannot resolve HEAD")
        snap = head_proc.stdout.strip()

    untracked_proc = run_git(
        repo_path, ["ls-files", "-z", "--others", "--exclude-standard"], text=False
    )
    if untracked_proc.returncode != 0:
        raise UsageError(f"could not list untracked files in {repo}")
    untracked = [p for p in untracked_proc.stdout.split(b"\0") if p]

    if real_base == snap and not untracked:
        raise UsageError(
            f"base and the reviewed state are the same commit ({real_base[:9]})\n"
            "     and there are no new files. There is nothing to review. Pass --base\n"
            "     explicitly, e.g. --base HEAD~1."
        )

    real_since = ""
    if since_rev:
        sp = run_git(repo_path, ["rev-parse", "--verify", "-q", f"{since_rev}^{{commit}}"])
        if sp.returncode != 0:
            raise UsageError(f"--since does not resolve to a commit: {since_rev}")
        real_since = sp.stdout.strip()
        since_tree = run_git(repo_path, ["rev-parse", f"{real_since}^{{tree}}"]).stdout.strip()
        snap_tree = run_git(repo_path, ["rev-parse", f"{snap}^{{tree}}"]).stdout.strip()
        if since_tree == snap_tree and not untracked:
            raise UsageError(
                f"nothing changed since --since {real_since[:9]}: the reviewed\n"
                "     state has the same tree. Drop --since to review the whole change again."
            )

    pid = os.getpid()
    sr = f"refs/cadre/snap-{pid}"
    br = f"refs/cadre/base-{pid}"
    ir = f"refs/cadre/since-{pid}" if real_since else ""
    tmp_refs: list[str] = []
    workdir: Path | None = None

    try:
        for ref_name, target_sha in ((sr, snap), (br, real_base)):
            if run_git(repo_path, ["update-ref", ref_name, target_sha]).returncode != 0:
                raise UsageError(f"could not write {ref_name} in {repo}")
            tmp_refs.append(ref_name)
        if ir:
            if run_git(repo_path, ["update-ref", ir, real_since]).returncode != 0:
                raise UsageError(f"could not write {ir} in {repo}")
            tmp_refs.append(ir)

        work_root_path = Path(work_root)
        work_root_path.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="review-", dir=work_root_path))
        os.chmod(workdir, 0o700)
        tpl = workdir / "template"

        fmt_proc = run_git(repo_path, ["rev-parse", "--show-object-format"])
        fmt = fmt_proc.stdout.strip() if fmt_proc.returncode == 0 and fmt_proc.stdout.strip() else "sha1"
        init_proc = subprocess.run(
            ["git", "init", "-q", f"--object-format={fmt}", str(tpl)],
            capture_output=True,
            check=False,
        )
        if init_proc.returncode != 0:
            if subprocess.run(["git", "init", "-q", str(tpl)], capture_output=True, check=False).returncode != 0:
                raise UsageError("could not init the review checkout")

        origin_url = f"file://{os.path.realpath(repo_path)}"
        if run_git(tpl, ["remote", "add", "origin", origin_url]).returncode != 0:
            raise UsageError("could not add the source remote")

        fetch_args = ["fetch", "-q", "--depth=1", "--no-tags", "origin", f"+{sr}:{sr}", f"+{br}:{br}"]
        if ir:
            fetch_args.append(f"+{ir}:{ir}")
        if run_git(tpl, fetch_args).returncode != 0:
            raise UsageError("could not fetch the review refs")

        btree = run_git(tpl, ["rev-parse", f"{br}^{{tree}}"]).stdout.strip()
        stree = run_git(tpl, ["rev-parse", f"{sr}^{{tree}}"]).stdout.strip()
        if not btree or not stree:
            raise UsageError("cannot resolve fetched review trees")

        c1 = _commit_tree(tpl, btree, "base")
        parent = c1
        since_commit = ""
        if ir:
            itree = run_git(tpl, ["rev-parse", f"{ir}^{{tree}}"]).stdout.strip()
            if not itree:
                raise UsageError("cannot resolve the --since tree")
            since_commit = _commit_tree(tpl, itree, "state at the last review", parent=c1)
            parent = since_commit
        c2 = _commit_tree(tpl, stree, "change under review", parent=parent)

        for ref_name in [r for r in (sr, br, ir) if r]:
            if run_git(tpl, ["update-ref", "-d", ref_name]).returncode != 0:
                raise UsageError(f"could not drop {ref_name} from the checkout")
        if run_git(tpl, ["remote", "remove", "origin"]).returncode != 0:
            raise UsageError("could not remove the origin remote from the checkout")
        if run_git(tpl, ["checkout", "-q", "--detach", c2]).returncode != 0:
            raise UsageError("could not check out the change")
        if run_git(tpl, ["reflog", "expire", "--expire=now", "--all"]).returncode != 0:
            raise UsageError("could not expire the reflog in the checkout")
        if run_git(tpl, ["gc", "--prune=now", "-q"]).returncode != 0:
            raise UsageError("could not prune the checkout; the original commits would stay recoverable")

        final_snap = snap
        if untracked:
            try:
                for rel in untracked:
                    _copy_rel_file(repo_path, tpl, rel)
            except OSError as exc:
                raise UsageError(
                    f"could not copy untracked files into the checkout ({len(untracked)} file(s)): {exc}"
                ) from exc
            if run_git(tpl, ["add", "-A"]).returncode != 0:
                raise UsageError("git add failed in the checkout; the new files would not reach the diff")
            commit_proc = run_git(
                tpl,
                [
                    "-c",
                    "user.name=cadre",
                    "-c",
                    "user.email=cadre@localhost",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-q",
                    "-m",
                    "cadre: working tree",
                ],
            )
            if commit_proc.returncode != 0:
                raise UsageError("could not commit the untracked files into the checkout")
            final_snap = run_git(tpl, ["rev-parse", "HEAD"]).stdout.strip()

        result = DiffCheckout(
            workdir=workdir,
            template=tpl,
            base=c1,
            snap=final_snap,
            real_base=real_base,
            real_snap=snap,
            since=since_commit,
            real_since=real_since,
            dirty=dirty,
            untracked_count=len(untracked),
        )
        workdir = None  # Ownership transferred to caller
        return result
    finally:
        for ref_name in tmp_refs:
            run_git(repo_path, ["update-ref", "-d", ref_name])
        if workdir is not None and workdir.exists():
            shutil.rmtree(workdir, ignore_errors=True)


@dataclass
class TargetCheckout:
    """Synthetic empty-tree-based checkout for `--full` / non-git target reviews."""

    workdir: Path
    template: Path
    base: str
    snap: str
    source_kind: str  # file | git | plain
    excluded_ignored: int = 0
    file_count: int = 0
    total_kb: int = 0


def build_target_checkout(
    target: Path | str,
    work_root: Path | str,
    *,
    max_files: int = 2000,
    max_kb: int = 20480,
) -> TargetCheckout:
    """Copy a file, git tree, or plain directory into a clean empty-base synthetic git repo."""
    target_path = Path(target)
    work_root_path = Path(work_root)
    work_root_path.mkdir(parents=True, exist_ok=True)
    workdir: Path | None = Path(tempfile.mkdtemp(prefix="review-", dir=work_root_path))
    os.chmod(workdir, 0o700)

    try:
        tpl = workdir / "template"
        if subprocess.run(["git", "init", "-q", str(tpl)], capture_output=True, check=False).returncode != 0:
            raise UsageError("could not init the review checkout")

        rel_files: list[bytes] = []
        if target_path.is_file():
            src_kind = "file"
            base_dir = target_path.parent
            rel_files = [os.fsencode(target_path.name)]
        elif target_path.is_dir() and run_git(target_path, ["rev-parse", "--show-toplevel"]).returncode == 0:
            src_kind = "git"
            base_dir = target_path
            ls = run_git(
                target_path, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], text=False
            )
            if ls.returncode != 0:
                raise UsageError(f"could not list the files under {target}")
            rel_files = [p for p in ls.stdout.split(b"\0") if p]
        elif target_path.is_dir():
            src_kind = "plain"
            base_dir = target_path
            for dirpath, dirnames, filenames in os.walk(target_path, topdown=True, followlinks=False):
                dirnames[:] = [d for d in dirnames if d != ".git"]
                for fn in filenames:
                    full = Path(dirpath) / fn
                    if full.is_file() and not full.is_symlink():
                        rel = full.relative_to(target_path)
                        rel_files.append(os.fsencode(rel))
        else:
            raise UsageError(f"target does not exist: {target}")

        if not rel_files:
            raise UsageError(
                f"nothing to review under {target}.\n"
                "     Either it is empty, or every file in it is ignored by .gitignore."
            )

        try:
            for rel in rel_files:
                _copy_rel_file(base_dir, tpl, rel)
        except OSError as exc:
            raise UsageError(f"could not copy {target} into the review checkout: {exc}") from exc

        if run_git(tpl, ["add", "-A"]).returncode != 0:
            raise UsageError("git add failed in the review checkout")

        excluded_ignored = 0
        if src_kind == "plain":
            ign = run_git(
                tpl, ["ls-files", "-z", "--others", "--ignored", "--exclude-standard"], text=False
            )
            ignored_paths = [p for p in ign.stdout.split(b"\0") if p] if ign.returncode == 0 else []
            if ignored_paths:
                excluded_ignored = len(ignored_paths)
                try:
                    for rel in ignored_paths:
                        (tpl / os.fsdecode(rel)).unlink(missing_ok=True)
                except OSError as exc:
                    raise UsageError(
                        "could not remove gitignored files from the checkout.\n"
                        f"     They would be readable by every reviewer and invisible to the preflight: {exc}"
                    ) from exc
                for dirpath, dirnames, filenames in os.walk(tpl, topdown=False):
                    if Path(dirpath) == tpl or ".git" in Path(dirpath).relative_to(tpl).parts:
                        continue
                    if not dirnames and not filenames:
                        try:
                            os.rmdir(dirpath)
                        except OSError:
                            pass
                if run_git(tpl, ["add", "-A"]).returncode != 0:
                    raise UsageError("git add failed after applying .gitignore")

        nfiles = 0
        total_bytes = 0
        for dirpath, dirnames, filenames in os.walk(tpl, topdown=True, followlinks=False):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for fn in filenames:
                p = Path(dirpath) / fn
                if p.is_file() and not p.is_symlink():
                    nfiles += 1
                    try:
                        total_bytes += p.stat().st_size
                    except OSError:
                        pass
        nkb = (total_bytes + 1023) // 1024

        if nfiles > max_files or nkb > max_kb:
            ls_tracked = run_git(tpl, ["ls-files"]).stdout.splitlines()
            top_dirs = Counter(line.split("/", 1)[0] for line in ls_tracked if "/" in line)
            big = "\n".join(f"       {d} ({c} files)" for d, c in top_dirs.most_common(3))
            raise UsageError(
                f"that target is too big to review whole: {nfiles} file(s), {nkb}KB.\n"
                f"     Biggest directories:\n{big}\n"
                "     Every reviewer on the roster reads all of it, so this is a bill as much as\n"
                "     it is a review. Point --full at a subdirectory, or raise\n"
                f"     CADRE_TARGET_MAX_FILES (now {max_files}) / CADRE_TARGET_MAX_KB (now {max_kb})."
            )

        empty_proc = run_git(tpl, ["hash-object", "-w", "-t", "tree", "/dev/null"])
        if empty_proc.returncode != 0:
            raise UsageError("could not resolve the empty tree")
        empty_tree = empty_proc.stdout.strip()
        tree_proc = run_git(tpl, ["write-tree"])
        if tree_proc.returncode != 0:
            raise UsageError("could not write the content tree")
        content_tree = tree_proc.stdout.strip()

        c1 = _commit_tree(tpl, empty_tree, "empty")
        c2 = _commit_tree(tpl, content_tree, "content under review", parent=c1)
        if run_git(tpl, ["checkout", "-q", "--detach", c2]).returncode != 0:
            raise UsageError("could not check out the content")
        run_git(tpl, ["reflog", "expire", "--expire=now", "--all"])
        run_git(tpl, ["gc", "--prune=now", "-q"])

        result = TargetCheckout(
            workdir=workdir,
            template=tpl,
            base=c1,
            snap=c2,
            source_kind=src_kind,
            excluded_ignored=excluded_ignored,
            file_count=nfiles,
            total_kb=nkb,
        )
        workdir = None
        return result
    finally:
        if workdir is not None and workdir.exists():
            shutil.rmtree(workdir, ignore_errors=True)
