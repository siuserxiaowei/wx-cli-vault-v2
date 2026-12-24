from __future__ import annotations

import json
import pathlib
import subprocess
from typing import Any, Sequence

from .config import Settings
from .errors import ExternalCommandError
from .redact import text as redact_text


class WxCli:
    """Small, testable subprocess boundary for the external wx-cli binary."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.load()

    def _run(self, args: Sequence[str], *, timeout: int | None = None) -> str:
        command = [self.settings.wx_cli, *args]
        try:
            proc = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout or self.settings.timeout_seconds,
            )
        except FileNotFoundError as exc:
            raise ExternalCommandError(
                f"找不到 wx-cli。请先安装，或设置 WX_CLI_BIN。当前路径是 {self.settings.wx_cli}"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ExternalCommandError(f"wx-cli 超时：{' '.join(command)}") from exc
        if proc.returncode:
            detail = str(redact_text((proc.stderr or proc.stdout).strip(), identifiers=False))
            raise ExternalCommandError(
                f"wx-cli 退出码 {proc.returncode}：{detail[-1200:]}"
            )
        return proc.stdout

    def passthrough(self, args: Sequence[str], *, timeout: int | None = None) -> int:
        command = [self.settings.wx_cli, *args]
        try:
            proc = subprocess.run(command, check=False, timeout=timeout or self.settings.timeout_seconds)
            return proc.returncode
        except FileNotFoundError as exc:
            raise ExternalCommandError(
                f"找不到 wx-cli。请先安装，或设置 WX_CLI_BIN。当前路径是 {self.settings.wx_cli}"
            ) from exc

    def json(self, args: Sequence[str]) -> Any:
        raw = self._run(args)
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ExternalCommandError("wx-cli 没有返回合法 JSON") from exc

    def _account_args(self) -> list[str]:
        return ["--account", self.settings.account] if self.settings.account else []

    def contacts(self, search: str | None = None, limit: int = 50) -> Any:
        args = ["contacts", "--format", "json", "--limit", str(max(0, limit)), "--no-server", *self._account_args()]
        if search:
            args += ["--search", search]
        return self.json(args)

    def query(
        self,
        contact: str,
        *,
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        all_messages: bool = False,
    ) -> Any:
        args = ["query", "--format", "json", "--no-server", *self._account_args()]
        if since:
            args += ["--since", since]
        if until:
            args += ["--until", until]
        if all_messages:
            args.append("--all")
        else:
            args += ["--limit", str(max(0, limit))]
        args += ["--", contact]
        return self.json(args)

    def search(self, keyword: str, *, since: str | None = None) -> Any:
        args = ["search", "--format", "json", "--no-server", *self._account_args()]
        if since:
            args += ["--since", since]
        args += ["--", keyword]
        return self.json(args)

    def timeline(self, *, since: str = "24h", limit: int = 50, offset: int = 0) -> Any:
        return self.json(
            [
                "timeline",
                "--since",
                since,
                "--limit",
                str(max(0, limit)),
                "--offset",
                str(max(0, offset)),
                "--format",
                "json",
                "--no-server",
                *self._account_args(),
            ]
        )

    def sessions(self, limit: int = 20, all_sessions: bool = False) -> Any:
        args = ["sessions", "--format", "json", "--no-server", *self._account_args()]
        if all_sessions:
            args.append("--all")
        else:
            args += ["--limit", str(max(0, limit))]
        return self.json(args)

    def paths(self) -> dict[str, Any]:
        return self.json(["paths", "--json"])

    def refresh(self) -> str:
        return self._run(["decrypt", "--incremental", *self._account_args()], timeout=max(180, self.settings.timeout_seconds))

    def status(self) -> str:
        return self._run(["status"])

    def decode_image(self, dat_path: str, *, data_dir: str, output: str) -> str:
        return self._run(["decode-image", dat_path, "-d", data_dir, "-o", output])

    def export(self, contact: str, output_dir: pathlib.Path) -> str:
        output_dir.mkdir(parents=True, exist_ok=True)
        return self._run(["export", "-o", str(output_dir), "--all", *self._account_args(), "--", contact])
