"""colscan 命令行：对 CSV 做 Zone Map 过滤与分组聚合。

示例：
    python -m colscan query data.csv --filter "city==beijing" \
        --group city,status --agg sum --value amount --out result.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .io import load_csv, parse_filter
from .store import ColumnStore


def build_parser():
    p = argparse.ArgumentParser(prog="colscan", description="Zero-dependency columnar query prototype")
    sub = p.add_subparsers(dest="command", required=True)
    q = sub.add_parser("query", help="filter and aggregate a CSV file")
    q.add_argument("csv", help="path to input CSV with header")
    q.add_argument("--filter", action="append", default=[], help="predicate, e.g. 'city==beijing' (repeatable)")
    q.add_argument("--group", help="comma-separated group columns")
    q.add_argument("--value", help="numeric measure column")
    q.add_argument("--agg", choices=["sum", "count", "avg"], default="sum")
    q.add_argument("--no-encode", action="store_true", help="disable dictionary encoding")
    q.add_argument("--out", help="write JSON result to this path instead of stdout")
    return p


def run_query(args):
    needed = set()
    for expr in args.filter:
        needed.add(parse_filter(expr)[0])
    if args.group:
        needed.update(args.group.split(","))
    if args.value:
        needed.add(args.value)
    if not needed:
        raise ValueError("at least one of --filter, --group or --value is required")

    data = load_csv(args.csv, columns=sorted(needed))
    store = ColumnStore(data, encode=not args.no_encode)
    row_ids = list(range(store.length))
    predicates = [parse_filter(expr) for expr in args.filter]
    for col, op, val in predicates:
        if col not in store.columns:
            raise ValueError("unknown filter column: %s" % col)
        hits = set(store.scan_filter(col, op, val))
        row_ids = [i for i in row_ids if i in hits]

    result = {"rows": len(row_ids)}
    if args.group:
        if not args.value and args.agg != "count":
            raise ValueError("--value is required unless --agg count")
        groups = [c.strip() for c in args.group.split(",") if c.strip()]
        for c in groups:
            if c not in store.columns:
                raise ValueError("unknown group column: %s" % c)
        value_col = args.value or groups[0]
        result["groups"] = store.group_by(groups, value_col, row_ids, args.agg)
        result["agg"] = args.agg
    elif args.value:
        if args.value not in store.columns:
            raise ValueError("unknown value column: %s" % args.value)
        col = store.columns[args.value]
        raw = [col.table[c] for c in col.codes] if col.encode else col.values
        total = sum(raw[i] for i in row_ids)
        result["value"] = args.value
        result["sum"] = round(total, 6)
    return result


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        result = run_query(args)
    except (ValueError, OSError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
