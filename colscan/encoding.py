"""列式编码：字典编码 / RLE 游程编码。

列式引擎把同类型数据连续存放，低基数列用「字典编码 + RLE」压缩：
重复值只存一次字典，数据列存字典 id，再用游程编码合并连续相同 id。
"""
from __future__ import annotations


def dict_encode(values):
    """字典编码：返回 (字典, 编码后的整数 id 列表)。

    >>> d, codes = dict_encode(['us', 'cn', 'us'])
    >>> d
    ['us', 'cn']
    >>> codes
    [0, 1, 0]
    """
    table, index = [], {}
    codes = []
    for v in values:
        if v not in index:
            index[v] = len(table)
            table.append(v)
        codes.append(index[v])
    return table, codes


def dict_decode(table, codes):
    return [table[c] for c in codes]


def rle_encode(codes):
    """游程编码：把连续相同 id 压成 (值, 重复次数)。

    >>> rle_encode([0, 0, 1, 1, 1])
    [(0, 2), (1, 3)]
    """
    if not codes:
        return []
    runs = []
    cur, count = codes[0], 1
    for c in codes[1:]:
        if c == cur:
            count += 1
        else:
            runs.append((cur, count))
            cur, count = c, 1
    runs.append((cur, count))
    return runs


def rle_decode(runs):
    out = []
    for value, count in runs:
        out.extend([value] * count)
    return out


def raw_nbytes(values):
    """行存/朴素 Python list 的近似字节数（按每元素指针 + 整数对象估算）。"""
    total = 0
    for v in values:
        if isinstance(v, int):
            total += 28
        elif isinstance(v, str):
            total += 49 + len(v)
        else:
            total += 28
    return total


def encoded_nbytes(table, runs):
    """字典编码 + RLE 后的近似字节数。"""
    return raw_nbytes(table) + len(runs) * 56
