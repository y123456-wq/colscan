# colscan

零依赖的**列式查询引擎原型**，用 Python 标准库实现 OLAP 引擎的三块核心机制：
**列式存储 + 字典编码 / RLE**、**Zone Map 数据跳块**、**谓词下推 + 分组聚合**。

> 定位：教学与原型项目 —— 用最少的代码把列式引擎"为什么快"讲清楚，并可对拍验证。
> 不追求生产级性能，纯 Python 层不主张聚合提速。

## 它解决什么问题

行式存储把一行的所有字段挨着放，查 `WHERE city='beijing'` 要把每行整条读出来再取 city；
列式存储把同一列连续放，配合两块优化：

1. **字典编码 + RLE**：低基数列（城市、状态、类型）只存一份字典，数据列存整数 id，
   连续相同 id 用游程编码 `(值, 次数)` 合并。按维度聚集落盘时压缩尤其明显。
2. **Zone Map 跳块**：每 256 行一个块，缓存块的 `min/max`。查询先用谓词和摘要比对，
   整块不可能命中就直接跳过，只在候选块里逐行过滤 —— 这就是 Data Skipping。

## 目录结构

```
colscan/
  colscan/
    encoding.py   # 字典编码、RLE 编解码、字节估算
    store.py      # Column / ColumnStore、Zone Map、谓词下推、单列/多列分组聚合
    io.py         # CSV 读取、谓词与查询值解析
    __main__.py   # 命令行入口：python -m colscan query ...
  cpp/
    colscan_core.cpp  # C++ 核心：保序字典编码 + RLE + Zone Map 跳块 + 谓词下推
  tests/
    test_colscan.py   # 编码对拍、Zone Map、过滤、聚合
    test_io_cli.py    # CSV IO、多列 group_by 与命令行端到端
    test_cpp_equiv.py # C++ 与 Python 的一致性对拍（CI 上编译运行）
  bench.py         # 可复现 benchmark（固定 seed=42）
  bench_matrix.py  # 4 分布 × 3 规模矩阵，逐格行式/列式对拍
  docs/benchmark-matrix.md  # 矩阵实测结果（由 bench_matrix.py 生成）
  .github/workflows/tests.yml
```

## 快速开始

```python
from colscan import ColumnStore

store = ColumnStore({
    'city':   ['bj', 'bj', 'sh', 'sh', 'bj'],
    'amount': [10,   20,   30,   40,   50],
}, encode=True)

# 谓词下推：Zone Map 先跳块，再逐行过滤
ids = store.scan_filter('city', '==', 'bj')      # [0, 1, 4]

# 分组聚合：sum / count / avg，支持多列分组
store.aggregate('city', 'amount', ids, 'sum')    # {'bj': 80}
store.group_by(['city', 'status'], 'amount', [0,1,2,3,4], 'sum')
```

命令行直接查询 CSV：

```bash
python -m colscan query data.csv \
  --filter "city==bj" --filter "amount>=10" \
  --group city,status --agg sum --value amount --out result.json
```

```bash
python -m unittest discover -s tests -v   # Python 单测（+2 C++ 对拍，需 g++）
python bench.py                           # 单布局 benchmark
python bench_matrix.py                    # 多分布 × 多规模矩阵，生成 docs/benchmark-matrix.md
```

## benchmark 结果

环境：Python 3.13，N = 200,000，固定 seed = 42，数据按维度聚集落盘（OLAP 常见布局），
对比基准为行式 Python `list`。数字来自本地实测，可复现。

| 指标 | 行式 list | colscan | 结论 |
|---|---|---|---|
| 存储占用（city 列） | 11,266,676 B | 5,600,338 B（字典编码） | **节省 50.3%** |
| 过滤耗时（`city='beijing'`） | 0.0053 s | 0.0024 s（Zone Map 跳块） | **加速 2.23x** |
| 分组聚合结果 | 基准 | 逐项对拍一致 | 正确性成立 |

说明：
- 存储口径保守 —— 只算字典编码（字典 + 每行整数 id），未叠加 RLE 的理想压缩。
- 纯 Python 层聚合有函数调用开销，不主张聚合提速；聚合模块的价值在于**与查询下推组合后结果正确**。
- 真实引擎用 C++/Rust + 向量化指令，加速比远高于纯 Python 原型；本项目只演示机制。

### 不同数据分布的边界（矩阵实测）

`docs/benchmark-matrix.md` 给出 4 种分布 × 3 种规模的逐格结果（每格先做行式/列式结果对拍）：

| 分布 | 编码 | Zone Map 跳块 | 过滤表现（N=200,000） |
|---|---|---|---|
| `clustered`（按维度聚集） | 启用，省 50.3% | 651/782（83.2%） | 1.91x |
| `shuffled`（同基数打乱） | 启用，省 50.3% | 0/782（0%） | 0.30x（跳不动 + 查表开销） |
| `low_card`（2 值随机） | 启用，省 44.0% | 0/782（0%） | 0.30x |
| `high_card`（全不同值） | 自动关闭，避免字典膨胀 | 739/782（94.5%） | 7.64x（目标值较小，多数块被裁） |

结论：字典编码省空间与 Zone Map 跳块是两件事，跳块收益依赖数据布局；
高基数列按 `distinct <= length/2` 关闭编码，避免字典反而膨胀。

## 设计权衡

- **是否编码**：仅当列的不同值个数 ≤ 总数一半时编码，避免高基数列（如金额、id）字典膨胀。
- **块大小 256**：块太小 Zone Map 本身开销大，太大跳块粒度粗；256 是原型的折中值。
- **摘要缓存**：Zone Map 构建时算一次并缓存，查询复用，模拟真实引擎把摘要常驻内存。

## C++ 核心：保序字典编码（order-preserving dictionary）

`cpp/colscan_core.cpp` 是同一套机制的 C++ 实现，并做了一个内核级增量 —— **保序字典编码**：
字典 id 按值的字典序分配，使整数 id 的 `min/max` 与原字符串 `min/max` 等价，
**Zone Map 跳块判断从字符串比较降为整数比较**。这与 ClickHouse / Doris 低基数列字典的常见做法同源。

```bash
g++ -O2 -std=c++17 -o colscan_core cpp/colscan_core.cpp
./colscan_core 200000 42      # 与 Python bench 相同的行数与 seed
./colscan_core --self-test    # 空输入 / 块边界 / 全同值 / 全不同值 / 越界目标

# 带内存与未定义行为检查运行边界自测与主路径
g++ -O1 -g -std=c++17 -fsanitize=address,undefined -o colscan_core_asan cpp/colscan_core.cpp
./colscan_core_asan --self-test
```

程序内部先做行式 vs 列式的自校验（命中数与求和必须一致，否则以非零码退出）；
CI 上 `tests/test_cpp_equiv.py` 进一步把 C++ 结果与 Python `ColumnStore` 对拍：
过滤命中行数一致、聚集数据下 Zone Map 确实裁块。两个语言版本机制同源、结果可对拍。

## 测试

覆盖：字典/RLE 编解码往返、空输入、Zone Map 边界、等值/范围过滤、无命中、
sum/count/avg 单列与多列 group_by、CSV IO 与命令行端到端、编码列与行存结果对拍；
外加 C++ 核心与 Python 的一致性对拍。
19 个 Python 测试在 CI 上运行（C++ 对拍测试在无 g++ 的本机自动跳过）；CI 另跑
12 格 benchmark 矩阵对拍、C++ 边界自测与 ASan/UBSan 编译运行，覆盖空输入、块边界与越界目标。

## License

MIT

## 开源与验证

### 本地复现

- `python -m unittest discover -s tests -v`
- `python bench_matrix.py --check`
- `g++ -O2 -std=c++17 -o build/colscan_core cpp/colscan_core.cpp && ./build/colscan_core --self-test`

持续集成配置见本仓库 Actions 页。

### 适用边界

列式查询引擎原型，非生产级数据库。4 分布 × 3 规模对照矩阵显示聚集分布跳块收益明显；乱序、低基数字典编码裁剪块比例为 0%，高基数自动关闭编码以避免字典膨胀。
