"""C++ 核心与 Python 实现的一致性对拍。

同一份数据、同一套机制（保序字典编码 / RLE / Zone Map 跳块 / 谓词下推），
C++ 版 (cpp/colscan_core.cpp) 与 Python 版 (colscan/) 的过滤结果必须一致：
命中行数相同、Zone Map 实际裁块。g++ 不可用时跳过（CI 上必跑）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bench import gen_rows  # noqa: E402
from colscan import ColumnStore  # noqa: E402


def build_and_run(rows: int, seed: int) -> dict:
    """编译 C++ 核心并运行，返回解析后的键值输出。"""
    gpp = shutil.which("g++")
    if not gpp:
        raise unittest.SkipTest("g++ 不可用，跳过 C++ 对拍")
    build_dir = os.path.join(ROOT, "build")
    os.makedirs(build_dir, exist_ok=True)
    exe = os.path.join(build_dir, "colscan_core")
    subprocess.run(
        [gpp, "-O2", "-std=c++17", "-o", exe,
         os.path.join(ROOT, "cpp", "colscan_core.cpp")],
        check=True,
    )
    proc = subprocess.run([exe, str(rows), str(seed)],
                          capture_output=True, text=True, check=True)
    out = {}
    for line in proc.stdout.strip().splitlines():
        k, _, v = line.partition("=")
        out[k] = v
    self_check = out.pop("VERIFY", "")
    if self_check != "OK":
        raise AssertionError(f"C++ 内部校验失败: {self_check}")
    return out


class CppEquivTest(unittest.TestCase):
    """C++ 核心模块与 Python 实现的对拍测试。"""

    def test_filter_matches_python(self):
        rows = 20_000
        cpp = build_and_run(rows, 42)
        cities, amounts = gen_rows(rows)
        store = ColumnStore({"city": cities, "amount": amounts})
        hits = store.scan_filter("city", "==", "beijing")
        self.assertEqual(int(cpp["col_hits"]), len(hits),
                         "C++ 与 Python 的过滤命中数不一致")
        self.assertEqual(cpp["row_hits"], cpp["col_hits"],
                         "C++ 行式与列式结果不一致")

    def test_ordered_dict_enables_zone_skip(self):
        """保序字典编码下 Zone Map 必须真的裁块（这是 C++ 版的机制增量）。"""
        cpp = build_and_run(20_000, 42)
        self.assertEqual(int(cpp["dict_size"]), 6)
        self.assertGreater(int(cpp["zone_skipped"]), 0,
                           "聚集数据下 Zone Map 应跳过大量块")


if __name__ == "__main__":
    unittest.main()
