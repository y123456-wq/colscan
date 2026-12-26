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
        return self.group_by([group_col], value_col, row_ids, agg)

    def group_by(self, group_cols, value_col, row_ids, agg='sum'):
        """多列分组聚合：分组键为整数 id 元组，末次统一还原字典值。

        单列分组时键直接返回标量；多列分组时用 '|' 拼接可读标签。
        >>> s = ColumnStore({'a': ['x','x','y'], 'b': ['p','q','p'], 'v': [1,2,3]}, encode=False)
        >>> s.group_by(['a','b'], 'v', [0,1,2], 'sum') == {'x|p': 1, 'x|q': 2, 'y|p': 3}
        True
        """
        if not group_cols:
            raise ValueError('group_cols must not be empty')
        if agg not in ('sum', 'count', 'avg'):
            raise ValueError('unsupported agg: %s' % agg)
        cols = [self.columns[c] for c in group_cols]
        v = self.columns[value_col]
        seqs = [(c.codes if c.encode else c.values) for c in cols]
        raw_v = [v.table[c] for c in v.codes] if v.encode else v.values
        acc = {}
        for i in row_ids:
            key = tuple(seq[i] for seq in seqs)
            if key not in acc:
                acc[key] = [0.0, 0]
            acc[key][0] += raw_v[i]
            acc[key][1] += 1
        decoded = {}
        for key, (total, cnt) in acc.items():
            labels = tuple(c.table[key[p]] if c.encode else key[p] for p, c in enumerate(cols))
            label = labels[0] if len(labels) == 1 else '|'.join(str(x) for x in labels)
            if agg == 'sum':
                decoded[label] = round(total, 6)
            elif agg == 'count':
                decoded[label] = cnt
            else:
                decoded[label] = round(total / cnt, 6)
        return decoded
