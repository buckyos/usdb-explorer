"""Opt-in, network-isolated runtime smoke test of the locally built optional electrs image."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "explorer/usdb-explorer"


@unittest.skipUnless(os.getenv("EXPLORER_BUILD_ELECTRS") == "1", "explicit Docker build required")
class ImageTest(unittest.TestCase):
    def test_install_and_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            state = folder / "isolated"
            config = folder / "esplora.json"
            auth = folder / "auth"
            auth.write_text("test:placeholder")
            auth.chmod(0o600)
            config.write_text(json.dumps(dict(
                mode="light", image="build", url="http://127.0.0.1:3001",
                bitcoin_url="http://127.0.0.1:8332", metrics_url="http://127.0.0.1:4224",
                auth_file=str(auth), cpus=1, memory_gib=1, min_free_gib=1)))
            report = subprocess.run([CLI, "esplora", "install", "--config", config, "--state-dir", state],
                                    stdout=subprocess.PIPE, text=True, check=True, timeout=7500)
            identity = json.loads(report.stdout)
            self.assertEqual(identity["status"], "INSTALLED")
            self.assertRegex(identity["image"], r"^sha256:[a-f0-9]{64}$")
            doc = json.loads((state / "runtime/compose.json").read_text())
            service = doc["services"]["electrs"]
            self.assertEqual(service["image"], identity["image"])
            self.assertIn("--lightmode", service["command"])
            self.assertEqual(service["pull_policy"], "never")
            # Never connect this fixture to a Bitcoin node, even if the image ignores --help.
            service["network_mode"] = "none"
            smoke = folder / "smoke.json"
            for limit, expected in (("1", 0), (str(2**62), 75)):
                service["entrypoint"][2] = limit
                smoke.write_text(json.dumps(doc))
                result = subprocess.run(["docker", "compose", "-f", smoke, "run", "--rm", "--no-deps", "-T",
                                         "electrs", "--help"], text=True, capture_output=True, timeout=150)
                self.assertEqual(result.returncode, expected, result.stderr)
                if expected == 0:
                    self.assertIn("--lightmode", result.stdout)
                    self.assertIn("--jsonrpc-import", result.stdout)
                else:
                    self.assertIn("code=75", result.stderr)
            self.assertEqual(list((state / "index").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
