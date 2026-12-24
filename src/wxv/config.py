from __future__ import annotations

import os
import pathlib
import shutil
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    wx_cli: str
    output_dir: pathlib.Path
    timeout_seconds: int = 90
    state_dir: pathlib.Path | None = None
    account: str | None = None

    @property
    def resolved_state_dir(self) -> pathlib.Path:
        if self.state_dir is not None:
            return self.state_dir
        return pathlib.Path.home() / ".local/state/wxv"

    @classmethod
    def load(cls, *, account: str | None = None) -> "Settings":
        binary = os.environ.get("WX_CLI_BIN") or shutil.which("wx-cli")
        if not binary:
            for candidate in (
                pathlib.Path.home() / ".local/bin/wx-cli",
                pathlib.Path("/opt/homebrew/bin/wx-cli"),
                pathlib.Path("/usr/local/bin/wx-cli"),
            ):
                if candidate.exists():
                    binary = str(candidate)
                    break
        if not binary:
            binary = str(pathlib.Path.home() / ".local/bin/wx-cli")

        output = pathlib.Path(
            os.environ.get(
                "WXV_OUTPUT_DIR",
                str(pathlib.Path.home() / "Library/Caches/wx-cli-vault-v2"),
            )
        ).expanduser()
        state = pathlib.Path(
            os.environ.get(
                "WXV_STATE_DIR",
                str(pathlib.Path.home() / ".local/state/wxv"),
            )
        ).expanduser()
        try:
            timeout = int(os.environ.get("WXV_TIMEOUT", "90"))
        except ValueError as exc:
            raise ValueError("WXV_TIMEOUT 必须是正整数") from exc
        if timeout <= 0:
            raise ValueError("WXV_TIMEOUT 必须是正整数")
        acct = account or os.environ.get("WXV_ACCOUNT") or None
        return cls(binary, output, timeout, state, acct)
