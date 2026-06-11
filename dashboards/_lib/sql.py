"""Small SQL helpers for dashboard queries."""

from __future__ import annotations

import re


def validate_table_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"invalid dataset table name: {name!r}")
    return name


def sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"
