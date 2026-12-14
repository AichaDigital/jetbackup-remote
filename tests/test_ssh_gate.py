"""Tests for the SSH command gate (server/jetbackup-ssh-gate.sh).

The gate runs as a real subprocess so that a shell re-parse of the command
string cannot hide behind an in-process mock: the stub ``jetbackup5api``
records the argv it actually receives and the stub ``logger`` records every
gate decision instead of touching syslog.
"""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
GATE = REPO_ROOT / "server" / "jetbackup-ssh-gate.sh"
BASH = shutil.which("bash")

API_STUB = """#!/bin/bash
printf '%s\\n' "$@" > "$JETBACKUP_ARGS_FILE"
printf '{"success":1,"data":{}}\\n'
"""

LOGGER_STUB = """#!/bin/bash
printf '%s\\n' "$*" >> "$JETBACKUP_LOG_FILE"
"""


@unittest.skipUnless(BASH, "bash is required to exercise the gate")
class SshGateTest(unittest.TestCase):
    """The gate must accept only the exact shapes the orchestrator sends."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        # `logger` lives in its own directory so a test can hand the gate a
        # PATH that resolves the API binary but not syslog.
        self.logger_bin = self.tmp / "logger-bin"
        self.logger_bin.mkdir()
        for directory, name, body in (
            (self.bin, "jetbackup5api", API_STUB),
            (self.logger_bin, "logger", LOGGER_STUB),
        ):
            stub = directory / name
            stub.write_text(body)
            stub.chmod(0o755)
        self.args_file = self.tmp / "argv"
        self.log_file = self.tmp / "gate.log"
        self.marker = self.tmp / "pwned"

    def tearDown(self):
        self._tmp.cleanup()

    def run_gate(self, command, path_override=None):
        env = os.environ.copy()
        env.update(
            {
                "SSH_ORIGINAL_COMMAND": command,
                "SSH_CLIENT": "203.0.113.9 41234 22",
                "PATH": path_override
                or os.pathsep.join(
                    [str(self.logger_bin), str(self.bin), env.get("PATH", "")]
                ),
                "JETBACKUP_ARGS_FILE": str(self.args_file),
                "JETBACKUP_LOG_FILE": str(self.log_file),
            }
        )
        return subprocess.run(
            [BASH, str(GATE)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def received_argv(self):
        if not self.args_file.exists():
            return None
        return self.args_file.read_text().splitlines()

    def gate_log(self):
        return self.log_file.read_text() if self.log_file.exists() else ""

    def assert_allowed(self, command):
        result = self.run_gate(command)
        self.assertEqual(result.returncode, 0, msg=result.stderr or result.stdout)
        self.assertNotIn("Command not allowed", result.stderr)
        return result

    def assert_denied(self, command):
        result = self.run_gate(command)
        self.assertEqual(result.returncode, 1, msg=result.stderr or result.stdout)
        self.assertIn("Command not allowed", result.stderr)
        self.assertIsNone(self.received_argv(), "the API stub must never run")
        self.assertFalse(self.marker.exists(), "an injected command executed")
        return result

    # --- accepted shapes (what the orchestrator really sends) -------------

    def test_connectivity_probe_is_accepted_and_not_shell_expanded(self):
        result = self.assert_allowed('echo "jetbackup-remote-ok"')
        self.assertEqual(result.stdout, "jetbackup-remote-ok\n")
        self.assertIsNone(self.received_argv())
        self.assertIn("ALLOWED:", self.gate_log())

    def test_api_call_without_params_is_accepted(self):
        self.assert_allowed("jetbackup5api -F listBackupJobs -O json")
        self.assertEqual(
            self.received_argv(),
            ["-F", "listBackupJobs", "-O", "json"],
        )
        self.assertIn("ALLOWED:", self.gate_log())

    def test_connectivity_probe_needs_nothing_from_path(self):
        """The probe answers from the shell itself, not from an `echo` binary."""
        result = self.run_gate('echo "jetbackup-remote-ok"', path_override=str(self.bin))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout, "jetbackup-remote-ok\n")

    def test_decision_does_not_depend_on_logger(self):
        """A host without `logger` on PATH must still deny and still allow."""
        result = self.run_gate(
            "jetbackup5api -F listBackupJobs; id", path_override=str(self.bin)
        )
        self.assertEqual(result.returncode, 1, msg=result.stderr)
        self.assertIn("ERROR: Command not allowed", result.stderr)
        self.assertIsNone(self.received_argv())

        result = self.run_gate(
            "jetbackup5api -F listBackupJobs -O json", path_override=str(self.bin)
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(
            self.received_argv(),
            ["-F", "listBackupJobs", "-O", "json"],
        )

    def test_api_call_with_params_keeps_quoted_value_as_one_argument(self):
        self.assert_allowed(
            'jetbackup5api -F manageBackupJob -D "_id=abc123&action=modify&disabled=0" -O json'
        )
        self.assertEqual(
            self.received_argv(),
            [
                "-F",
                "manageBackupJob",
                "-D",
                "_id=abc123&action=modify&disabled=0",
                "-O",
                "json",
            ],
        )

    def test_action_call_without_json_output_is_accepted(self):
        self.assert_allowed(
            'jetbackup5api -F runBackupJobManually -D "_id=abc123"'
        )
        self.assertEqual(
            self.received_argv(),
            ["-F", "runBackupJobManually", "-D", "_id=abc123"],
        )

    def test_every_whitelisted_function_is_accepted(self):
        functions = [
            "getBackupJob",
            "runBackupJobManually",
            "manageBackupJob",
            "listBackupJobs",
            "manageDestinationState",
            "getDestination",
            "listDestinations",
            "listQueueGroups",
            "getQueueGroup",
            "listQueueItems",
            "stopQueueGroup",
            "clearQueue",
            "listLogs",
            "getLog",
            "listLogItems",
            "getLogItem",
        ]
        for function in functions:
            with self.subTest(function=function):
                self.args_file.unlink(missing_ok=True)
                self.assert_allowed(f"jetbackup5api -F {function} -O json")
                self.assertEqual(
                    self.received_argv(),
                    ["-F", function, "-O", "json"],
                )

    def test_denial_is_logged_with_source_ip(self):
        self.assert_denied("ls /")
        entry = self.gate_log()
        self.assertIn("DENIED:", entry)
        self.assertIn("203.0.113.9", entry)

    # --- rejected shapes --------------------------------------------------

    def test_prefix_with_semicolon_is_denied(self):
        self.assert_denied(f"jetbackup5api -F listBackupJobs; touch {self.marker}")

    def test_command_substitution_in_connectivity_probe_is_denied(self):
        self.assert_denied(f"echo $(touch {self.marker})")
        self.assert_denied("echo $(id -un)")

    def test_backtick_substitution_is_denied(self):
        self.assert_denied(f"echo `touch {self.marker}`")

    def test_chained_command_after_echo_is_denied(self):
        self.assert_denied("echo x; cat /etc/passwd")
        self.assert_denied(f"echo x && touch {self.marker}")
        self.assert_denied(f"echo x | touch {self.marker}")

    def test_newline_injection_is_denied(self):
        self.assert_denied(f"jetbackup5api -F listBackupJobs\ntouch {self.marker}")
        self.assert_denied(f"jetbackup5api -F listBackupJobs\nid")

    def test_unknown_function_is_denied(self):
        self.assert_denied("jetbackup5api -F evilFunction -O json")
        self.assert_denied("jetbackup5api -F listBackupJobs2 -O json")

    def test_arbitrary_command_is_denied(self):
        self.assert_denied("ls /")
        self.assert_denied("id")

    def test_empty_command_is_denied(self):
        result = self.run_gate("")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: No command provided", result.stderr)

    def test_trailing_junk_after_a_valid_call_is_denied(self):
        self.assert_denied("jetbackup5api -F listBackupJobs -O json extra")
        self.assert_denied('echo "jetbackup-remote-ok" extra')
        self.assert_denied("jetbackup5api -F listBackupJobs -O json; id")
        self.assert_denied("jetbackup5api -F listBackupJobs -O json ")

    def test_leading_space_is_denied(self):
        self.assert_denied(" jetbackup5api -F listBackupJobs -O json")

    def test_metacharacters_inside_the_params_value_are_denied(self):
        self.assert_denied(
            f'jetbackup5api -F manageBackupJob -D "_id=x;touch {self.marker}" -O json'
        )
        self.assert_denied(
            'jetbackup5api -F manageBackupJob -D "_id=$(id)" -O json'
        )
        self.assert_denied(
            'jetbackup5api -F manageBackupJob -D "_id=a b" -O json'
        )
        self.assert_denied(
            "jetbackup5api -F manageBackupJob -D _id=abc -O json"
        )

    def test_params_must_be_key_value_pairs(self):
        """A bare dash-prefixed value must not reach the API binary as an option."""
        self.assert_denied('jetbackup5api -F getBackupJob -D "--" -O json')
        self.assert_denied('jetbackup5api -F getBackupJob -D "junk" -O json')
        self.assert_denied('jetbackup5api -F getBackupJob -D "=abc" -O json')
        self.assert_denied('jetbackup5api -F getBackupJob -D "_id=abc&" -O json')
        self.assert_denied('jetbackup5api -F getBackupJob -D "_id=a=b" -O json')


if __name__ == "__main__":
    unittest.main()
