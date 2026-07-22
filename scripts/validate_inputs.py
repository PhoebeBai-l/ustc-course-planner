#!/usr/bin/env python3
"""Validate normalized USTC course planner input."""

from __future__ import annotations

import argparse
import sys

import planner_core


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate normalized USTC course planner input.")
    parser.add_argument("input")
    args = parser.parse_args()
    data = planner_core.load_data(args.input)
    errors = planner_core.validate_data(data)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print("OK: input is valid")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
