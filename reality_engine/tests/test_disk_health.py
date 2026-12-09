"""disk_health.parse_cdi: CrystalDiskInfo DiskInfo.txt -> ledger rows (laptop agavaibh, Shivam 9 Dec)."""
import unittest

from reality_engine.scripts import disk_health

REPORT = """----------------------------------------------------------------------------
CrystalDiskInfo 9.9.5 (C) 2008-2026 hiyohiyo
----------------------------------------------------------------------------

-- Disk List ---------------------------------------------------------------
 (01) PM9C1b Samsung 512GB : 512.1 GB [0/0/0, nt] - nv

----------------------------------------------------------------------------
 (01) PM9C1b Samsung 512GB
----------------------------------------------------------------------------
           Model : PM9C1b Samsung 512GB
   Serial Number :       S7UJNF0L430912
     Host Writes : 1455 GB
   Health Status : Good (100 %)

-- S.M.A.R.T. --------------------------------------------------------------
ID RawValues(6) Attribute Name
01 000000000000 Critical Warning
02 000000000150 Composite Temperature
03 000000000064 Available Spare
05 000000000000 Percentage Used
07 0000002E922A Data Units Written
0C 00000000009C Power On Hours
0D 000000000012 Unsafe Shutdowns
0E 000000000000 Media and Data Integrity Errors

----------------------------------------------------------------------------
 (02) Some SATA HDD
----------------------------------------------------------------------------
           Model : Some SATA HDD
"""


class ParseCdi(unittest.TestCase):
    def test_nvme_row_hex_units_kelvin(self):
        rows = disk_health.parse_cdi(REPORT)
        self.assertEqual(len(rows), 1)                       # the SATA disk has no NVMe health log
        r = rows[0]
        self.assertEqual(r["model"], "PM9C1b Samsung 512GB")
        self.assertEqual(r["wear_pct"], 0)
        self.assertEqual(r["tb_written"], 1.563)             # 0x2E922A x 512,000 bytes = 1.5627 TB
        self.assertEqual(r["temp_c"], 63)                    # 0x150 = 336 K
        self.assertEqual((r["spare_pct"], r["power_on_hours"], r["unsafe_shutdowns"], r["media_errors"]), (100, 156, 18, 0))
        self.assertEqual(r["rated_tbw"], 300)                # Shivam 9 Dec: assume 300 TB
        self.assertEqual(r["serial_tail"], "0912")


if __name__ == "__main__":
    unittest.main()
