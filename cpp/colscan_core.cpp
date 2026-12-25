// colscan C++ 核心：保序字典编码 + RLE + Zone Map 跳块 + 谓词下推过滤。
//
// 与 Python 版 (colscan/encoding.py, colscan/store.py) 的机制一致：
//   - 列式存放 + 低基数列字典编码 + RLE 游程压缩；
//   - 每 block_size 行一个数据块，缓存块级 min/max 摘要（Zone Map）；
//   - 等值查询先用 Zone Map 跳掉不可能命中的块，再逐行比对。
//
// 相对 Python 版的内核增量：保序字典编码（order-preserving dictionary）。
// 字典 id 按 key 字典序分配，使整数 id 的 min/max 与原字符串 min/max 等价，
// Zone Map 跳块判断从字符串比较降为整数比较——与 ClickHouse / Doris
// 低基数列字典的常见做法同源。
//
// 编译：g++ -O2 -std=c++17 -o colscan_core cpp/colscan_core.cpp
// 运行：./colscan_core [rows] [seed]
// 输出：构建信息 + 过滤正确性（命中数 / 求和）+ 各阶段耗时（微秒）。
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <random>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

constexpr int kBlockSize = 256;  // 与 Python 版 store.py 一致

struct DictResult {
  std::vector<std::string> table;      // 排序后的字典（保序字典编码）
  std::vector<uint32_t> codes;         // 每行对应的字典 id
};

// 保序字典编码：先收集 distinct 值，排序后按字典序分配 id。
DictResult dict_encode_ordered(const std::vector<std::string>& values) {
  std::vector<std::string> uniq = values;
  std::sort(uniq.begin(), uniq.end());
  uniq.erase(std::unique(uniq.begin(), uniq.end()), uniq.end());
  std::unordered_map<std::string, uint32_t> index;
  index.reserve(uniq.size() * 2);
  for (uint32_t i = 0; i < uniq.size(); ++i) index[uniq[i]] = i;
  std::vector<uint32_t> codes;
  codes.reserve(values.size());
  for (const auto& v : values) codes.push_back(index[v]);
  return {std::move(uniq), std::move(codes)};
}

struct Run { uint32_t value; uint32_t length; };

// RLE 游程编码：连续相同 id 压成 (id, count)。
std::vector<Run> rle_encode(const std::vector<uint32_t>& codes) {
  std::vector<Run> runs;
  for (uint32_t c : codes) {
    if (!runs.empty() && runs.back().value == c) {
      ++runs.back().length;
    } else {
      runs.push_back({c, 1u});
    }
  }
  return runs;
}

struct Zone { uint32_t start; uint32_t end; uint32_t lo; uint32_t hi; };

// Zone Map：每块缓存 id 的 min/max。保序字典下，id 区间等价于字符串区间。
std::vector<Zone> compute_zones(const std::vector<uint32_t>& codes) {
  std::vector<Zone> zones;
  for (uint32_t start = 0; start < codes.size(); start += kBlockSize) {
    uint32_t end = static_cast<uint32_t>(
        std::min<uint64_t>(start + kBlockSize, codes.size()));
    uint32_t lo = codes[start], hi = codes[start];
    for (uint32_t i = start + 1; i < end; ++i) {
      lo = std::min(lo, codes[i]);
      hi = std::max(hi, codes[i]);
    }
    zones.push_back({start, end, lo, hi});
  }
  return zones;
}

// 等值过滤（谓词下推）：Zone Map 跳块 + 候选块逐行比对。
// 返回命中行号列表。行号需与 Python 版 scan_filter 完全一致。
std::vector<uint32_t> scan_eq(const std::vector<Zone>& zones,
                              const std::vector<uint32_t>& codes,
                              uint32_t target) {
  std::vector<uint32_t> hits;
  for (const auto& z : zones) {
    if (target < z.lo || target > z.hi) continue;  // 整数比较跳块
    for (uint32_t i = z.start; i < z.end; ++i) {
      if (codes[i] == target) hits.push_back(i);
    }
  }
  return hits;
}

// 内核边界自测：空输入、单元素、块边界、全同值、全不同值、越界目标。
// 独立入口，不依赖 Python；CI 同时以 ASan/UBSan 编译运行。
int run_self_tests() {
  auto check = [](bool cond, const char* name) {
    if (!cond) {
      printf("SELFTEST_FAIL=%s\n", name);
      return false;
    }
    return true;
  };

  // 1) 空输入
  std::vector<std::string> empty;
  if (!check(dict_encode_ordered(empty).codes.empty(), "empty_dict")) return 1;
  if (!check(rle_encode({}).empty(), "empty_rle")) return 1;
  if (!check(compute_zones({}).empty(), "empty_zones")) return 1;
  if (!check(scan_eq({}, {}, 0).empty(), "empty_scan")) return 1;

  // 2) 全同值 × 块边界（255/256/257 覆盖 kBlockSize 前后）
  for (uint32_t n : {1u, 255u, 256u, 257u, 512u, 513u}) {
    std::vector<std::string> vals(n, "same");
    DictResult d = dict_encode_ordered(vals);
    std::vector<Run> runs = rle_encode(d.codes);
    std::vector<Zone> zones = compute_zones(d.codes);
    std::vector<uint32_t> hits = scan_eq(zones, d.codes, 0);
    if (!check(d.table.size() == 1, "single_dict")) return 1;
    if (!check(runs.size() == 1 && runs[0].length == n, "single_rle")) return 1;
    if (!check(zones.size() == (n + kBlockSize - 1) / kBlockSize, "block_count")) return 1;
    if (!check(hits.size() == n, "single_hits")) return 1;
    for (uint32_t i = 0; i < n; ++i) {
      if (!check(hits[i] == i, "hit_order")) return 1;
    }
  }

  // 3) 全不同值 + 越界目标 id
  {
    std::vector<std::string> vals;
    for (int i = 0; i < 600; ++i) vals.push_back(std::to_string(600 - i));
    DictResult d = dict_encode_ordered(vals);
    std::vector<Zone> zones = compute_zones(d.codes);
    if (!check(d.table.size() == 600, "unique_dict")) return 1;
    if (!check(scan_eq(zones, d.codes, 99999u).empty(), "out_of_range_target")) return 1;
    // 字典按字符串字典序排列，因此只校验命中位置对应的原始值，不假设数字序
    for (uint32_t i = 0; i < 600; ++i) {
      std::vector<uint32_t> hits = scan_eq(zones, d.codes, i);
      if (!check(hits.size() == 1 && vals[hits[0]] == d.table[i], "unique_hit")) return 1;
    }
  }

  printf("SELFTEST=OK groups=3\n");
  return 0;
}

}  // namespace

int main(int argc, char** argv) {
  if (argc > 1 && std::string(argv[1]) == "--self-test") return run_self_tests();
  const uint32_t n = argc > 1 ? static_cast<uint32_t>(std::atoi(argv[1])) : 200000u;
  const uint32_t seed = argc > 2 ? static_cast<uint32_t>(std::atoi(argv[2])) : 42u;
  const char* kCities[] = {"beijing", "shanghai", "guangzhou",
                           "shenzhen", "chengdu", "wuhan"};
  const int kNumCities = 6;

  // 与 Python bench.py 相同的数据布局：按维度聚集落盘，amount 用同参数随机数。
  std::vector<std::string> cities;
  std::vector<int64_t> amounts;
  cities.reserve(n);
  amounts.reserve(n);
  std::mt19937 rng(seed);
  std::uniform_int_distribution<int> dist(1, 1000);
  const uint32_t per = n / kNumCities + 1;
  for (int c = 0; c < kNumCities; ++c) {
    for (uint32_t k = 0; k < per && cities.size() < n; ++k) {
      cities.emplace_back(kCities[c]);
      amounts.push_back(dist(rng));
    }
  }

  auto now_us = [] {
    return std::chrono::duration_cast<std::chrono::microseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
  };

  // 1) 保序字典编码 + RLE
  auto t0 = now_us();
  DictResult d = dict_encode_ordered(cities);
  auto t1 = now_us();
  std::vector<Run> runs = rle_encode(d.codes);
  auto t2 = now_us();

  // 存储口径与 Python 一致：字典 + 每行 4B 整数 id（C++ 紧凑 uint32，无对象头）。
  uint64_t dict_bytes = 0;
  for (const auto& s : d.table) dict_bytes += s.size();
  uint64_t enc_bytes = dict_bytes + static_cast<uint64_t>(d.codes.size()) * 4;
  uint64_t raw_bytes = 0;
  for (const auto& s : cities) raw_bytes += s.size();
  uint64_t rle_bytes = dict_bytes;
  for (const auto& r : runs) rle_bytes += 8;  // (id 4B + len 4B) 每游程

  // 2) Zone Map 构建
  auto t3 = now_us();
  std::vector<Zone> zones = compute_zones(d.codes);
  auto t4 = now_us();

  // 3) 行式朴素扫描（对照）
  auto t5 = now_us();
  uint64_t row_hits = 0, row_sum = 0;
  for (uint32_t i = 0; i < cities.size(); ++i) {
    if (cities[i] == "beijing") { ++row_hits; row_sum += amounts[i]; }
  }
  auto t6 = now_us();

  // 4) 列式：Zone Map 跳块 + 谓词下推（target id 由排序字典二分得到）
  auto t7 = now_us();
  auto it = std::lower_bound(d.table.begin(), d.table.end(), std::string("beijing"));
  uint32_t target = (it == d.table.end() || *it != "beijing")
                        ? std::numeric_limits<uint32_t>::max()
                        : static_cast<uint32_t>(it - d.table.begin());
  std::vector<uint32_t> hits = scan_eq(zones, d.codes, target);
  auto t8 = now_us();
  uint64_t col_sum = 0;
  for (uint32_t i : hits) col_sum += amounts[i];

  // 5) 跳块统计：多少块被 Zone Map 直接裁掉
  uint32_t skipped = 0;
  for (const auto& z : zones) {
    if (target < z.lo || target > z.hi) ++skipped;
  }

  // 正确性：行式与列式结果必须一致（与 Python 对拍用同一组数字）
  printf("rows=%u\n", n);
  printf("dict_size=%zu\n", d.table.size());
  printf("rle_runs=%zu\n", runs.size());
  printf("raw_bytes=%llu\n", static_cast<unsigned long long>(raw_bytes));
  printf("dict_enc_bytes=%llu\n", static_cast<unsigned long long>(enc_bytes));
  printf("dict_rle_bytes=%llu\n", static_cast<unsigned long long>(rle_bytes));
  printf("zones=%zu\n", zones.size());
  printf("zone_skipped=%u\n", skipped);
  printf("row_hits=%llu\n", static_cast<unsigned long long>(row_hits));
  printf("row_sum=%llu\n", static_cast<unsigned long long>(row_sum));
  printf("col_hits=%llu\n", static_cast<unsigned long long>(hits.size()));
  printf("col_sum=%llu\n", static_cast<unsigned long long>(col_sum));
  printf("dict_encode_us=%llu\n", static_cast<unsigned long long>(t1 - t0));
  printf("rle_encode_us=%llu\n", static_cast<unsigned long long>(t2 - t1));
  printf("zone_build_us=%llu\n", static_cast<unsigned long long>(t4 - t3));
  printf("row_filter_us=%llu\n", static_cast<unsigned long long>(t6 - t5));
  printf("col_filter_us=%llu\n", static_cast<unsigned long long>(t8 - t7));
  if (row_hits != hits.size() || row_sum != col_sum) {
    printf("VERIFY=FAIL\n");
    return 1;
  }
  printf("VERIFY=OK\n");
  return 0;
}
