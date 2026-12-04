import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install-native.ps1"

# Stands in for the npm shim: PowerShell scripts swallow a bare `--` token.
FAKE_CLI = """if ($args[1] -eq 'get') { exit 1 }
$args | Set-Content -LiteralPath $env:FAKE_CLI_LOG -Encoding utf8
exit 0
"""


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell"), "Windows PowerShell only")
class InstallNativeScriptTest(unittest.TestCase):
    def test_separator_reaches_powershell_shim(self):
        for client in ("claude", "codex"):
            with self.subTest(client=client), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / f"{client}.ps1").write_text(FAKE_CLI, encoding="utf-8")
                log = Path(tmp) / "args.txt"
                env = dict(
                    os.environ,
                    PATH=tmp + os.pathsep + os.environ["PATH"],
                    FAKE_CLI_LOG=str(log),
                    CLAUDE_CONFIG_DIR=tmp,
                    CODEX_HOME=tmp,
                )

                result = subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                     "-File", str(SCRIPT), "-Client", client],
                    env=env, capture_output=True, text=True, errors="replace",
                )

                self.assertEqual(result.returncode, 0, result.stderr)
                args = log.read_text(encoding="utf-8-sig").splitlines()
                self.assertIn("--", args)
                self.assertEqual(args[args.index("--") + 2:][:3], ["-X", "utf8", "-m"])


if __name__ == "__main__":
    unittest.main()
