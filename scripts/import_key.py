#!/usr/bin/env python3
"""One-time import of the existing WeChat master key into the app's Keychain item.

Reads a legacy key file only when explicitly invoked by the user during
migration; the app itself never reads that file at runtime.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tomllib
from datetime import datetime
from pathlib import Path

KEYCHAIN_SERVICE = "com.treemoir.keys"
LEGACY_FILES: list[Path] = []  # pass --source-config to import from a legacy config


def normalize_master(raw: str) -> str | None:
    s = (raw or "").strip().removeprefix("0x")
    if len(s) == 64 and all(c in "0123456789abcdefABCDEF" for c in s):
        return s.lower()
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", required=True, help="WeChat account directory id, e.g. wxid_xxx_104c")
    ap.add_argument("--source-config", default="", help="optional legacy config.toml (never required)")
    ap.add_argument("--service", default=KEYCHAIN_SERVICE)
    args = ap.parse_args()

    candidates = []
    if args.source_config:
        try:
            old = tomllib.loads(Path(args.source_config).read_text(encoding="utf-8"))
            p = old.get("paths", {}).get("mcp_keys")
            if p:
                candidates.append(Path(p))
        except (OSError, ValueError):
            pass
    candidates.extend(LEGACY_FILES)

    master = None
    for file in candidates:
        try:
            raw = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entry = (raw.get("accounts") or {}).get(args.account)
        if isinstance(entry, dict):
            master = normalize_master(entry.get("master", ""))
            if master:
                print(f"found master key for {args.account} in {file}")
                break
    if not master:
        print("no usable master key found in legacy key files", file=sys.stderr)
        return 1

    payload = json.dumps(
        {
            "master": master,
            "source": "legacy-import",
            "updatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        },
        ensure_ascii=False,
    )
    item = f"wechat-account:{args.account}"
    r = subprocess.run(
        ["/usr/bin/security", "add-generic-password", "-U", "-s", args.service, "-a", item, "-w", payload],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        print("failed to write Keychain item: " + (r.stderr or "").strip(), file=sys.stderr)
        return 2
    # Read back metadata (not printing the key itself).
    check = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", args.service, "-a", item, "-w"],
        capture_output=True,
        text=True,
    )
    if check.returncode != 0:
        print("read-back from Keychain failed", file=sys.stderr)
        return 3
    try:
        got = json.loads(check.stdout.strip())
        ok = normalize_master(got.get("master", "")) == master
    except ValueError:
        ok = False
    if not ok:
        print("Keychain read-back verification failed", file=sys.stderr)
        return 4
    print(f"stored in Keychain service={args.service} account={item} (verified, key not printed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
