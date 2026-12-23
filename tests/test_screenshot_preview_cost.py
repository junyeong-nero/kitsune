"""Unit checks for scripts/screenshot_preview_cost.py without launching a browser (#802)."""
import struct
import unittest

from scripts import screenshot_preview_cost as bench


class ScreenshotPreviewCostTests(unittest.TestCase):
    def test_png_and_jpeg_dimension_parsing(self):
        png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 1280, 720) + b"\x00" * 5
        self.assertEqual(bench.image_dimensions(png), (1280, 720))
        jpeg = b"\xff\xd8\xff\xc0" + struct.pack(">HBHH", 11, 8, 420, 640) + b"\x00" * 4
        self.assertEqual(bench.image_dimensions(jpeg), (640, 420))
        self.assertEqual(bench.image_dimensions(b"not an image"), (0, 0))

    def test_anthropic_image_token_formula_and_longest_edge_cap(self):
        self.assertEqual(bench.estimate_anthropic_image_tokens(1280, 720), 1229)
        self.assertEqual(bench.estimate_anthropic_image_tokens(640, 420), 359)
        self.assertEqual(bench.estimate_anthropic_image_tokens(96, 64), 9)
        # Images exceeding 1568px on longest edge are scaled down proportionally before /750.
        self.assertEqual(bench.estimate_anthropic_image_tokens(3136, 1568),
                         bench.estimate_anthropic_image_tokens(1568, 784))

    def test_wap204_projection_distinguishes_consecutive_vs_return_to_previous(self):
        rows = bench.wap204_projection(
            full_image_b64=100_000,
            full_image_est_tokens=1200,
            crop_image_b64=40_000,
            crop_image_est_tokens=360,
            unchanged_json_chars=450,
            normal_json_chars=150,
        )
        baseline, zero_consec, two_consec, four_consec, cropped = rows
        self.assertEqual(baseline["images_sent"], 21)
        self.assertEqual(zero_consec["images_omitted"], 0)
        self.assertEqual(zero_consec["saved_est_tokens_pct"], 0.0)
        self.assertEqual(two_consec["images_omitted"], 2)
        self.assertGreater(two_consec["saved_est_tokens_pct"], 0.0)
        self.assertEqual(four_consec["images_omitted"], 4)
        self.assertGreater(four_consec["saved_est_tokens_pct"], two_consec["saved_est_tokens_pct"])
        self.assertGreater(cropped["saved_est_tokens_pct"], four_consec["saved_est_tokens_pct"])


if __name__ == "__main__":
    unittest.main()
