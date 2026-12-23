import unittest
from gate.release import validate, render, SHA, PLACEHOLDER


class ReleaseTests(unittest.TestCase):
    def test_scan_policy(self):
        clean = dict(success=True, has_errors=False, incomplete_coverage=False,
                     files_scanned=1, issues=[], scanner_names=["gguf"],
                     bytes_scanned=491400032, failed_checks=0,
                     file_metadata={"/tmp/model.gguf": {"file_hashes": {"sha256": SHA}}},
                     total_checks=3, passed_checks=3,
                     checks=[dict(name=n, status="passed") for n in
                             ("File Type Validation", "File Integrity Hash", "Jinja2 SSTI Analysis")])
        validate(clean)
        for key in clean:
            with self.subTest(missing=key), self.assertRaises(ValueError):
                validate({k: v for k, v in clean.items() if k != key})
        for change in (dict(issues=["warning"]), dict(files_scanned=0),
                       dict(incomplete_coverage=True), dict(scanner_names=["unknown"]),
                       dict(has_errors=True), dict(file_metadata={}), dict(failed_checks=1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate(clean | change)

    def test_template(self):
        with self.assertRaises(ValueError):
            render("MODEL_SHA256", "approved")
        self.assertEqual(render(PLACEHOLDER + " MODEL_SHA256", "approved"), "approved " + SHA)
