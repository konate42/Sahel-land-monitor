"""Check the new upstream selection without repeating previous pipeline tests."""
import unittest

from sahelgeo.hydrology import upstream_ids


class UpstreamDomain(unittest.TestCase):
    def test_all_tributaries_and_no_downstream_basins(self):
        outlets = {10: 20, 11: 20, 12: 11, 20: 30, 21: 30, 30: 0, 40: 0}
        self.assertEqual(upstream_ids(outlets, [20]), {10, 11, 12, 20})
        self.assertEqual(upstream_ids(outlets, [20, 21]), {10, 11, 12, 20, 21})


if __name__ == '__main__':
    unittest.main()
