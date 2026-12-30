"""Regression test for Pillow CVE-2026-137940.

Pillow's upstream fix is temporarily pinned from its signed 13.1.0.dev0
commit for Python 3.11+. Python 3.10 remains on the last supported Pillow
line until upstream publishes a backport or the next release.
"""
import unittest

import PIL
from packaging.version import Version
from PIL import Image, ImageMath


@unittest.skipUnless(
    Version(PIL.__version__) >= Version("13.1.0.dev0"),
    "The upstream fix is pinned only for Python 3.11+ until Pillow publishes a stable release/backport.",
)
class PillowCVE2026137940Tests(unittest.TestCase):
    def test_int32_min_division_and_modulo_by_negative_one(self):
        min_int32 = Image.new("I", (1, 1), -(2**31))
        negative_one = Image.new("I", (1, 1), -1)

        quotient = ImageMath.lambda_eval(
            lambda args: args["M"] / args["N"],
            M=min_int32,
            N=negative_one,
        )
        remainder = ImageMath.lambda_eval(
            lambda args: args["M"] % args["N"],
            M=min_int32,
            N=negative_one,
        )

        self.assertEqual(quotient.getpixel((0, 0)), -(2**31))
        self.assertEqual(remainder.getpixel((0, 0)), 0)


if __name__ == "__main__":
    unittest.main()
