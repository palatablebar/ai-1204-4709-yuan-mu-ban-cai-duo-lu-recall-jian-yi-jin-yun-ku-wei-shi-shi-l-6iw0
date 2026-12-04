"""Dedicated unit tests for M1 lumber_parser."""

from __future__ import annotations

import unittest

from timber_lot_recall.lumber_parser.service import LumberParserService


class TestLumberParser(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = LumberParserService()

    def test_colloquial_and_latin_species_resolution(self) -> None:
        parsed = self.parser.parse_query(
            raw_query="新西兰辐射松原木 径级340mm 含水率<=28% 6米 需求50方",
            query_ts="2026-11-15T10:00:00Z",
        )
        self.assertIn("Pinus radiata", parsed.species_latin_candidates)
        self.assertEqual(parsed.preferred_cut_form, "ROUND_LOG")
        self.assertAlmostEqual(parsed.target_diameter_cm or 0.0, 34.0, places=3)
        self.assertAlmostEqual(parsed.target_length_m or 0.0, 6.0, places=3)
        self.assertAlmostEqual(parsed.max_moisture_pct or 0.0, 28.0, places=3)
        self.assertAlmostEqual(parsed.required_volume_m3, 50.0, places=3)

    def test_unit_conversion_meters_inches_feet_and_density(self) -> None:
        parsed = self.parser.parse_query(
            raw_query="北美白橡 FAS 烘干板材 直径0.38m 长度10ft 密度0.755g/cm3 含水率0.11 需求30m3",
            query_ts="2026-11-15T12:30:00+08:00",
        )
        self.assertIn("Quercus alba", parsed.species_latin_candidates)
        self.assertEqual(parsed.preferred_grade, "FAS")
        self.assertTrue(parsed.require_kiln_dried)
        self.assertAlmostEqual(parsed.target_diameter_cm or 0.0, 38.0, places=2)
        self.assertAlmostEqual(parsed.target_length_m or 0.0, 3.048, places=3)
        self.assertAlmostEqual(parsed.target_density_kg_m3 or 0.0, 755.0, places=1)
        self.assertAlmostEqual(parsed.target_moisture_pct or 0.0, 11.0, places=2)
        # +08:00 must lock to canonical UTC timestamp
        self.assertEqual(parsed.query_ts_iso, "2026-11-15T04:30:00Z")

    def test_fullwidth_and_omitted_unit_degraded_warnings(self) -> None:
        parsed = self.parser.parse_query(
            raw_query="欧洲云杉　直径320　含水率：21％　需求9999方",
            query_ts="2026-11-15T10:00:00Z",
        )
        self.assertIn("Picea abies", parsed.species_latin_candidates)
        self.assertAlmostEqual(parsed.target_diameter_cm or 0.0, 32.0, places=2)
        self.assertTrue(parsed.diagnostics.degraded)
        self.assertGreaterEqual(len(parsed.diagnostics.warnings), 2)

    def test_empty_query_produces_degraded_safe_object(self) -> None:
        parsed = self.parser.parse_query(raw_query="   ", query_ts="2026-11-15T10:00:00Z")
        self.assertTrue(parsed.diagnostics.degraded)
        self.assertEqual(parsed.species_latin_candidates, ())
        self.assertEqual(parsed.lexical_tokens, ())
        self.assertEqual(parsed.required_volume_m3, 25.0)

    def test_query_signature_determinism_and_timestamp_sensitivity(self) -> None:
        p1 = self.parser.parse_query("辐射松 径级340mm", "2026-11-15T10:00:00Z", top_k=5)
        p2 = self.parser.parse_query("辐射松   径级340mm", "2026-11-15T10:00:00Z", top_k=5)
        p3 = self.parser.parse_query("辐射松 径级340mm", "2026-11-15T10:00:01Z", top_k=5)
        self.assertEqual(p1.query_signature, p2.query_signature)
        self.assertNotEqual(p1.query_signature, p3.query_signature)

    def test_normalize_lot_record_fields_and_grade_ordinal(self) -> None:
        lot = self.parser.normalize_lot_record(
            {
                "lot_id": "LOT-TEST-01",
                "bay_id": "TC-A04",
                "species_latin": "Quercus alba",
                "species_common": "北美白橡板材",
                "origin_region": "us-oh",
                "cut_form": "sawn_board",
                "grade": "fas",
                "moisture_pct": 10.5,
                "density_kg_m3": 755.0,
                "diameter_cm": 38.0,
                "length_m": 3.05,
                "available_volume_m3": 60.0,
                "unit_price_cny": 5600.0,
                "kiln_dried": 1,
                "bark_free": 1,
                "hall_exposure_slot": 2,
            }
        )
        self.assertEqual(lot.origin_region, "US-OH")
        self.assertEqual(lot.grade, "FAS")
        self.assertEqual(lot.grade_ordinal, 5.0)
        self.assertTrue(lot.kiln_dried)


if __name__ == "__main__":
    unittest.main()
