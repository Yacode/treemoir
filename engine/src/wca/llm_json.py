"""Robust extraction of one JSON object from LLM text output.

Handles BOM/whitespace, reasoning blocks, ```json fences (including unclosed),
surrounding explanation, multiple objects, trailing text/commas, nested braces
and common full-width quote/colon mistakes. Never returns an empty object unless
allow_empty=True.
"""
from __future__ import annotations

import json
import re
from typing import Any


def _strip_wrappers(text: str) -> str:
    s = str(text or "").lstrip("\ufeff").strip()
    if not s:
        return ""
    # Remove paired thinking/reasoning blocks; also drop an unclosed trailing reasoning block.
    s = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", " ", s, flags=re.I | re.S)
    s = re.sub(r"<analysis>.*?</analysis>", " ", s, flags=re.I | re.S)
    s = re.sub(r"<reasoning>.*?</reasoning>", " ", s, flags=re.I | re.S)
    lower = s.lower()
    close_idx = lower.rfind("</think>")
    if close_idx >= 0:
        s = s[close_idx + len("</think>"):]
    else:
        s = re.sub(r"<think(?:ing)?>", " ", s, flags=re.I)
    # Remove markdown fences anywhere (works for ```json ... ``` and unclosed fences).
    s = re.sub(r"```[A-Za-z0-9_-]*[ \t]*\r?\n?", "", s)
    return s.strip()


def _strip_trailing_commas(s: str) -> str:
    out: list[str] = []
    in_str = False
    esc = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and s[j] in " \t\r\n":
                j += 1
            if j < n and s[j] in "}]":
                i += 1  # drop trailing comma
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _repair_fullwidth(s: str) -> str:
    """Limited repair for structural smart quotes, Chinese colons and commas.

    Content inside ASCII strings is never rewritten; content inside curly-quoted
    strings is preserved except for the closing delimiter.
    """
    if not any(ch in s for ch in ("“", "”", "：", "，")):
        return s
    out: list[str] = []
    in_ascii = False
    esc = False
    in_curly = False
    for ch in s:
        if in_ascii:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_ascii = False
            continue
        if in_curly:
            if ch == "”":
                out.append('"')
                in_curly = False
            else:
                out.append(ch)
            continue
        if ch == '"':
            in_ascii = True
            out.append(ch)
        elif ch == "“":
            in_curly = True
            out.append('"')
        elif ch == "”":
            out.append('"')
        elif ch == "：":
            out.append(":")
        elif ch == "，":
            out.append(",")
        else:
            out.append(ch)
    return "".join(out)


def _decode_first_object(s: str, allow_empty: bool = False) -> dict[str, Any] | None:
    dec = json.JSONDecoder()
    pos = 0
    while True:
        idx = s.find("{", pos)
        if idx < 0:
            return None
        try:
            obj, _end = dec.raw_decode(s, idx)
        except Exception:
            pos = idx + 1
            continue
        if isinstance(obj, dict) and (allow_empty or len(obj) > 0):
            return obj
        pos = idx + 1


def extract_json_object(text: str, allow_empty: bool = False) -> dict[str, Any] | None:
    if not isinstance(text, str):
        return None
    base = _strip_wrappers(text)
    if not base:
        return None
    variants = [base]
    no_comma = _strip_trailing_commas(base)
    if no_comma != base:
        variants.append(no_comma)
    repaired = _repair_fullwidth(base)
    if repaired != base:
        variants.append(repaired)
        repaired_nc = _strip_trailing_commas(repaired)
        if repaired_nc != repaired:
            variants.append(repaired_nc)
    for cand in variants:
        obj = _decode_first_object(cand, allow_empty=allow_empty)
        if obj is not None:
            return obj
    return None
