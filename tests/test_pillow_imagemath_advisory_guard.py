"""Guard against introducing Pillow's vulnerable ImageMath execution path.

CVE-2026-137940 has no patched PyPI release as of 2026-12-28. The upstream
fix is merged, but this repository must not call ImageMath until a fixed
release can be resolved and the audit exception removed.
"""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
APPLICATION_DIRS = (
    "backend",
    "frontend",
    "evaluation",
    "ghostcap_v06",
    "examples",
    "tools",
)
FORBIDDEN_MARKER = "Image" + "Math"


class PillowImageMathAdvisoryGuardTests(unittest.TestCase):
    def test_application_source_does_not_reference_pillow_imagemath(self):
        matches = []
        for directory in APPLICATION_DIRS:
            root = ROOT / directory
            if not root.exists():
                continue
            for source in root.rglob("*.py"):
                try:
                    content = source.read_text(encoding="utf-8")
                except (OSError, UnicodeError) as exc:
                    self.fail(f"Could not inspect {source.relative_to(ROOT)}: {exc}")
                if FORBIDDEN_MARKER in content:
                    matches.append(str(source.relative_to(ROOT)))

        self.assertEqual(
            matches,
            [],
            "Do not introduce Pillow ImageMath calls while CVE-2026-137940 "
            "has no patched PyPI release. Reassess "
            "docs/DEPENDENCY_AUDIT_EXCEPTIONS.md before changing this guard.",
        )


if __name__ == "__main__":
    unittest.main()
