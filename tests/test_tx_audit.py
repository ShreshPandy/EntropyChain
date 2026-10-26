import hashlib
import unittest

from scripts.analyze_and_plot import build_tx_audit_rows


class TransactionAuditTests(unittest.TestCase):
    def test_repeated_hash_within_same_block(self):
        tx = b"ec:1:42:payload"
        hashes = [hashlib.sha256(tx).hexdigest()] * 2
        seen = {}

        rows = build_tx_audit_rows(10, [tx, tx], hashes, seen)

        self.assertEqual(rows[0]["seen_before"], 0)
        self.assertEqual(rows[0]["same_block_duplicate"], 0)
        self.assertEqual(rows[1]["seen_before"], 1)
        self.assertEqual(rows[1]["same_block_duplicate"], 1)
        self.assertEqual(rows[1]["first_seen_height"], 10)
        self.assertEqual(rows[1]["first_seen_tx_index"], 1)

    def test_repeated_hash_across_blocks(self):
        tx = b"ec:1:42:payload"
        tx_hash = hashlib.sha256(tx).hexdigest()
        seen = {}

        first = build_tx_audit_rows(10, [tx], [tx_hash], seen)
        second = build_tx_audit_rows(11, [tx], [tx_hash], seen)

        self.assertEqual(first[0]["seen_before"], 0)
        self.assertEqual(second[0]["seen_before"], 1)
        self.assertEqual(second[0]["same_block_duplicate"], 0)
        self.assertEqual(second[0]["first_seen_height"], 10)
        self.assertEqual(second[0]["first_seen_tx_index"], 1)

    def test_seed_and_nonce_decoding(self):
        tx = b"ec:7:123:payload"
        row = build_tx_audit_rows(
            12, [tx], [hashlib.sha256(tx).hexdigest()], {}
        )[0]
        self.assertEqual(row["decoded_seed"], "7")
        self.assertEqual(row["decoded_nonce"], "123")


if __name__ == "__main__":
    unittest.main()
