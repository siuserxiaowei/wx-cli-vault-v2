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

    @classmethod
    def load(cls) -> "Settings":
        binary = os.environ.get("WX_CLI_BIN") or shutil.which("wx-cli")
        if not binary:
            binary = str(pathlib.Path.home() / ".local/bin/wx-cli")
        output = pathlib.Path(
            os.environ.get(
                "WXV_OUTPUT_DIR",
                str(pathlib.Path.home() / "Library/Caches/wx-cli-vault-v2"),
            )
        ).expanduser()
        try:
            timeout = int(os.environ.get("WXV_TIMEOUT", "90"))
        except ValueError as exc:
            raise ValueError("WXV_TIMEOUT 必须是正整数") from exc
        if timeout <= 0:
            raise ValueError("WXV_TIMEOUT 必须是正整数")
        return cls(binary, output, timeout)
