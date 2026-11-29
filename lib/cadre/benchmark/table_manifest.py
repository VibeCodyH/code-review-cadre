"""Grading table manifest staging, validation, and atomic publication (port of `lib/table-manifest.sh`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any, Sequence

from ..core.errors import CadreError
from ..core.hashing import sha256_file
from ..core.paths import CadreEnv, slug

_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_ITEM_TERM_RE = re.compile(r"^(K[0-9]+)=(HIT|MISS|DEFER|UNRESOLVED)$")


class TableManifestError(CadreError):
    """Error raised when a table manifest fails validation or publication (exit 1)."""

    exit_code = 1


def _is_sha256(val: Any) -> bool:
    return isinstance(val, str) and _HASH_RE.match(val) is not None


def _is_pos_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 1


def _validate_existing_manifest(path: Path) -> str:
    """Validate an existing `manifest.json`, returning its `status` (`open` | `frozen`)."""
    try:
        raw = path.read_text(encoding="utf-8")
        obj = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise TableManifestError(f"table manifest: invalid existing manifest: {path}") from exc

    if not isinstance(obj, dict):
        raise TableManifestError(f"table manifest: invalid existing manifest: {path}")

    status = obj.get("status")
    selection = obj.get("selection")
    judges = obj.get("judges")
    passes = obj.get("passes")
    excluded = obj.get("excluded")

    ok = (
        obj.get("schema") == 1
        and status in ("open", "frozen")
        and selection in ("all-runs", "first-run")
        and isinstance(obj.get("candidate"), str)
        and _is_pos_int(obj.get("requested_runs"))
        and (obj.get("scope") is None or isinstance(obj.get("scope"), str))
        and isinstance(judges, list)
        and len(judges) > 0
        and all(isinstance(j, str) for j in judges)
        and isinstance(passes, list)
        and all(
            isinstance(p, dict)
            and isinstance(p.get("label"), str)
            and (p.get("target_sha") is None or isinstance(p.get("target_sha"), str))
            and (p.get("key_sha256") is None or _is_sha256(p.get("key_sha256")))
            for p in passes
        )
        and isinstance(excluded, list)
        and all(
            isinstance(ex, dict)
            and isinstance(ex.get("kind"), str)
            and isinstance(ex.get("label"), str)
            and isinstance(ex.get("reason"), str)
            and bool(ex.get("reason", "").strip())
            and (ex.get("run") is None or _is_pos_int(ex.get("run")))
            and (ex.get("run_id") is None or isinstance(ex.get("run_id"), str))
            for ex in excluded
        )
        and obj.get("results") == "results.json"
        and _is_sha256(obj.get("results_sha256"))
        and obj.get("report") == "report.md"
        and _is_sha256(obj.get("report_sha256"))
    )
    if not ok:
        raise TableManifestError(f"table manifest: invalid existing manifest: {path}")
    return str(status)


def _hash_or_fail(path: Path, desc: str) -> str:
    digest = sha256_file(path)
    if not digest or not _HASH_RE.match(digest):
        raise TableManifestError(f"table manifest: could not hash {desc}")
    return digest


class TableManifest:
    """Transactional staging directory for `<report>.table/` + atomic report publication."""

    def __init__(
        self,
        cadre_env: CadreEnv,
        report_path: Path,
        candidate: str,
        requested_runs: int,
        selection: str,
        freeze: bool,
        scope: str,
        judges: Sequence[str],
    ) -> None:
        if selection not in ("all-runs", "first-run"):
            raise TableManifestError(f"table manifest: unknown selection '{selection}'")
        if not _is_pos_int(requested_runs):
            raise TableManifestError("table manifest: requested runs must be a positive integer")

        self.cadre_env = cadre_env
        self.published_report = report_path
        report_str = str(report_path)
        if report_str.endswith(".md"):
            self.table_dir = Path(report_str[:-3] + ".table")
        else:
            self.table_dir = Path(report_str + ".table")

        self.candidate = candidate
        self.candidate_slug = slug(candidate)
        self.requested_runs = requested_runs
        self.selection = selection
        self.freeze = freeze
        self.scope = scope or None
        self.judges = list(judges)

        manifest_file = self.table_dir / "manifest.json"
        if manifest_file.exists():
            status = _validate_existing_manifest(manifest_file)
            if status == "frozen":
                raise TableManifestError(f"table manifest: table is frozen: {manifest_file}")
        elif self.table_dir.exists():
            raise TableManifestError(
                f"table manifest: table directory has no manifest: {self.table_dir}"
            )

        self.stage_dir: Path | None = Path(
            tempfile.mkdtemp(prefix=".table-stage.", dir=cadre_env.home)
        )
        self.working_report = self.stage_dir / "working-report.md"
        self._passes: list[dict[str, Any]] = []
        self._key_checks: list[tuple[str, Path, str]] = []
        self._excluded: list[dict[str, Any]] = []
        self._runs: list[dict[str, Any]] = []
        self._summary: dict[str, Any] | None = None

    def abort(self) -> None:
        if self.stage_dir is not None and self.stage_dir.exists():
            shutil.rmtree(self.stage_dir, ignore_errors=True)
        self.stage_dir = None

    def record_pass(self, label: str, target_sha: str, keyfile: Path) -> None:
        digest = ""
        if keyfile.is_file():
            digest = _hash_or_fail(keyfile, f"key for '{label}'")
        self._passes.append(
            {
                "label": label,
                "target_sha": target_sha or None,
                "key_sha256": digest or None,
            }
        )
        self._key_checks.append((label, keyfile, digest))

    def record_exclude(
        self, kind: str, label: str, run: int | None, reason: str
    ) -> None:
        if not reason or not reason.strip():
            raise TableManifestError(f"table manifest: exclusion needs a reason for '{label}'")
        run_id = f"{label}/{self.candidate_slug}-run{run}" if run is not None else None
        self._excluded.append(
            {
                "kind": kind,
                "label": label,
                "run": run,
                "run_id": run_id,
                "reason": reason,
            }
        )

    def record_run(
        self,
        label: str,
        run: int,
        status: str,
        item_row: str,
        grade_paths: Sequence[Path] = (),
    ) -> None:
        assert self.stage_dir is not None
        items: dict[str, str] = {}
        for term in item_row.split():
            m = _ITEM_TERM_RE.match(term)
            if m is None:
                raise TableManifestError(
                    f"table manifest: invalid item row for '{label}' run {run}"
                )
            items[m.group(1)] = m.group(2)

        refs: list[dict[str, Any]] = []
        label_slug = slug(label)
        for src in grade_paths:
            if not src.is_file():
                continue
            rel_path = f"grades/{label_slug}/{src.name}"
            dst = self.stage_dir / rel_path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            entry: dict[str, Any] = {
                "file": rel_path,
                "sha256": _hash_or_fail(dst, "saved grade"),
            }

            raw_src = Path(f"{src}.judge-raw")
            if raw_src.is_file():
                raw_rel = f"{rel_path}.judge-raw"
                raw_dst = self.stage_dir / raw_rel
                shutil.copy2(raw_src, raw_dst)
                entry["judge_raw"] = {
                    "file": raw_rel,
                    "sha256": _hash_or_fail(raw_dst, "judge failure output"),
                }

            led_src = Path(f"{src}.regraded.jsonl")
            if led_src.is_file():
                led_rel = f"{rel_path}.regraded.jsonl"
                led_dst = self.stage_dir / led_rel
                shutil.copy2(led_src, led_dst)
                entry["regrade_log"] = {
                    "file": led_rel,
                    "sha256": _hash_or_fail(led_dst, "regrade ledger"),
                }

            fail_src = Path(f"{src}.regrade-failed.judge-raw")
            if fail_src.is_file():
                fail_rel = f"{rel_path}.regrade-failed.judge-raw"
                fail_dst = self.stage_dir / fail_rel
                shutil.copy2(fail_src, fail_dst)
                entry["regrade_refused_raw"] = {
                    "file": fail_rel,
                    "sha256": _hash_or_fail(fail_dst, "refused regrade output"),
                }

            refs.append(entry)

        self._runs.append(
            {
                "label": label,
                "run": run,
                "run_id": f"{label}/{self.candidate_slug}-run{run}",
                "status": status,
                "items": items,
                "grades": refs,
            }
        )

    def record_totals(
        self,
        blocking_hit: int,
        blocking_total: int,
        blocking_unresolved: int,
        all_hit: int,
        all_total: int,
        all_unresolved: int,
        delivery_blocking_miss: int,
        delivery_all_miss: int,
        suspect: int,
    ) -> None:
        def _cell(hit: int, total: int, unres: int) -> dict[str, int] | None:
            if total == 0:
                return None
            return {
                "hit_low": hit,
                "hit_high": hit + unres,
                "total": total,
                "unresolved": unres,
            }

        def _basis(b_total: int, a_total: int) -> dict[str, Any] | None:
            if a_total == 0:
                return None
            return {
                "blocking": _cell(blocking_hit, b_total, blocking_unresolved),
                "all_items": _cell(all_hit, a_total, all_unresolved),
            }

        if suspect > 0:
            self._summary = {
                "scored": False,
                "graded_only": None,
                "delivery_inclusive": None,
            }
        else:
            self._summary = {
                "scored": (all_total + delivery_all_miss) > 0,
                "graded_only": _basis(blocking_total, all_total),
                "delivery_inclusive": _basis(
                    blocking_total + delivery_blocking_miss,
                    all_total + delivery_all_miss,
                ),
            }

    def finish(self, finished_report: Path) -> None:
        """Re-check key hashes, write results/manifest/report, and publish atomically."""
        assert self.stage_dir is not None
        try:
            for label, key_path, initial in self._key_checks:
                current = ""
                if key_path.is_file():
                    current = _hash_or_fail(key_path, "key recheck")
                if current != initial:
                    raise TableManifestError(
                        f"table manifest: key changed during grading for '{label}'; re-grade"
                    )

            state = "frozen" if self.freeze else "open"

            latest_by_id: dict[str, dict[str, Any]] = {}
            for r in self._runs:
                latest_by_id[r["run_id"]] = r

            results_obj = {
                "schema": 1,
                "candidate": self.candidate,
                "selection": self.selection,
                "run_source": "Latest retained completion for each numbered run slot; not historical dispatch attempts.",
                "runs": list(latest_by_id.values()),
                "summary": self._summary,
            }
            results_path = self.stage_dir / "results.json"
            results_path.write_text(json.dumps(results_obj, indent=2) + "\n", encoding="utf-8")
            results_hash = _hash_or_fail(results_path, "results")

            manifest_obj: dict[str, Any] = {
                "schema": 1,
                "candidate": self.candidate,
                "selection": self.selection,
                "requested_runs": self.requested_runs,
                "scope": self.scope,
                "judges": self.judges,
                "status": state,
                "passes": self._passes,
                "excluded": self._excluded,
                "results": "results.json",
                "results_sha256": results_hash,
                "report": "report.md",
            }

            metadata_line = (
                f"Selection: `{self.selection}`. Excluded: **{len(self._excluded)}** entries. "
                f"Table: `{self.table_dir.name}/manifest.json`. Status: `{state}`."
            )
            rep_lines = finished_report.read_text(encoding="utf-8", errors="replace").splitlines()
            if not rep_lines:
                raise TableManifestError("table manifest: could not read report title")
            title = rep_lines[0]
            rest = "\n".join(rep_lines[1:])
            staged_report = self.stage_dir / "report.md"
            staged_report.write_text(
                f"{title}\n\n{metadata_line}\n{rest}\n",
                encoding="utf-8",
            )
            manifest_obj["report_sha256"] = _hash_or_fail(staged_report, "report")

            manifest_path = self.stage_dir / "manifest.json"
            manifest_path.write_text(json.dumps(manifest_obj, indent=2) + "\n", encoding="utf-8")

            self.working_report.unlink(missing_ok=True)

            fd, report_tmp_str = tempfile.mkstemp(
                prefix=f"{self.published_report.name}.table.",
                dir=self.published_report.parent,
            )
            os.close(fd)
            report_tmp = Path(report_tmp_str)
            shutil.copy2(staged_report, report_tmp)

            backup: Path | None = None
            try:
                if self.table_dir.exists():
                    bdir = Path(
                        tempfile.mkdtemp(
                            prefix=f"{self.table_dir.name}.previous.",
                            dir=self.table_dir.parent,
                        )
                    )
                    bdir.rmdir()
                    backup = bdir
                    os.replace(self.table_dir, backup)

                os.replace(self.stage_dir, self.table_dir)
                self.stage_dir = None

                try:
                    os.replace(report_tmp, self.published_report)
                except OSError:
                    shutil.rmtree(self.table_dir, ignore_errors=True)
                    if backup is not None and backup.exists():
                        os.replace(backup, self.table_dir)
                    raise
            except OSError as exc:
                report_tmp.unlink(missing_ok=True)
                if backup is not None and backup.exists() and not self.table_dir.exists():
                    try:
                        os.replace(backup, self.table_dir)
                    except OSError:
                        pass
                raise TableManifestError(f"table manifest: could not publish table: {exc}") from exc

            if backup is not None and backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
        except Exception:
            self.abort()
            raise
