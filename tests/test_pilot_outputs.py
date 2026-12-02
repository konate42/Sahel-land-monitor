"""Verify the real pilot evidence included in the project."""
import json
import unittest
from pathlib import Path

import numpy as np
import rasterio

from sahelgeo.annual_raw import requirements
from sahelgeo.historical import MODEL_SHA, model
from sahelgeo.hydrology import upstream_counts
from sahelgeo.recipes import GEE_FEATURES
from sahelgeo.recovery_class1 import has_value

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence"


class PilotEvidence(unittest.TestCase):
    def test_historical_reproduction(self):
        folder = EVIDENCE / "local-v1"
        artifact = model()
        self.assertEqual(len(artifact["trees"]), 200)
        metadata = json.loads((folder / "metadata.json").read_bytes())
        self.assertEqual(metadata["model_artifact_sha256"], MODEL_SHA)
        self.assertEqual(len(metadata["sources"]), 11)
        self.assertFalse(metadata["training_performed_for_analysis"])
        with rasterio.open(folder / "prediction.tif") as raster:
            np.testing.assert_array_equal(raster.read(1), [[3, 5], [5, 3]])
            self.assertEqual(raster.nodata, 0)
            self.assertEqual(list(raster.transform)[:6], metadata["grid"]["transform"])
        stats = json.loads((folder / "statistics.json").read_bytes())
        self.assertAlmostEqual(stats["classified_area_km2"], 1.19727997)
        self.assertTrue((folder / "report.pdf").read_bytes().startswith(b"%PDF"))

    def test_annual_preparation_and_gate(self):
        folder = EVIDENCE / "annual-eleven-2025"
        manifest = json.loads((folder / "manifest.json").read_bytes())
        self.assertFalse(manifest["operational_publication"])
        self.assertEqual(manifest["status"], "blocked_compatibility")
        self.assertFalse(manifest["rf_inference_executed"])
        self.assertFalse((folder / "prediction.tif").exists())
        self.assertTrue(manifest["stack_complete"])
        self.assertEqual(manifest["common_land_cells"], 63)
        daily = sorted(name for name in manifest["source_provenance"] if name.startswith("chirps-v3.0.sat.2025"))
        self.assertEqual(len(daily), 184)
        self.assertTrue(all(manifest["source_provenance"][name]["sha256"] for name in daily))
        self.assertEqual(manifest["source_provenance"][daily[-1]]["bytes"], 12498056)
        compare = manifest["comparison"]
        self.assertEqual(set(compare), {"ndvi", "cumul", "inten", "lulc", "pop", "chep",
                                        "texture", "granulo", "awc", "slope", "flow"})
        native = manifest["comparison_rf_native_grid"]
        for key in ("inten", "texture", "granulo", "awc"):
            self.assertEqual(native[key]["equal_cells"], 64)
        self.assertEqual(native["lulc"]["outside_training_range"], 64)
        self.assertEqual(manifest["source_provenance"]["dem-30m.tif"]["asset"], "MNTpar2_Clip1.tif")
        with rasterio.open(folder / "predictors.tif") as stack:
            self.assertEqual(list(stack.descriptions), GEE_FEATURES)
            self.assertEqual(stack.tags()["rf_compatible"], "unverified")
            np.testing.assert_array_equal(stack.read(masked=True).count(axis=(1, 2)), [63] * 11)
        for key in compare:
            with rasterio.open(folder / f"{key}.tif") as raster:
                self.assertEqual(list(raster.transform)[:6], manifest["grid"]["transform"])
                self.assertEqual(raster.read(1, masked=True).count(), 63)
                self.assertEqual(compare[key]["paired_cells"], 63)

    def test_d8_counts_exclude_the_destination(self):
        terrain = np.tile(np.arange(5.0, 0.0, -1.0), (5, 1))
        result = upstream_counts(terrain)
        np.testing.assert_array_equal(result[2], [0, 0, 1, 2, 3])

    def test_zero_d8_is_complete_after_recovery(self):
        self.assertTrue(has_value({"flow": 0.0}, "flow"))
        self.assertTrue(has_value({"flow": "0.0"}, "flow"))
        self.assertFalse(has_value({"flow": ""}, "flow"))
        self.assertFalse(has_value({}, "flow"))

    def test_required_season_and_real_stack(self):
        folder = EVIDENCE / "niger-rfe-mai-octobre-2025"
        manifest = json.loads((folder / "manifest.json").read_bytes())
        required = requirements(2025)
        self.assertEqual(required["ndvi"], [f"wa25{index}.tif" for index in range(26, 61, 2)])
        self.assertEqual(required["cumul"], required["inten"])
        self.assertEqual(len(required["cumul"]), 184)
        self.assertEqual(required["cumul"][0], "africa_rfe.20250501.tif")
        self.assertEqual(required["cumul"][-1], "africa_rfe.20251031.tif")
        for factor in ("ndvi", "cumul", "inten"):
            record = manifest["factors"][factor]
            self.assertEqual(record["recognized"], required[factor])
            self.assertEqual(record["period"]["start"], "2025-05-01")
            self.assertEqual(record["period"]["end"], "2025-10-31")
            self.assertFalse(record["missing"])
        with rasterio.open(folder / "predictors.tif") as stack:
            self.assertEqual(list(stack.descriptions), GEE_FEATURES)
            self.assertEqual(stack.tags()["ndvi_period"], "may-oct")
            np.testing.assert_array_equal(stack.read(masked=True).count(axis=(1, 2)), [63] * 11)

    def test_d8_fills_a_pit_and_preserves_nodata(self):
        terrain = np.full((5, 5), 4.0)
        terrain[2, 2] = 1
        terrain[0, 0] = np.nan
        result = upstream_counts(terrain)
        self.assertTrue(np.isnan(result[0, 0]))
        self.assertGreater(np.nanmax(result), 0)


if __name__ == "__main__":
    unittest.main()
