"""I/O helpers for CSV encoding detection and writing."""

from __future__ import annotations

from pathlib import Path

import pandas as pd


def read_csv_with_encoding(path: str, encoding: str = "auto") -> tuple[pd.DataFrame, str]:
    """Read CSV with explicit encoding or automatic utf-8/latin-1 fallback."""
    csv_path = Path(path)
    if encoding != "auto":
        return pd.read_csv(csv_path, encoding=encoding), encoding

    last_error: Exception | None = None
    for candidate in ("utf-8", "latin-1"):
        try:
            return pd.read_csv(csv_path, encoding=candidate), candidate
        except UnicodeDecodeError as exc:
            last_error = exc

    # Should be unreachable, but keep an explicit error path.
    raise UnicodeDecodeError(
        "utf-8",
        b"",
        0,
        1,
        f"Failed to decode {csv_path} as utf-8 or latin-1: {last_error}",
    )


def write_csv(df: pd.DataFrame, path: str) -> None:
    """Write DataFrame to CSV without row indexes."""
    df.to_csv(Path(path), index=False)
