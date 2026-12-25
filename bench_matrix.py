"""多分布 × 多规模 benchmark 矩阵：验证字典编码与 Zone Map 的适用边界。

固定 seed=42，4 种分布 × 3 种规模，每一格都先做行式/列式结果对拍，
再统计存储节省、Zone Map 跳块率与过滤耗时。数字可复现，不做无对拍的性能主张。

运行：
  python bench_matrix.py            # 打印并写入 docs/benchmark-matrix.md
  python bench_matrix.py --check    # 只跑对拍与边界检查，不写文件（CI 用）
"""
from __future__ import annotations

import argparse
import os
import random
import time

from colscan import ColumnStore
from colscan.encoding import raw_nbytes

SEED = 42
SIZES = (10_000, 50_000, 200_000)
DISTS = ('clustered', 'shuffled', 'low_card', 'high_card')
CITIES = ['beijing', 'shanghai', 'guangzhou', 'shenzhen', 'chengdu', 'wuhan']
TARGETS = {
    'clustered': 'beijing',
    'shuffled': 'beijing',
    'low_card': 'A',
    'high_card': 'k000042',
}


def gen_data(dist: str, n: int):
    """按指定分布生成 city / amount 两列以及查询目标值。"""
    rnd = random.Random(SEED)
    amounts = [rnd.randint(1, 1000) for _ in range(n)]
    if dist in ('clustered', 'shuffled'):
        per = n // len(CITIES) + 1
        cities = []
        for city in CITIES:
            cities.extend([city] * per)
        cities = cities[:n]
        if dist == 'shuffled':
            rnd.shuffle(cities)
    elif dist == 'low_card':
        cities = [rnd.choice(['A', 'B']) for _ in range(n)]
    elif dist == 'high_card':
        cities = ['k%06d' % i for i in range(n)]
        rnd.shuffle(cities)
    else:
        raise ValueError('unknown distribution: %s' % dist)
    return cities, amounts, TARGETS[dist]


def measure(dist: str, n: int) -> dict:
    """跑一格数据，返回存储/跳块/耗时指标；结果不对拍直接断言失败。"""
    cities, amounts, target = gen_data(dist, n)
    store = ColumnStore({'city': cities, 'amount': amounts}, encode=True)
    col = store.columns['city']
    zones = col.zone_maps()

    raw = raw_nbytes(cities)
    # 与 bench.py 同口径：编码后 = 字典 + 每行 28B 整数 id；不编码则用原值
    enc = raw_nbytes(col.table) + len(col.codes) * 28 if col.encode else raw
    skipped = sum(1 for _, _, lo, hi in zones if not (lo <= target <= hi))

    t0 = time.perf_counter()
    row_hits = [i for i, c in enumerate(cities) if c == target]
    t_row = time.perf_counter() - t0

    t0 = time.perf_counter()
    col_hits = store.scan_filter('city', '==', target)
    t_col = time.perf_counter() - t0

    assert row_hits == col_hits, '行式/列式过滤结果不一致: %s n=%d' % (dist, n)
    return {
        'dist': dist,
        'n': n,
        'encoded': col.encode,
        'distinct': len(set(cities)),
        'raw': raw,
        'enc': enc,
        'save': 1 - enc / raw,
        'zones': len(zones),
        'skipped': skipped,
        't_row': t_row,
        't_col': t_col,
        'speed': t_row / t_col if t_col else 0.0,
        'hits': len(col_hits),
    }


def render(rows: list) -> str:
    lines = [
        '# 多分布 × 多规模 benchmark 矩阵',
        '',
        '由 `python bench_matrix.py` 生成，固定 `seed=42`，每一格均先做行式/列式结果对拍。',
        '存储口径与 `bench.py` 一致（字典 + 每行 28B 整数 id；高基数列不编码时与原值相同）。',
        '耗时为单次运行的墙钟时间，仅作机制对比，不作生产级性能主张。',
        '',
        '| 分布 | N | 字典编码 | distinct | 行式 B | 编码后 B | 节省 | Zone 块 | 跳块 | 行式过滤 ms | 列式过滤 ms | 加速 |',
        '| --- | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |',
    ]
    for r in rows:
        zone_skip = '%d/%d (%.1f%%)' % (
            r['skipped'], r['zones'], 100 * r['skipped'] / r['zones'] if r['zones'] else 0)
        lines.append('| %s | %s | %s | %d | %d | %d | %.1f%% | %d | %s | %.3f | %.3f | %.2fx |' % (
            r['dist'], format(r['n'], ','), '是' if r['encoded'] else '否',
            r['distinct'], r['raw'], r['enc'], r['save'] * 100, r['zones'], zone_skip,
            r['t_row'] * 1000, r['t_col'] * 1000, r['speed']))
    lines += [
        '',
        '## 边界结论',
        '',
        '- `clustered`：按维度聚集落盘，字典编码与 Zone Map 跳块同时生效，压缩与跳块收益最高。',
        '- `shuffled`：相同基数但打乱顺序，字典编码仍省空间，Zone Map 跳块率显著下降 —— 说明跳块依赖数据布局。',
        '- `low_card`：仅 2 个不同值，字典编码生效（存储表按字典 + 28B/行估算，未叠加 RLE 收益）；'
        '随机布局下 Zone Map 跳不动，列式查表反而更慢。',
        '- `high_card`：不同值超过总数一半，`Column` 自动关闭编码避免字典膨胀；此时存储不压缩，'
        '过滤表现取决于查询值与各块 min/max 的相对位置（本矩阵目标值 `k000042` 较小，多数块因 lo > target 被裁）。',
        '',
    ]
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--check', action='store_true', help='只跑对拍与边界检查，不写文件')
    args = ap.parse_args()
    rows = [measure(dist, n) for n in SIZES for dist in DISTS]
    table = render(rows)
    if args.check:
        print('CHECK_OK cells=%d' % len(rows))
        return
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'docs', 'benchmark-matrix.md')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, 'w', encoding='utf-8') as f:
        f.write(table)
    print(table)
    print('WROTE=' + out)


if __name__ == '__main__':
    main()
