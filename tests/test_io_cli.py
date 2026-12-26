"""CSV IO、多列 group_by 与命令行的回归测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from colscan import ColumnStore
from colscan.io import coerce_value, load_csv, parse_filter

ROOT = Path(__file__).resolve().parent.parent

SAMPLE_CSV = """city,status,amount
bj,paid,10
bj,open,20
sh,paid,30
bj,paid,40
sh,open,50
"""


class TestIO(unittest.TestCase):
    def test_coerce_value(self):
        self.assertEqual(coerce_value("42"), 42)
        self.assertEqual(coerce_value("3.5"), 3.5)
        self.assertEqual(coerce_value("beijing"), "beijing")
        self.assertEqual(coerce_value(""), "")

    def test_parse_filter(self):
        self.assertEqual(parse_filter("city==beijing"), ("city", "==", "beijing"))
        self.assertEqual(parse_filter("amount >= 12.5"), ("amount", ">=", 12.5))
        with self.assertRaises(ValueError):
            parse_filter("bad expression")

    def test_load_csv_projection_and_types(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sample.csv"
            p.write_text(SAMPLE_CSV, encoding="utf-8")
            data = load_csv(p, columns=["city", "amount"])
            self.assertEqual(list(data), ["city", "amount"])
            self.assertEqual(data["city"], ["bj", "bj", "sh", "bj", "sh"])
            self.assertEqual(data["amount"], [10, 20, 30, 40, 50])
            with self.assertRaises(ValueError):
                load_csv(p, columns=["missing"])


class TestMultiColumnGroupBy(unittest.TestCase):
    def setUp(self):
        self.data = {
            "city": ["bj", "bj", "sh", "bj", "sh"],
            "status": ["paid", "open", "paid", "paid", "open"],
            "amount": [10, 20, 30, 40, 50],
        }

    def naive(self, agg, encode):
        store = ColumnStore(self.data, encode=encode)
        rows = [
            (store.columns["city"].value_at(i), store.columns["status"].value_at(i),
             store.columns["amount"].value_at(i))
            for i in range(store.length)
        ]
        acc = {}
        for city, status, amount in rows:
            acc.setdefault((city, status), []).append(amount)
        out = {}
        for (city, status), vals in acc.items():
            v = sum(vals) if agg == "sum" else (len(vals) if agg == "count" else sum(vals) / len(vals))
            out["%s|%s" % (city, status)] = round(v, 6)
        return out

    def test_matches_row_oracle_with_and_without_encoding(self):
        ids = [0, 1, 2, 3, 4]
        for encode in (True, False):
            store = ColumnStore(self.data, encode=encode)
            for agg in ("sum", "count", "avg"):
                with self.subTest(encode=encode, agg=agg):
                    self.assertEqual(
                        store.group_by(["city", "status"], "amount", ids, agg),
                        self.naive(agg, encode),
                    )

    def test_single_column_aggregate_compat(self):
        store = ColumnStore(self.data, encode=True)
        self.assertEqual(store.aggregate("city", "amount", [0, 1, 3], "sum"), {"bj": 70})
        with self.assertRaises(ValueError):
            store.group_by([], "amount", [0], "sum")


class TestCLI(unittest.TestCase):
    def test_query_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            csv_path = Path(td) / "sample.csv"
            out_path = Path(td) / "result.json"
            csv_path.write_text(SAMPLE_CSV, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-m", "colscan", "query", str(csv_path),
                 "--filter", "amount>=10", "--group", "city,status",
                 "--agg", "sum", "--value", "amount", "--out", str(out_path)],
                cwd=str(ROOT), capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(result["rows"], 5)
            self.assertEqual(result["groups"], {
                "bj|paid": 50, "bj|open": 20, "sh|paid": 30, "sh|open": 50,
            })

    def test_invalid_filter_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            csv_path = Path(td) / "sample.csv"
            csv_path.write_text(SAMPLE_CSV, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-m", "colscan", "query", str(csv_path), "--filter", "broken"],
                cwd=str(ROOT), capture_output=True, text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("error:", proc.stderr)


if __name__ == "__main__":
    unittest.main()
