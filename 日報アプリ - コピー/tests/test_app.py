import tempfile
import unittest
from pathlib import Path

import app


class DailyBillingFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        app.DATA_ROOT = Path(self.tmp.name)
        app.DB_PATH = app.DATA_ROOT / "test.db"
        app.migrate()
        self.conn = app.connect()

    def tearDown(self):
        self.conn.commit()
        self.conn.close()
        self.tmp.cleanup()

    def test_import_generate_close_and_invoice(self):
        content = "\n".join(
            [
                "client_code,client_name,work_date,slip_no,sku,quantity,operation",
                "ACME,ACME商事,2026-06-01,S-1,SKU-1,3,shipment",
                "ACME,ACME商事,2026-06-01,R-1,SKU-2,2,receipt",
                "ACME,ACME商事,2026-06-01,P-1,SKU-1,5,picking",
            ]
        ).encode("utf-8")

        imported = app.import_wms_file(self.conn, "flow.csv", content)
        self.assertFalse(imported["duplicate"])
        self.assertEqual(imported["import"]["row_count"], 3)
        self.assertEqual(imported["import"]["error_count"], 0)

        reports = app.generate_daily_reports(self.conn, "2026-06-01", "2026-06-01")
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["shipment_count"], 1)
        self.assertEqual(reports[0]["receipt_count"], 1)
        self.assertEqual(reports[0]["picking_count"], 1)

        closed = app.close_daily_report(self.conn, reports[0]["id"])
        self.assertEqual(closed["status"], "closed")

        invoice = app.generate_invoice(self.conn, closed["client_id"], "2026-06")
        self.assertEqual(invoice["period"], "2026-06")
        self.assertGreater(invoice["total_amount"], 0)
        self.assertGreaterEqual(len(invoice["lines"]), 4)

    def test_duplicate_file_is_detected_by_sha256(self):
        content = b"client_code,work_date,slip_no,sku,quantity,operation\nACME,2026-06-01,S-1,SKU-1,1,shipment\n"
        first = app.import_wms_file(self.conn, "same.csv", content)
        second = app.import_wms_file(self.conn, "same.csv", content)
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])

    def test_invalid_row_is_kept_as_error(self):
        content = b"client_code,work_date,slip_no,sku,quantity,operation\nUNKNOWN,2026-06-01,S-1,SKU-1,1,shipment\n"
        imported = app.import_wms_file(self.conn, "bad.csv", content)
        self.assertEqual(imported["import"]["status"], "error")
        error = app.one(self.conn, "SELECT error FROM raw_import_rows WHERE import_id = ?", (imported["import"]["id"],))
        self.assertEqual(error["error"], "荷主が未登録です")


if __name__ == "__main__":
    unittest.main()
