"""Contract: rg failure is not a successful MCP search or a no-match."""
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


class RipgrepStatusTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).as_posix()
        source = Path(__file__).resolve().parents[1] / "mcp" / "onec_mcp.py"
        spec = spec_from_file_location("onec_mcp_rg_contract", source)
        self.m = module_from_spec(spec)
        # Import discovery does not inspect the actual user home or layered sources.
        with patch.dict(os.environ, {"ONEC_SRC_DIR": self.root, "ONEC_LAYERS_CONFIG": "", "ONEC_PROFILE": ""}):
            spec.loader.exec_module(self.m)
        for key, value in {
            "RG": "rg", "_ROOTS": [self.root], "_ROOT_TAGS": [(self.root, "[Pilot]")],
            "_ROLE_OF": {self.root: "layer"}, "SCOPES": {"all": ["layer"]},
            "DEFAULT_SCOPE": "all",
        }.items():
            mocked = patch.object(self.m, key, value)
            mocked.start()
            self.addCleanup(mocked.stop)

    def simulate(self, code, stdout="", stderr="", **kwargs):
        result = subprocess.CompletedProcess(["rg"], code, stdout=stdout, stderr=stderr)
        with patch.object(self.m.subprocess, "run", return_value=result):
            return self.m.search_1c("synthetic", **kwargs)

    def test_match_and_no_match_preserve_existing_text(self):
        hit = f"{self.root}/Module.bsl:4:synthetic\n"
        self.assertEqual(self.simulate(0, hit), "[Pilot]/Module.bsl:4:synthetic")
        self.assertEqual(self.simulate(1), "по 'synthetic' ничего не найдено (scope=all).")

    def test_exit2_never_reports_empty_or_partial_as_success(self):
        for stdout in ("", f"{self.root}/Module.bsl:4:synthetic\n"):
            with self.subTest(partial=bool(stdout)):
                message = self.simulate(2, stdout, "/private/secret/path: denied")
                self.assertIn("ripgrep", message)
                self.assertIn("код 2", message)
                self.assertIn("проверь", message.lower())
                self.assertNotIn("ничего не найдено", message)
                self.assertNotIn("Module.bsl", message)
                self.assertNotIn("/private/secret/path", message)

    def test_regex_error_has_action_without_exposing_diagnostics(self):
        message = self.simulate(2, stderr="regex parse error: /private/secret/query")
        self.assertIn("шаблон", message)
        self.assertIn("синтаксис", message)
        self.assertNotIn("/private/secret/query", message)

    def test_other_nonzero_failure_is_visible_even_with_zero_results_requested(self):
        message = self.simulate(-15, stdout="PARTIAL", stderr="hidden", max_results=0)
        self.assertIn("код -15", message)
        self.assertNotIn("PARTIAL", message)
        self.assertNotIn("hidden", message)

    def test_timeout_and_exec_error_never_echo_command_or_path(self):
        events = (
            (subprocess.TimeoutExpired(["rg", "/private/secret/path"], 180), "время"),
            (OSError("/private/secret/path"), "запустить"),
        )
        for error, clue in events:
            with self.subTest(error=type(error).__name__):
                with patch.object(self.m.subprocess, "run", side_effect=error):
                    message = self.m.search_1c("synthetic")
                self.assertIn(clue, message.lower())
                self.assertNotIn("/private/secret/path", message)


if __name__ == "__main__":
    unittest.main()
