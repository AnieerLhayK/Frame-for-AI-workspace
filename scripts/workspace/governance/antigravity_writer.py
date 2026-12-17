"""Loopback MCP writer for an Antigravity launch with a protected TASK binding."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import logging
import ntpath
import os
import re
import socket
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from scripts.workspace.governance import access, actors, configuration, surfaces
from scripts.workspace.plan_change_surface import resolve_task
from scripts.workspace.verify_change_scope import scope_matches

ENTRIES = {"antigravity-app", "antigravity-ide", "antigravity-vscode", "antigravity-cli"}
MAX_FILE_BYTES = 2 * 1024 * 1024
LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class LaunchBinding:
    agent: str
    client_root: Path
    task_id: str | None
    root_pid: int
    root_started: float
    caller_image: Path
    writer_sid: str
    lease_path: Path | None = None


def task_allows_write(binding: LaunchBinding, target: Path) -> None:
    if not binding.task_id:
        raise ValueError("An active TASK is required")
    registration = actors.active_external_registration(
        binding.task_id, agent=binding.agent, client_root=str(binding.client_root)
    )
    policy = configuration.load_yaml(configuration.POLICY_PATH)
    manifest = configuration.load_manifest()
    surface = surfaces.classify_path(policy, manifest, str(target))
    relative = surface["workspace_relative"]
    if not relative or surface.get("requires_external_write"):
        raise ValueError("The writer is limited to workspace_write targets")
    task = resolve_task(registration["task_type"], registration["origin"].get("bindings", []))
    if not any(scope_matches(relative, pattern) for pattern in task["context"]["write_scope"]):
        raise ValueError("Target is outside the active TASK write scope")
    lease = configuration.load_yaml(binding.lease_path) if binding.lease_path else None
    if lease is not None and lease.get("task_id") != binding.task_id:
        raise ValueError("The lease is for a different TASK")
    decision = access.check_access(
        policy, manifest, agent_name=binding.agent, operation="write",
        raw_path=str(target), lease=lease,
    )
    if decision.get("status") != "ALLOW":
        raise ValueError("Workspace capability or path check denied the write")


def existing_file(root: Path, relative: str) -> Path:
    reserved_name = getattr(ntpath, "isreserved", lambda name: PureWindowsPath(name).is_reserved())
    components = relative.split("/")
    if any(
        name.casefold() in {"", ".", "..", ".git"}
        or any(char in name for char in '\\:*?"<>|')
        or name.rstrip(" .") != name
        or any(ord(char) < 32 for char in name)
        or reserved_name(name)
        for name in components
    ):
        raise ValueError("Supply a normal workspace-relative file path")
    target = root
    for name in components:
        target = target / name
        info = target.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("The writer rejects links and reparse points")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("The writer requires an existing regular file with one link")
    return target


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def replace_file(target: Path, replacement: Path) -> None:
    # Preserve the original NTFS access rules. Keep a recovery copy if Windows
    # fails after moving the original out of the way.
    import ctypes
    from ctypes import wintypes

    replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
    replace.argtypes = [wintypes.LPCWSTR] * 3 + [wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]
    replace.restype = wintypes.BOOL
    backup = replacement.with_suffix(".original")
    if not replace(str(target), str(replacement), str(backup), 0, None, None):
        error = ctypes.WinError(ctypes.get_last_error())
        if not target.exists() and backup.is_file():
            os.replace(backup, target)
        raise error
    try:
        backup.unlink()
    except OSError:
        LOG.warning("Write committed; recovery copy remains at %s", backup)


@contextmanager
def workspace_lock(root: Path):
    """Serialize updates across entry points sharing the protected workspace."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    create.restype = wintypes.HANDLE
    wait = kernel.WaitForSingleObject
    wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait.restype = wintypes.DWORD
    release = kernel.ReleaseMutex
    release.argtypes = [wintypes.HANDLE]
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    digest = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()
    handle = create(None, False, "Global\\Workspace-Antigravity-" + digest)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        status = wait(handle, 15_000)
        if status not in (0, 0x80):
            raise OSError("Could not lock the protected workspace")
        try:
            if status == 0x80:
                raise OSError("A previous writer ended without releasing its lock")
            yield
        finally:
            release(handle)
    finally:
        close(handle)

class GuardedWriter:
    def __init__(self, binding: LaunchBinding, root: Path) -> None:
        self.binding = binding
        self.root = root.resolve(strict=True)

    def apply(self, path: str, expected_sha256: str, content_base64: str) -> str:
        if not re.fullmatch("[0-9a-f]{64}", expected_sha256):
            raise ValueError("Supply the SHA-256 of the current file")
        if len(content_base64) > (MAX_FILE_BYTES + 2) // 3 * 4:
            raise ValueError("Replacement content exceeds the writer limit")
        data = base64.b64decode(content_base64, validate=True)
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("Replacement content exceeds the writer limit")
        with workspace_lock(self.root):
            target = existing_file(self.root, path)
            task_allows_write(self.binding, target)
            if file_digest(target) != expected_sha256:
                raise ValueError("The target changed since the caller read it")
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".pending", delete=False) as stream:
                    temporary = Path(stream.name)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                if file_digest(existing_file(self.root, path)) != expected_sha256:
                    raise ValueError("The target changed during the write")
                task_allows_write(self.binding, target)
                replace_file(target, temporary)
            finally:
                if temporary:
                    temporary.unlink(missing_ok=True)
            return hashlib.sha256(data).hexdigest()


def matches_launch(scope: dict, binding: LaunchBinding, port: int) -> bool:
    import psutil

    peer = tuple(scope.get("client") or ())
    if len(peer) != 2 or peer[0] != "127.0.0.1":
        return False
    try:
        owners = [
            item.pid for item in psutil.net_connections("tcp4")
            if tuple(item.laddr) == peer and tuple(item.raddr) == ("127.0.0.1", port)
            and item.pid and item.status == psutil.CONN_ESTABLISHED
        ]
        if len(owners) != 1:
            return False
        caller = psutil.Process(owners[0])
        if not Path(caller.exe()).samefile(binding.caller_image):
            return False
        processes = [caller] if binding.agent == "antigravity-cli" else caller.parents()
        return any(process.pid == binding.root_pid and process.create_time() == binding.root_started
                   for process in processes)
    except (psutil.Error, OSError):
        return False


def build_server(binding: LaunchBinding, writer: GuardedWriter, port: int):
    from mcp.server.fastmcp import FastMCP

    tools = FastMCP("workspace-write", port=port, json_response=True, stateless_http=True)

    @tools.tool()
    def replace_workspace_file(path: str, expected_sha256: str, content_base64: str) -> dict[str, str]:
        """Replace an existing file using its current SHA-256 and base64-encoded replacement."""
        try:
            digest = writer.apply(path, expected_sha256, content_base64)
        except (ValueError, OSError) as error:
            LOG.info("Workspace write refused for %s on %s: %s", binding.agent, binding.task_id, error)
            return {"status": "denied", "reason": "The TASK, scope, file state, or write check failed"}
        except Exception:
            LOG.exception("Workspace write failed for %s on %s", binding.agent, binding.task_id)
            return {"status": "denied", "reason": "The writer or authorization check failed"}
        LOG.info("Workspace write committed for %s on %s: %s SHA-256 %s",
                 binding.agent, binding.task_id, path, digest)
        return {"status": "written", "sha256": digest}

    inner = tools.streamable_http_app()

    async def middleware(scope, receive, send):
        if scope["type"] == "http" and not matches_launch(scope, binding, port):
            await send({"type": "http.response.start", "status": 403, "headers": []})
            await send({"type": "http.response.body", "body": b"Unbound caller"})
            return
        await inner(scope, receive, send)

    return middleware


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binding", type=Path, help="Absolute launch binding installed by the trusted launcher.")
    args = parser.parse_args()
    if os.name != "nt" or not args.binding.is_absolute():
        parser.error("A Windows host and an absolute launcher binding are required")
    raw = json.loads(args.binding.read_text(encoding="utf-8"))
    port = raw.pop("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        parser.error("A fixed local MCP port is required")
    for key in ("client_root", "caller_image", "lease_path"):
        if raw.get(key):
            raw[key] = Path(raw[key])
            if not raw[key].is_absolute():
                parser.error(f"{key} must be absolute")
    binding = LaunchBinding(**raw)
    whoami = Path(os.environ["WINDIR"]) / "System32" / "whoami.exe"
    identity = subprocess.check_output([str(whoami), "/user", "/fo", "csv", "/nh"], text=True)
    writer_sid = next(csv.reader([identity.strip()]))[-1]
    if (binding.agent not in ENTRIES or writer_sid != binding.writer_sid
            or (writer_sid != "S-1-5-19" and not writer_sid.startswith("S-1-5-80-"))):
        parser.error("The entry or Windows writer identity does not match the protected launch")
    writer = GuardedWriter(binding, configuration.WORKSPACE_ROOT)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", port))
        listener.listen()
        app = build_server(binding, writer, listener.getsockname()[1])
        uvicorn.Server(uvicorn.Config(app, proxy_headers=False)).run(sockets=[listener])


if __name__ == "__main__":
    main()
