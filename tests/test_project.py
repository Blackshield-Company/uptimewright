import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import helpers  # noqa: E402

from uptimewright import __author__, __version__  # noqa: E402


class ProjectTests(unittest.TestCase):
    def test_version_funding_license_and_changelog(self):
        self.assertEqual(__version__, "1.1.0")
        self.assertEqual(__author__, "synthalorian")
        funding = (helpers.ROOT / ".github" / "FUNDING.yml").read_text(encoding="utf-8")
        self.assertEqual(funding, "github: synthalorian\nko_fi: synthalorian\n")
        pyproject = (helpers.ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('version = "1.1.0"', pyproject)
        self.assertIn('uptimewright = "uptimewright.cli:main"', pyproject)
        self.assertIn("synthalorian", pyproject)
        license_text = (helpers.ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("Copyright (c) 2026 synthalorian", license_text)
        self.assertTrue(license_text.startswith("MIT License"))
        changelog = (helpers.ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("1.0.0", changelog)
        readme = (helpers.ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("carter@blackshield.studio", readme)
        self.assertIn("synthalorian", readme)
        self.assertIn("python3 -m unittest discover -s tests -v", readme)
        makefile = (helpers.ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("python3 -m unittest discover -s tests -v", makefile)
        self.assertRegex(makefile, r"(?m)^test:")
        self.assertRegex(makefile, r"(?m)^dist:")
        for name in (
            "examples/uptimewright.json",
            "examples/uptimewright-run.service",
            "examples/uptimewright-run.timer",
            "examples/uptimewright.cron",
            "examples/uptimewright-run.bat",
        ):
            self.assertTrue((helpers.ROOT / name).is_file(), name)

    def test_package_metadata_has_only_web_links(self):
        # setuptools refuses to build a package whose project.urls has a mailto link.
        pyproject = (helpers.ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertNotIn("mailto:", pyproject)

    def test_cron_instructions_do_not_replace_a_crontab(self):
        readme = (helpers.ROOT / "README.md").read_text(encoding="utf-8")
        for block in readme.split("```bash\n")[1:]:
            for line in block.split("```")[0].splitlines():
                if "crontab" in line:
                    self.assertTrue(line.endswith(" -e"), line)
        cron = (helpers.ROOT / "examples" / "uptimewright.cron").read_text(encoding="utf-8")
        jobs = [line for line in cron.splitlines() if line and not line.startswith("#")]
        self.assertEqual(len(jobs), 1)
        # cron's PATH has no /usr/local/bin, so both commands need their full path.
        self.assertEqual(jobs[0].count("/usr/local/bin/uptimewright "), 2)
        self.assertEqual(jobs[0].count("uptimewright check") + jobs[0].count("uptimewright build"), 2)


if __name__ == "__main__":
    unittest.main()
