"""colscan 单元测试：编码 / 解码 / Zone Map / 谓词下推 / 聚合。"""
import unittest

from colscan import ColumnStore, dict_encode, dict_decode, rle_encode, rle_decode


class TestEncoding(unittest.TestCase):
    def test_dict_roundtrip(self):
        vals = ['a', 'b', 'a', 'c', 'b', 'a']
        table, codes = dict_encode(vals)
        self.assertEqual(dict_decode(table, codes), vals)
        self.assertEqual(len(table), 3)

    def test_rle_roundtrip(self):
        codes = [0, 0, 0, 1, 1, 2, 2, 2, 2]
        runs = rle_encode(codes)
        self.assertEqual(rle_decode(runs), codes)
        self.assertEqual(runs, [(0, 3), (1, 2), (2, 4)])

    def test_empty_input(self):
        self.assertEqual(rle_encode([]), [])
        self.assertEqual(dict_encode([]), ([], []))


class TestColumnStore(unittest.TestCase):
    def setUp(self):
        self.store = ColumnStore({
            'city': ['bj', 'bj', 'sh', 'sh', 'bj', 'gz'],
            'amount': [10, 20, 30, 40, 50, 60],
        }, encode=True)

    def test_zone_maps(self):
        zones = self.store.columns['city'].zone_maps()
        self.assertTrue(all(lo <= hi for _, _, lo, hi in zones))

    def test_filter_eq(self):
        self.assertEqual(self.store.scan_filter('city', '==', 'bj'), [0, 1, 4])

    def test_filter_range(self):
        self.assertEqual(self.store.scan_filter('amount', '>', 30), [3, 4, 5])
        self.assertEqual(self.store.scan_filter('amount', '<=', 20), [0, 1])

    def test_filter_no_match(self):
        self.assertEqual(self.store.scan_filter('city', '==', 'xx'), [])

    def test_aggregate_sum(self):
        ids = [0, 1, 4]
        self.assertEqual(self.store.aggregate('city', 'amount', ids, 'sum'), {'bj': 80})

    def test_aggregate_count_avg(self):
        ids = [0, 1, 2, 3, 4, 5]
        self.assertEqual(self.store.aggregate('city', 'amount', ids, 'count'), {'bj': 3, 'sh': 2, 'gz': 1})
        avg = self.store.aggregate('city', 'amount', ids, 'avg')
        self.assertAlmostEqual(avg['bj'], 80/3, places=5)
        self.assertEqual(avg['sh'], 35)
        self.assertEqual(avg['gz'], 60)

    def test_encoded_vs_row_consistency(self):
        """编码列与行存结果必须一致（对拍）。"""
        cities = ['bj', 'sh', 'gz'] * 20
        amounts = list(range(60))
        enc = ColumnStore({'city': cities, 'amount': amounts}, encode=True)
        raw = ColumnStore({'city': cities, 'amount': amounts}, encode=False)
        for op, val in [('==', 'bj'), ('>', 30), ('<=', 10)]:
            col_name = 'city' if op == '==' else 'amount'
            self.assertEqual(enc.scan_filter(col_name, op, val), raw.scan_filter(col_name, op, val))


if __name__ == '__main__':
    unittest.main()
