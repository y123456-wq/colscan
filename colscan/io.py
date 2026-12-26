"""CSV 读入与查询值解析（仅用 Python 标准库）。"""
from __future__ import annotations

import csv
import re
from pathlib import Path

FILTER_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(==|>=|<=|>|<)\s*(.+?)\s*$")


def coerce_value(text):
    """把命令行/CSV 文本转成 int / float / str，保留原始字符串语义。"""
    s = str(text).strip()
    if not s:
        return s
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        return s


def parse_filter(expr):
    """解析形如 'city==beijing' 或 'amount>=100' 的谓词。"""
    m = FILTER_RE.match(expr)
    if not m:
        raise ValueError("invalid filter expression: %s" % expr)
    return m.group(1), m.group(2), coerce_value(m.group(3))


def load_csv(path, columns=None, infer_types=True):
    """读取 CSV 为 {列名: [值]}，供 ColumnStore 直接构造。

    columns 为 None 时使用表头全部列；否则只读取指定列（缺失列报错）。
    """
    p = Path(path)
    with p.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError("csv has no header: %s" % path)
        wanted = reader.fieldnames if columns is None else list(columns)
        missing = [c for c in wanted if c not in reader.fieldnames]
        if missing:
            raise ValueError("csv missing columns: %s" % ", ".join(missing))
        data = {c: [] for c in wanted}
        for row in reader:
            for c in wanted:
                val = row[c]
                data[c].append(coerce_value(val) if infer_types else ("" if val is None else val))
    return data
