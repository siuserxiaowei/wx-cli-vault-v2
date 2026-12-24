from __future__ import annotations

import hashlib
import os
import pathlib
import re
import shutil
import stat
import subprocess
from datetime import datetime
from typing import Any

from .cache import WECHAT_SOURCE_ROOT, VaultStore
from .errors import WxvError
from .timeparse import format_ts

_MD5_RE = re.compile(rb"[0-9a-f]{32}")


def _extract_md5_candidates(packed_info: Any) -> list[str]:
    if not packed_info:
        return []
    raw = packed_info if isinstance(packed_info, (bytes, bytearray)) else str(packed_info).encode("utf-8", errors="ignore")
    found = [m.group(0).decode("ascii") for m in _MD5_RE.finditer(raw.lower())]
    return list(dict.fromkeys(found))


_VISION_JXA = r"""
ObjC.import('Foundation');
ObjC.import('Vision');
ObjC.import('AppKit');
function run(argv) {
  if (!argv || argv.length === 0) return '';
  var imgPath = argv[0];
  var nsUrl = $.NSURL.fileURLWithPath(imgPath);
  var req = $.VNRecognizeTextRequest.alloc.init;
  req.setRecognitionLevel($.VNRequestTextRecognitionLevelAccurate);
  req.setUsesLanguageCorrection(true);
  req.setRecognitionLanguages($(['zh-Hans', 'en-US']));
  var handler = $.VNImageRequestHandler.alloc.initWithURLOptions(nsUrl, $({}));
  var err = Ref();
  handler.performRequestsError($([req]), err);
  var results = req.results;
  if (!results) return '';
  var lines = [];
  for (var i = 0; i < results.count; i++) {
    var cand = results.objectAtIndex(i).topCandidates(1);
    if (cand && cand.count > 0) {
      lines.push(ObjC.unwrap(cand.objectAtIndex(0).string));
    }
  }
  return lines.join('\n');
}
"""


def _ocr_image(image_path: pathlib.Path) -> tuple[str, str]:
    """Run local OCR via zero-dep macOS Vision (JXA) first, falling back to tesseract."""
    if shutil.which("osascript"):
        try:
            proc = subprocess.run(
                ["/usr/bin/osascript", "-l", "JavaScript", "-e", _VISION_JXA, str(image_path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip(), "macos-vision"
        except (OSError, subprocess.TimeoutExpired):
            pass
    if shutil.which("tesseract"):
        proc = subprocess.run(
            ["tesseract", str(image_path), "stdout", "-l", "chi_sim+eng"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if proc.returncode == 0:
            return proc.stdout.strip(), "tesseract"
    return "", "none"


def scan_images(
    store: VaultStore,
    wx: Any,
    chat_query: str,
    *,
    since_ts: int = 0,
    until_ts: int | None = None,
    limit: int = 20,
    decode: bool = False,
    ocr: bool = False,
    out_dir: pathlib.Path | None = None,
    source_root: pathlib.Path = WECHAT_SOURCE_ROOT,
) -> dict[str, Any]:
    # Resolve target chat
    contacts = store.contacts()
    q = chat_query.lower()
    target_u = None
    for u, c in contacts.items():
        if u == chat_query or q in c.remark.lower() or q in c.nick_name.lower() or q in c.alias.lower():
            target_u = u
            break
    if not target_u:
        raise WxvError(f"找不到会话：{chat_query}")

    msgs = store.read_messages(target_u, since_ts=since_ts, until_ts=until_ts, limit=500) if limit > 0 else []
    img_msgs = [m for m in msgs if m["base_type"] == 3][-limit:] if limit > 0 else []

    account_dir = store.db_storage.parent.name
    account_data_dir = source_root / account_dir
    chat_hash = hashlib.md5(target_u.encode("utf-8")).hexdigest()
    attach_base = account_data_dir / "msg/attach" / chat_hash

    if decode and out_dir is None:
        out_dir = pathlib.Path.home() / "Library/Caches/wx-cli-vault-v2/decoded-images"
    if decode and out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(out_dir, stat.S_IRWXU)
        except OSError:
            pass

    items: list[dict[str, Any]] = []
    matched = 0
    decoded_cnt = 0
    ocr_cnt = 0

    for m in img_msgs:
        md5s = _extract_md5_candidates(m.get("packed_info_data"))
        try:
            ym = datetime.fromtimestamp(int(m["create_time"])).strftime("%Y-%m") if m["create_time"] else ""
        except (TypeError, ValueError, OSError, OverflowError):
            ym = ""
        dat_path: pathlib.Path | None = None
        hit_md5 = md5s[0] if md5s else ""

        if ym and md5s and attach_base.is_dir():
            img_dir = attach_base / ym / "Img"
            if img_dir.is_dir():
                for candidate_md5 in md5s:
                    for ext in (f"{candidate_md5}.dat", f"{candidate_md5}_h.dat", f"{candidate_md5}_m.dat", f"{candidate_md5}_t.dat"):
                        p = img_dir / ext
                        if p.exists() and not p.is_symlink():
                            dat_path = p
                            hit_md5 = candidate_md5
                            break
                    if dat_path:
                        break

        status = "matched" if dat_path else "not_found"
        if dat_path:
            matched += 1

        decoded_path = ""
        ocr_text = ""
        ocr_engine = ""

        if decode and dat_path is not None and out_dir is not None:
            try:
                out_file = out_dir / f"{hit_md5}_{m['local_id']}.jpg"
                wx.decode_image(str(dat_path), data_dir=str(account_data_dir), output=str(out_file))
                if out_file.exists():
                    if not out_file.is_symlink():
                        try:
                            os.chmod(out_file, stat.S_IRUSR | stat.S_IWUSR)
                        except OSError:
                            pass
                    decoded_path = str(out_file)
                    decoded_cnt += 1
                    status = "decoded"
                    if ocr:
                        ocr_text, ocr_engine = _ocr_image(out_file)
                        if ocr_text:
                            ocr_cnt += 1
            except Exception as exc:
                status = f"decode_error:{exc}"

        items.append(
            {
                "local_id": m["local_id"],
                "create_time": m["create_time"],
                "time": format_ts(m["create_time"]),
                "sender": m["sender_display_name"] or m["sender"],
                "md5": hit_md5,
                "dat_path": str(dat_path) if dat_path else "",
                "decoded_path": decoded_path,
                "ocr_text": ocr_text[:500],
                "ocr_engine": ocr_engine,
                "status": status,
            }
        )

    return {
        "chat": store.display_name(target_u),
        "chat_id": target_u,
        "summary": {
            "total_image_msgs": len(img_msgs),
            "matched": matched,
            "decoded": decoded_cnt,
            "ocr_ok": ocr_cnt,
        },
        "caveat": "OCR 文字仅作候选参考，关键数字/合同请核对原图。",
        "items": items,
    }
