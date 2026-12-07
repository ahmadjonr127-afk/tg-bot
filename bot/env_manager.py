from __future__ import annotations

import os
from pathlib import Path


def _format_env_value(value: str) -> str:
    """Format a scalar value safely for a ``.env`` line parsed by ``python-dotenv``."""
    cleaned = value.replace("\r", "").replace("\n", " ").strip()
    if not cleaned:
        return ""
    # Values containing JSON braces, quotes, #, $, or leading/trailing markers stay unambiguous in single quotes
    # when there are no single quotes; otherwise double-quote with escapes.
    needs_quotes = any(ch in cleaned for ch in ("#", "$", '"', "'", "{", "}", ";", "="))
    if not needs_quotes:
        return cleaned
    if "'" not in cleaned:
        return f"'{cleaned}'"
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def update_env_file(env_path: Path, updates: dict[str, str], *, template_path: Path | None = None) -> None:
    """Atomically update or append key=value pairs in ``env_path`` while preserving comments and layout."""
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    elif template_path is not None and template_path.exists():
        lines = template_path.read_text(encoding="utf-8").splitlines()
    else:
        lines = []

    remaining = dict(updates)
    new_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue

        key_part, _ = line.split("=", 1)
        key = key_part.strip()
        if key.startswith("export "):
            key = key[7:].strip()

        if key in remaining:
            formatted = _format_env_value(remaining.pop(key))
            new_lines.append(f"{key}={formatted}")
        else:
            new_lines.append(line)

    if remaining:
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        for key, val in remaining.items():
            new_lines.append(f"{key}={_format_env_value(val)}")

    content = "\n".join(new_lines) + "\n"
    env_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = env_path.with_name(f".{env_path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, env_path)


def mask_secret(value: str, visible: int = 4) -> str:
    """Return a masked representation of a sensitive string."""
    text = value.strip()
    if not text:
        return "не задано"
    if len(text) <= visible * 2:
        return "*" * len(text)
    return f"{text[:visible]}...{text[-visible:]}"
