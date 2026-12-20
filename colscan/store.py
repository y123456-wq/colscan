"""列式存储：ColumnStore 按列组织数据，支持 Zone Map 跳块与谓词下推。

对标 OLAP 引擎（Doris / ClickHouse）的列式存储与 Data Skipping：
- 每列单独连续存放，低基数列走字典编码 + RLE；
- 每个数据块维护 min/max 摘要（Zone Map），查询时先跳掉不可能命中的块；
- 只把命中块的列读入内存做过滤，减少 IO 与反序列化开销。
"""
from __future__ import annotations

from .encoding import dict_encode, dict_decode, rle_encode, rle_decode


class Column:
    """一列：原始值 + 可选字典编码 + 分片 Zone Map。

    Zone Map 在构建时算一次并缓存，查询时直接复用（真实引擎把摘要常驻内存）。
    """

    def __init__(self, name, values, block_size=256, encode=True):
        self.name = name
        self.block_size = block_size
        self.length = len(values)
        distinct = len(set(values))
        # 低基数（不同值 <= 一半）才编码，避免高基数列字典膨胀
        self.encode = encode and distinct <= max(1, self.length // 2)
        if self.encode:
            self.table, codes = dict_encode(values)
            self.runs = rle_encode(codes)
            self.codes = rle_decode(self.runs)
        else:
            self.table = None
            self.runs = None
            self.values = list(values)
        self._zones = self._compute_zones()

    def value_at(self, i):
        if self.encode:
            return self.table[self.codes[i]]
        return self.values[i]

    def _compute_zones(self):
        """计算每个块的 (start, end, min, max)。"""
        seq = self.codes if self.encode else self.values
        lookup = (lambda c: self.table[c]) if self.encode else (lambda c: c)
        out = []
        for start in range(0, self.length, self.block_size):
            chunk = seq[start:start + self.block_size]
            if not chunk:
                continue
            vals = [lookup(c) for c in chunk]
            out.append((start, start + len(chunk), min(vals), max(vals)))
        return out

    def zone_maps(self):
        """返回缓存的 Zone Map。"""
        return self._zones


class ColumnStore:
    """一组等长的列，构成一张列式表。"""

    def __init__(self, columns, encode=True):
        self.columns = {
            name: Column(name, vals, encode=encode)
            for name, vals in columns.items()
        }
        self.length = len(next(iter(columns.values())))

    def scan_filter(self, name, op, value):
        """谓词下推：Zone Map 跳过不可能命中的块，再逐行比对，返回命中行号。

        >>> s = ColumnStore({'city': ['us','us','cn','cn','us'], 'n': [1,2,3,4,5]}, encode=False)
        >>> s.scan_filter('city', '==', 'us')
        [0, 1, 4]
        """
        col = self.columns[name]
        blocks = col.zone_maps()
        survivors = []
        for start, end, lo, hi in blocks:
            # 用块摘要判断该块是否可能命中
            if op == '==' and not (lo <= value <= hi):
                continue
            if op == '>' and hi <= value:
                continue
            if op == '>=' and hi < value:
                continue
            if op == '<' and lo >= value:
                continue
            if op == '<=' and lo > value:
                continue
            for i in range(start, end):
                v = col.value_at(i)
                if (op == '==' and v == value) or (op == '>' and v > value) or \
                   (op == '>=' and v >= value) or (op == '<' and v < value) or \
                   (op == '<=' and v <= value):
                    survivors.append(i)
        return survivors

    def aggregate(self, group_col, value_col, row_ids, agg='sum'):
        """向量化聚合：按 group_col 分组，对 value_col 求和 / 计数 / 均值。

        对编码列直接遍历整数 id 数组（避免逐行字符串查表），末次还原字典值。
        >>> s = ColumnStore({'g': ['a','a','b'], 'v': [1,2,3]}, encode=False)
        >>> s.aggregate('g', 'v', [0,1,2], 'sum') == {'a': 3, 'b': 3}
        True
        """
        g, v = self.columns[group_col], self.columns[value_col]
        # 取紧凑数组：编码列用整数 id，数值列用原值列表
        gseq = g.codes if g.encode else g.values
        # 度量列始终用原始值（金额等高基数列不编码；编码列也还原原值再聚合）
        if v.encode:
            raw_v = [v.table[c] for c in v.codes]
        else:
            raw_v = v.values
        acc = {}
        for i in row_ids:
            key = gseq[i]
            val = raw_v[i]
            if key not in acc:
                acc[key] = [0.0, 0]
            acc[key][0] += val
            acc[key][1] += 1
        lookup = (lambda k: g.table[k]) if g.encode else (lambda k: k)
        if agg == 'sum':
            return {lookup(k): round(x[0], 6) for k, x in acc.items()}
        if agg == 'count':
            return {lookup(k): x[1] for k, x in acc.items()}
        if agg == 'avg':
            return {lookup(k): round(x[0] / x[1], 6) for k, x in acc.items()}
        raise ValueError('unsupported agg: %s' % agg)
