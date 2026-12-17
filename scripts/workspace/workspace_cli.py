from __future__ import annotations

import argparse
import subprocess
import sys
from typing import Sequence

from scripts.workspace.cli.arguments import build_parser as build_parser
from scripts.workspace.cli.commands import COMMANDS
from scripts.workspace.runtime import WORKSPACE_ROOT, powershell_executable


def run_command(command: Sequence[str]) -> int:
    return subprocess.run(list(command), cwd=WORKSPACE_ROOT, check=False).returncode


def resolver_command(args: argparse.Namespace, *, strict_budget: bool = False) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "scripts.workspace.resolve_task_context",
    ]

    if args.action == "list":
        command.append("--list")
    elif args.action == "resolve":
        command.append(args.task_id)
    else:
        raise ValueError(f"Unsupported resolver action: {args.action}")

    command.extend(["--format", args.format])
    for binding in getattr(args, "bind", []):
        command.extend(["--bind", binding])
    if getattr(args, "include_optional", False):
        command.append("--include-optional")
    if getattr(args, "no_token_count", False):
        command.append("--no-token-count")
    if strict_budget or getattr(args, "strict_budget", False):
        command.append("--strict-budget")
    if getattr(args, "encoding", None):
        command.extend(["--encoding", args.encoding])
    return command


def dispatch(args: argparse.Namespace) -> int:
    if args.command == "task":
        return run_command(resolver_command(args))
    if args.command == "preflight":
        return run_command(resolver_command(args, strict_budget=True))
    if args.command == "reports":
        if args.action == "status":
            command = [sys.executable, "-m", "scripts.reporting.report_status"]
            for report_id in args.report_id:
                command.extend(["--report-id", report_id])
            command.extend(["--format", args.format])
            if args.strict:
                command.append("--strict")
            return run_command(command)

        refresh_commands = {
            "manifest-validation": [
                sys.executable,
                "-m", "scripts.validation.validate_manifest",
            ],
            "protocol-validation": [
                sys.executable,
                "-m", "scripts.validation.validate_protocols",
            ],
            "workspace": [
                powershell_executable(),
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(WORKSPACE_ROOT / "scripts" / "reporting" / "sync_report.ps1"),
            ],
        }
        targets = (
            tuple(refresh_commands)
            if args.report_id == "all-current"
            else (args.report_id,)
        )
        for target in targets:
            return_code = run_command(refresh_commands[target])
            if return_code != 0:
                return return_code
        return 0
    builder = COMMANDS.get(args.command)
    if builder is None:
        raise ValueError(f"Unsupported command: {args.command}")
    return run_command(builder(args))


def main() -> int:
    return dispatch(build_parser().parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
