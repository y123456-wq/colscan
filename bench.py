"""benchmark：列式引擎 vs 行式朴素扫描。

用可复现的固定随机种子生成合成数据，对比：
1) 字典编码 + RLE 的存储压缩率；
2) Zone Map 跳块 + 谓词下推的过滤加速；
3) 分组聚合耗时。

运行：python bench.py
"""
from __future__ import annotations

import random
import time

from colscan import ColumnStore
from colscan.encoding import dict_encode, rle_encode, raw_nbytes, encoded_nbytes

N = 200_000
CITIES = ['beijing', 'shanghai', 'guangzhou', 'shenzhen', 'chengdu', 'wuhan']
SEED = 42


def gen_rows(n=N):
    """生成按维度聚集落盘的合成数据（OLAP 常见布局，利于 Zone Map 跳块）。

    >>> cities[:3], cities[-3:]
    (['beijing', 'beijing', 'beijing'], ['wuhan', 'wuhan', 'wuhan'])
    """
    rnd = random.Random(SEED)
    per = n // len(CITIES) + 1
    cities, amounts = [], []
    for city in CITIES:
        cities.extend([city] * per)
        amounts.extend(rnd.randint(1, 1000) for _ in range(per))
    return cities[:n], amounts[:n]


def bench_storage(cities):
    """存储对比：行式 Python 字符串 list vs 列式字典编码（整数 id）。

    只算字典编码（每个值 1 个整数 id），不叠加 RLE 的理想压缩，口径保守。
    """
    raw = raw_nbytes(cities)
    table, codes = dict_encode(cities)
    # 字典编码后：字典本身 + 每行的整数 id（按 28B/整数对象估算）
    enc = raw_nbytes(table) + len(codes) * 28
    return raw, enc, 1 - enc / raw


def bench_filter(store, cities, amounts):
    # 行式：逐行 Python 判断
    t0 = time.perf_counter()
    row_hits = [i for i, c in enumerate(cities) if c == 'beijing']
    t_row = time.perf_counter() - t0

    # 列式：Zone Map 跳块 + 下推
    t0 = time.perf_counter()
    col_hits = store.scan_filter('city', '==', 'beijing')
    t_col = time.perf_counter() - t0

    assert row_hits == col_hits, '列式过滤结果与行式不一致'
    return t_row, t_col, t_row / t_col if t_col else 0


def bench_group(store, cities, amounts, row_ids):
    t0 = time.perf_counter()
    row_acc = {}
    for i in row_ids:
        row_acc[cities[i]] = row_acc.get(cities[i], 0) + amounts[i]
    t_row = time.perf_counter() - t0

    t0 = time.perf_counter()
    col_acc = store.aggregate('city', 'amount', row_ids, 'sum')
    t_col = time.perf_counter() - t0

    assert row_acc == col_acc, '列式聚合结果与行式不一致'
    return t_row, t_col, t_row / t_col if t_col else 0


def main():
    cities, amounts = gen_rows()
    store = ColumnStore({'city': cities, 'amount': amounts}, encode=True)

    raw, enc, save = bench_storage(cities)
    fr, fc, fspeed = bench_filter(store, cities, amounts)
    ids = store.scan_filter('city', '==', 'beijing')
    gr, gc, gspeed = bench_group(store, cities, amounts, ids)

    print('colscan benchmark  N=%d  seed=%d' % (N, SEED))
    print('注：数据按维度聚集落盘（OLAP 常见布局）；对比基准为行式 Python list。')
    print('-' * 58)
    print('存储占用    行式 %d B  ->  字典编码 %d B  节省 %.1f%%' % (raw, enc, save * 100))
    print('过滤耗时    行式 %.4fs ->  列式下推 %.4fs  加速 %.2fx' % (fr, fc, fspeed))
    # bench_group 内部已 assert 行式/列式聚合结果一致，执行到此处即代表一致性成立
    print('聚合正确性  行式/列式结果一致：是（纯 Python 层聚合不做提速主张）')
    print('命中行数    %d' % len(ids))


if __name__ == '__main__':
    main()
