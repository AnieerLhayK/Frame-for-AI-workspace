"""Compare, review and version Workspace harness references."""
from __future__ import annotations

import difflib
import hashlib
import argparse
import json
import re
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from pathlib import Path, PureWindowsPath
from typing import Any, Callable
from urllib.parse import urlsplit
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import yaml

from scripts.workspace.runtime import WORKSPACE_ROOT, staging_root


MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_DIFF_CHARS = 50000
SOURCE_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
OFFICIAL_HOSTS = {"developers.openai.com", "platform.openai.com", "learn.chatgpt.com", "code.claude.com", "antigravity.google"}


def _official_url(value: str) -> bool:
    parsed = urlsplit(value)
    return (parsed.scheme == "https" and parsed.hostname in OFFICIAL_HOSTS and
            parsed.username is None and parsed.password is None and parsed.port in (None, 443))


class _OfficialRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _official_url(newurl):
            raise ValueError("harness source redirected outside approved official hosts")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_official(url: str) -> str:
    request = Request(url, headers={"User-Agent": "Workspace-Harness-Source-Check/1"})
    for attempt in range(2):
        try:
            with build_opener(_OfficialRedirect()).open(request, timeout=20) as response:
                data = response.read(MAX_SOURCE_BYTES + 1)
            break
        except OSError as exc:
            if attempt or isinstance(exc, HTTPError):
                raise OSError(f"Could not fetch {url}: {exc}") from exc
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError("harness source exceeds size limit")
    return data.decode("utf-8-sig")


def _read_text(path: Path) -> str:
    with path.open("rb") as stream:
        data = stream.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError("harness source exceeds size limit")
    return data.decode("utf-8-sig")


def _source_text(entry: dict[str, Any], root: Path, source_id: str, *, online: bool,
                 fetcher: Callable[[str], str]) -> tuple[str, str | None]:
    if entry.get("kind") == "local":
        value = entry.get("path")
        if not isinstance(value, str) or not value or Path(value).is_absolute() or PureWindowsPath(value).is_absolute():
            raise ValueError(f"invalid local harness source: {source_id}")
        path = (root / value).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"harness source escapes workspace: {source_id}")
        return value, _read_text(path)
    if entry.get("kind") == "url":
        value = entry.get("url")
        if not isinstance(value, str) or not _official_url(value):
            raise ValueError(f"unapproved harness source URL: {source_id}")
        if not online:
            return value, None
        current = fetcher(value)
        if not isinstance(current, str) or len(current.encode("utf-8")) > MAX_SOURCE_BYTES:
            raise ValueError(f"invalid remote harness source: {source_id}")
        return value, current
    raise ValueError(f"unsupported harness source kind: {source_id}")


def capture_candidates(catalog: dict[str, Any], root: Path, *,
                       fetcher: Callable[[str], str] = _fetch_official) -> dict[str, Any]:
    """Capture source text for a pending-review baseline; do not write or activate it."""
    entries = catalog.get("sources")
    if not isinstance(entries, list) or not entries:
        raise ValueError("harness catalog must contain sources")
    root = root.resolve()
    sources: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid harness source")
        source_id = entry.get("id")
        if not isinstance(source_id, str) or not SOURCE_ID.fullmatch(source_id) or source_id in sources:
            raise ValueError("invalid or duplicate harness source id")
        _, current = _source_text(entry, root, source_id, online=True, fetcher=fetcher)
        assert current is not None
        sources[source_id] = current
    return {"status": "pending_review", "sources": sources, "activation_performed": False}


def check_sources(catalog: dict[str, Any], root: Path, baseline: Path, *, online: bool = False,
                  fetcher: Callable[[str], str] = _fetch_official) -> dict[str, Any]:
    """Compare named sources with reviewed snapshots without modifying either."""
    entries = catalog.get("sources")
    if not isinstance(entries, list) or not entries:
        raise ValueError("harness catalog must contain sources")
    root, baseline = root.resolve(), baseline.resolve()
    review_path = (baseline / "review.json").resolve()
    if not review_path.is_relative_to(baseline):
        raise ValueError("review marker escapes baseline")
    try:
        review = json.loads(_read_text(review_path))
    except (FileNotFoundError, json.JSONDecodeError):
        review = {}
    reviewed_sources = review.get("sources", {}) if isinstance(review, dict) and review.get("status") == "reviewed" else {}
    if not isinstance(reviewed_sources, dict):
        reviewed_sources = {}
    seen: set[str] = set()
    rows = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid harness source")
        source_id = entry.get("id")
        if not isinstance(source_id, str) or not SOURCE_ID.fullmatch(source_id) or source_id in seen:
            raise ValueError("invalid or duplicate harness source id")
        seen.add(source_id)
        snapshot = (baseline / f"{source_id}.txt").resolve()
        if not snapshot.is_relative_to(baseline):
            raise ValueError(f"reviewed snapshot escapes baseline: {source_id}")
        previous = _read_text(snapshot) if snapshot.is_file() else None
        expected_hash = reviewed_sources.get(source_id)
        reviewed = (previous is not None and isinstance(expected_hash, str) and
                    bool(re.fullmatch(r"[0-9a-f]{64}", expected_hash)) and
                    hashlib.sha256(previous.encode("utf-8")).hexdigest() == expected_hash)
        value, current = _source_text(entry, root, source_id, online=online, fetcher=fetcher)
        if current is None:
            rows.append({"id": source_id, "path": value, "status": "NOT_CHECKED" if reviewed else "UNREVIEWED", "reviewed": reviewed, "diff": ""})
            continue
        row = {"id": source_id, "path": value, "reviewed": reviewed, "current_sha256": hashlib.sha256(current.encode("utf-8")).hexdigest()}
        if reviewed and "locations" in review and (
                not isinstance(review["locations"], dict) or review["locations"].get(source_id) != value):
            reviewed = row["reviewed"] = False
        row["impact"] = _impact(previous, current, reviewed)
        if previous is None:
            row.update(status="UNREVIEWED", diff="")
        else:
            changed = previous != current
            diff = "".join(difflib.unified_diff(previous.splitlines(keepends=True), current.splitlines(keepends=True),
                                                fromfile=f"reviewed/{source_id}", tofile=f"current/{source_id}"))
            row.update(status=("CHANGED" if changed else "UNCHANGED") if reviewed else "UNREVIEWED", changed=changed, diff=diff[:MAX_DIFF_CHARS],
                       diff_truncated=len(diff) > MAX_DIFF_CHARS)
        rows.append(row)
    for key in sorted(set(reviewed_sources) - seen):
        rows.append(dict(id=key, status="UNREVIEWED", reviewed=False, diff="",
                         impact=dict(level="L2", signal="removed source", recommendation="Review coverage loss.")))
    states = {row["status"] for row in rows}
    return {"status": "UNREVIEWED" if "UNREVIEWED" in states else "CHANGED" if "CHANGED" in states else "NOT_CHECKED" if "NOT_CHECKED" in states else "UNCHANGED",
            "sources": rows, "baseline_modified": False}


def library_root(root: Path) -> Path:
    manifest = json.loads(_read_text(root / "workspace_manifest.yaml"))
    roots = manifest.get("runtime_roots") if isinstance(manifest, dict) else None
    private = roots.get("workspace_private") if isinstance(roots, dict) else None
    if not isinstance(private, str) or not Path(private).is_absolute():
        raise ValueError("Missing absolute workspace_private root")
    library = Path(private).resolve() / "harness-library"
    if library.resolve() != library:
        raise ValueError("Redirected harness library")
    return library


def active_baseline(root: Path) -> Path:
    library = library_root(root)
    version = _read_text(library / "current.txt").strip()
    target = _version_dir(library, version)
    if target.parent != library or not target.is_dir():
        raise ValueError("Invalid harness baseline directory")
    return target


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _impact(before: str | None, after: str, reviewed: bool) -> dict:
    """Classify edited lines only. Never execute or publish source text."""
    if before is None:
        level, signal = "L2", "new source"
    elif not reviewed:
        level, signal = "L3", "untrusted baseline or changed location"
    elif before == after:
        return {}
    elif " ".join(before.split()) == " ".join(after.split()):
        level, signal = "L0", "whitespace"
    else:
        changes = "\n".join(line[1:] for line in list(difflib.unified_diff(
            before.splitlines(), after.splitlines(), n=0))[2:] if line.startswith(("+", "-")))
        risk = re.search(r"permission|sandbox|approval|credential|allowlist|deny|trust|security|权限|沙箱|授权", changes, re.I)
        compat = re.search(r"breaking|deprecat|no longer|removed|requires?|renamed|default|migration|--writeback|废弃|默认|迁移", changes, re.I)
        level, signal = ("L3", "security or authority") if risk else (
            ("L2", "compatibility") if compat else ("L1", "content or capability"))
    return {"level": level, "signal": signal, "recommendation": {
        "L0": "Record formatting only.",
        "L1": "Compare the host profile and matrix against the edited feature.",
        "L2": "Check affected entry points and test compatibility before adoption.",
        "L3": "Review host restrictions and Workspace authority before any change.",
    }[level]}


def _version_dir(library: Path, version: str) -> Path:
    if not SOURCE_ID.fullmatch(version) or version in {"history", "con", "nul", "aux", "prn"}:
        raise ValueError("Invalid harness version")
    target = library / version
    if target.resolve() != target:
        raise ValueError("Redirected harness version")
    return target


def _save(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)


def _journal(library: Path, action: str, task: str, **details) -> dict:
    folder = library / "history"
    if folder.resolve() != folder:
        raise ValueError("Redirected history directory")
    folder.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc)
    entry = dict(time=now.isoformat(), action=action, task=task, **details)
    _save(folder / (now.strftime("%Y%m%dT%H%M%S%f") + "-" + uuid4().hex + ".json"), entry)
    return entry


def _bundle(version: Path, marker: str) -> dict:
    if (version / marker).resolve() != version / marker:
        raise ValueError("Redirected review marker")
    meta = json.loads(_read_text(version / marker))
    if not isinstance(meta, dict) or not isinstance(meta.get("sources"), dict) or not meta["sources"]:
        raise ValueError("Missing snapshot inventory")
    for key, digest in meta["sources"].items():
        if not SOURCE_ID.fullmatch(key):
            raise ValueError("Invalid snapshot id")
        file = version / (key + ".txt")
        if file.resolve() != file or _digest(_read_text(file)) != digest:
            raise ValueError("Snapshot checksum mismatch: " + key)
    return meta


def _locations(catalog: dict) -> dict:
    return {e["id"]: e.get("url", e.get("path")) for e in catalog["sources"]}


def _online(catalog: dict, root: Path, base: Path, *, capture=False) -> tuple[dict, dict]:
    entries = catalog.get("sources")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Missing catalog sources")
    urls = set()
    seen = set()
    for entry in entries:
        key = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(key, str) or not SOURCE_ID.fullmatch(key) or key in seen:
            raise ValueError("Invalid or duplicate source")
        seen.add(key)
        location, _ = _source_text(entry, root, key, online=False, fetcher=_fetch_official)
        if entry["kind"] == "url":
            urls.add(location)
    with ThreadPoolExecutor(max_workers=5) as pool:
        remote = dict(zip(urls, pool.map(_fetch_official, urls)))
    if any(not body.strip() or body.lstrip().lower().startswith(("<!doctype html", "<html")) for body in remote.values()):
        raise ValueError("Expected nonempty official documentation text")
    data = capture_candidates(catalog, root, fetcher=remote.__getitem__)["sources"] if capture else {}
    report = check_sources(catalog, root, base, online=True, fetcher=remote.__getitem__)
    if capture and any(row["current_sha256"] != _digest(data[row["id"]]) for row in report["sources"] if row["id"] in data):
        raise ValueError("Local sources changed during capture")
    return report, data


def _summary(report: dict) -> dict:
    proposals = {}
    for row in report["sources"]:
        if row["status"] == "UNCHANGED":
            continue
        key = row["id"]
        host = key.removeprefix("workspace-").split("-")[0]
        profile = {"codex": "codex.md", "claude": "claude_code.md",
                   "antigravity": "antigravity.md"}.get(host, "README.md")
        proposals[key] = dict(status=row["status"], targets=[profile, "matrix.md"], **row["impact"])
    return proposals


def _writeback(root: Path, target: Path, lesson: str, task: str) -> dict:
    if active_baseline(root) != target or _bundle(target, "review.json").get("status") != "reviewed":
        raise ValueError("Writeback requires the active reviewed version")
    if not lesson or not lesson.strip() or len(lesson) > 600 or len(lesson.splitlines()) != 1:
        raise ValueError("Provide one reviewed lesson of at most 600 characters")
    path = root / "WORKSPACE_ENGINEERING/methods/harness_profiles/README.md"
    if path.resolve() != path:
        raise ValueError("Unexpected writeback destination")
    marker = f"<!-- harness-review {target.name} -->"
    body = _read_text(path)
    if marker in body:
        raise ValueError("Version already documented")
    newline = "\r\n" if "\r\n" in body else "\n"
    entry = newline.join([marker, f"- **{target.name}** ({task}) {lesson.strip()}", ""])
    anchor = "## Reviewed lessons" + newline
    updated = body.replace(anchor, anchor + newline + entry, 1)
    if updated == body:
        raise ValueError("Missing writeback anchor")
    temporary = staging_root() / (uuid4().hex + ".md")
    try:
        temporary.write_bytes(updated.encode("utf-8"))
        if _read_text(path) != body:
            raise ValueError("Concurrent README edit, retry writeback")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return _completed(target.parent, "writeback", task, version=target.name,
                      destination=path.relative_to(root).as_posix())


def _completed(library: Path, action: str, task: str, **details) -> dict:
    facts = dict(baseline_modified=action in {"approve", "rollback"},
                 writeback_completed=action == "writeback", **details)
    try:
        return _journal(library, action, task, status="OK", **facts)
    except (OSError, ValueError) as exc:
        return dict(status="ERROR", message=f"{action} completed but history failed: {exc}", **facts)


def manage(args, catalog: dict, root: Path) -> dict:
    action = args.action
    library = library_root(root)
    if action == "history":
        directory = library / "history"
        if directory.resolve() != directory:
            raise ValueError("Redirected history")
        return {"status": "OK", "active": active_baseline(root).name,
                "events": [json.loads(_read_text(f)) for f in sorted(directory.glob("*.json"), reverse=True)[:100]
                           if f.resolve() == f]}
    if not args.task or not re.fullmatch(r"TASK-\d{8}-\d+", args.task):
        raise ValueError("Supply an active maintenance TASK id")
    library.mkdir(parents=True, exist_ok=True)
    pointer = library / "current.txt"
    if action == "audit":
        previous = None
        try:
            base = active_baseline(root)
            previous = base.name
            report, _ = _online(catalog, root, base)
        except (ValueError, OSError) as exc:
            _journal(library, action, args.task, version=previous, status="ERROR", error=str(exc))
            raise
        return _journal(library, action, args.task, version=previous, status=report["status"],
                        checked=len(report["sources"]), proposals=_summary(report), baseline_modified=False)
    base = active_baseline(root) if pointer.exists() else None
    previous = base.name if base else None
    target = _version_dir(library, args.version or "")
    if action == "writeback":
        return _writeback(root, target, args.lesson, args.task)
    if action == "capture":
        if target.exists():
            raise ValueError("Version already exists")
        report, data = _online(catalog, root, base or target, capture=True)
        proposals = _summary(report)
        target.mkdir()
        for key, body in data.items():
            (target / (key + ".txt")).write_bytes(body.encode("utf-8"))
        _save(target / "candidate.json", dict(status="pending_review", previous=previous,
              sources={k: _digest(v) for k, v in data.items()}, locations=_locations(catalog),
              proposals=proposals, task=args.task))
        _save(target / "diff.json", report)
        return _journal(library, action, args.task, status="PENDING", version=target.name,
                        previous=previous, proposals=proposals, directory=str(target))
    if not all(v and v.strip() for v in (args.reviewer, args.reason)):
        raise ValueError("Reviewer and reason required")
    decision = dict(reviewer=args.reviewer, reason=args.reason)
    lock = library / ".switch.lock"
    with lock.open("x") as stream:
        stream.write(args.task)
    temp = library / (uuid4().hex + ".tmp")
    try:
        if action == "approve":
            candidate = _bundle(target, "candidate.json")
            if candidate.get("status") != "pending_review" or candidate.get("previous") != previous:
                raise ValueError("Candidate is stale")
            if candidate.get("locations") != _locations(catalog) or set(candidate["sources"]) != set(_locations(catalog)):
                raise ValueError("Catalog changed since capture")
            _, fresh = _online(catalog, root, target, capture=True)
            if candidate["sources"] != {k: _digest(v) for k, v in fresh.items()}:
                raise ValueError("Upstream changed since review")
            _save(target / "review.json", dict(candidate, status="reviewed", task=args.task,
                  reviewed_at=datetime.now(timezone.utc).isoformat(), **decision))
        elif action != "rollback":
            raise ValueError("Unknown operation")
        if _bundle(target, "review.json").get("status") != "reviewed":
            raise ValueError("Unreviewed rollback target")
        if (active_baseline(root) if pointer.exists() else None) != base:
            raise ValueError("Active baseline changed")
        temp.write_bytes((target.name + "\n").encode())
        temp.replace(pointer)
        return _completed(library, action, args.task, version=target.name, previous=previous, **decision)
    finally:
        temp.unlink(missing_ok=True)
        lock.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Workspace harness source reviews")
    parser.add_argument("action", choices=("check", "capture", "approve", "rollback", "history", "audit", "writeback"))
    for option in ("version", "task", "reviewer", "reason", "lesson"):
        parser.add_argument("--" + option)
    parser.add_argument("--root", type=Path, default=WORKSPACE_ROOT)
    parser.add_argument("--catalog", type=Path, default=WORKSPACE_ROOT / "WORKSPACE_ENGINEERING/methods/harness_profiles/sources.yaml")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--online", action="store_true", help="Fetch only approved official HTTPS sources.")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args()
    try:
        catalog = yaml.safe_load(_read_text(args.catalog))
        if not isinstance(catalog, dict):
            raise ValueError("invalid harness source catalog")
        if args.action == "check":
            baseline = args.baseline or active_baseline(args.root)
            payload = check_sources(catalog, args.root, baseline, online=args.online)
        else:
            if args.action != "history":
                from scripts.workspace.task_record_store import active_registration
                if args.root.resolve() != WORKSPACE_ROOT.resolve() or args.catalog.resolve() != (
                        WORKSPACE_ROOT / "WORKSPACE_ENGINEERING/methods/harness_profiles/sources.yaml").resolve():
                    raise ValueError("Use registered Workspace sources for writes")
                active_registration(args.task or "", "external_write", expected_task_type="harness_library_maintenance")
                if args.action == "writeback":
                    active_registration(args.task, "workspace_write", expected_task_type="harness_library_maintenance")
            payload = manage(args, catalog, args.root)
    except (OSError, UnicodeError, ValueError, yaml.YAMLError) as exc:
        payload = {"status": "ERROR", "message": str(exc), "baseline_modified": False}
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Status: {payload['status']}")
        if payload.get("message"):
            print(payload["message"])
        for row in payload.get("sources", []):
            print(f"{row['id']}: {row['status']}")
            if row.get("diff"):
                print(row["diff"])
    return 0 if payload["status"] in {"UNCHANGED", "OK", "PENDING"} else 1 if payload["status"] == "ERROR" else 2


if __name__ == "__main__":
    raise SystemExit(main())
