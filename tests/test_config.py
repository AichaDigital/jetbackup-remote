"""Tests for jetbackup_remote.config."""

import json
import os
import tempfile
import unittest

from jetbackup_remote.config import (
    Config, ConfigError, DestinationConfig, NotificationConfig, OrchestratorConfig,
    load_config, validate_config,
)
from jetbackup_remote.models import JobType


def _write_config(data: dict) -> str:
    """Write config dict to a temp file and return its path."""
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    return path


MINIMAL_CONFIG = {
    "servers": {
        "srv1": {"host": "srv1.example.com"}
    },
    "jobs": [
        {"job_id": "abc123", "server": "srv1", "label": "Test Backup"}
    ]
}

FULL_CONFIG = {
    "ssh_key": "/root/.ssh/id_ed25519",
    "servers": {
        "srv1": {"host": "srv1.example.com", "port": 51514, "user": "root"},
        "srv2": {"host": "srv2.example.com", "port": 22, "user": "backup"},
    },
    "jobs": [
        {"job_id": "abc", "server": "srv1", "label": "Accounts", "type": "accounts", "priority": 1},
        {"job_id": "def", "server": "srv1", "label": "Dirs", "type": "directories"},
        {"job_id": "ghi", "server": "srv2", "label": "DB", "type": "database"},
    ],
    "orchestrator": {
        "poll_interval": 60,
        "job_timeout": 7200,
        "lock_file": "/tmp/test.lock",
    },
    "notification": {
        "enabled": True,
        "smtp_host": "mail.example.com",
        "smtp_port": 587,
        "smtp_tls": True,
        "smtp_user": "user@example.com",
        "smtp_password": "secret",
        "from_address": "backup@example.com",
        "to_addresses": ["admin@example.com"],
    },
}


class TestLoadConfig(unittest.TestCase):

    def test_minimal_config(self):
        path = _write_config(MINIMAL_CONFIG)
        try:
            cfg = load_config(path)
            self.assertIn("srv1", cfg.servers)
            self.assertEqual(len(cfg.jobs), 1)
            self.assertEqual(cfg.jobs[0].job_id, "abc123")
            self.assertEqual(cfg.servers["srv1"].port, 51514)
        finally:
            os.unlink(path)

    def test_full_config(self):
        path = _write_config(FULL_CONFIG)
        try:
            cfg = load_config(path)
            self.assertEqual(len(cfg.servers), 2)
            self.assertEqual(len(cfg.jobs), 3)
            self.assertEqual(cfg.ssh_key, "/root/.ssh/id_ed25519")
            self.assertEqual(cfg.orchestrator.poll_interval, 60)
            self.assertEqual(cfg.orchestrator.job_timeout, 7200)
            self.assertTrue(cfg.notification.enabled)
            self.assertEqual(cfg.notification.smtp_port, 587)
        finally:
            os.unlink(path)

    def test_job_types_parsed(self):
        path = _write_config(FULL_CONFIG)
        try:
            cfg = load_config(path)
            types = {j.job_id: j.job_type for j in cfg.jobs}
            self.assertEqual(types["abc"], JobType.ACCOUNTS)
            self.assertEqual(types["def"], JobType.DIRECTORIES)
            self.assertEqual(types["ghi"], JobType.DATABASE)
        finally:
            os.unlink(path)

    def test_job_queue_ordering(self):
        path = _write_config(FULL_CONFIG)
        try:
            cfg = load_config(path)
            queue = cfg.job_queue
            # "abc" has priority=1, should come first
            self.assertEqual(queue[0].job_id, "abc")
        finally:
            os.unlink(path)

    def test_server_defaults(self):
        path = _write_config(MINIMAL_CONFIG)
        try:
            cfg = load_config(path)
            srv = cfg.servers["srv1"]
            self.assertEqual(srv.port, 51514)
            self.assertEqual(srv.user, "root")
            self.assertEqual(srv.ssh_timeout, 30)
        finally:
            os.unlink(path)

    def test_missing_file(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config("/nonexistent/config.json")
        self.assertIn("not found", str(ctx.exception))

    def test_invalid_json(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            f.write("{invalid json}")
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_config(path)
            self.assertIn("Invalid JSON", str(ctx.exception))
        finally:
            os.unlink(path)

    def test_no_servers(self):
        path = _write_config({"servers": {}, "jobs": [{"job_id": "a", "server": "x"}]})
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_config(path)
            self.assertIn("at least one server", str(ctx.exception))
        finally:
            os.unlink(path)

    def test_no_jobs(self):
        path = _write_config({"servers": {"s": {"host": "h"}}, "jobs": []})
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_config(path)
            self.assertIn("at least one job", str(ctx.exception))
        finally:
            os.unlink(path)

    def test_job_references_unknown_server(self):
        data = {
            "servers": {"srv1": {"host": "h"}},
            "jobs": [{"job_id": "a", "server": "nonexistent"}],
        }
        path = _write_config(data)
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_config(path)
            self.assertIn("unknown server", str(ctx.exception))
        finally:
            os.unlink(path)

    def test_server_missing_host(self):
        data = {
            "servers": {"srv1": {"port": 22}},
            "jobs": [{"job_id": "a", "server": "srv1"}],
        }
        path = _write_config(data)
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_config(path)
            self.assertIn("missing required field 'host'", str(ctx.exception))
        finally:
            os.unlink(path)

    def test_job_missing_server_field(self):
        data = {
            "servers": {"srv1": {"host": "h"}},
            "jobs": [{"job_id": "a"}],
        }
        path = _write_config(data)
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_config(path)
            self.assertIn("missing required field 'server'", str(ctx.exception))
        finally:
            os.unlink(path)

    def test_unknown_job_type_defaults_to_other(self):
        data = {
            "servers": {"srv1": {"host": "h"}},
            "jobs": [{"job_id": "a", "server": "srv1", "type": "unknown_type"}],
        }
        path = _write_config(data)
        try:
            cfg = load_config(path)
            self.assertEqual(cfg.jobs[0].job_type, JobType.OTHER)
        finally:
            os.unlink(path)


class TestValidateConfig(unittest.TestCase):

    def test_valid_config_no_warnings(self):
        data = {
            "servers": {
                "srv1": {"host": "srv1.example.com", "destination_id": "dest_abc123"}
            },
            "jobs": [
                {"job_id": "abc123", "server": "srv1", "label": "Test Backup"}
            ]
        }
        path = _write_config(data)
        try:
            cfg = load_config(path)
            warnings = validate_config(cfg)
            self.assertEqual(len(warnings), 0)
        finally:
            os.unlink(path)

    def test_notifications_enabled_no_recipients(self):
        data = dict(MINIMAL_CONFIG)
        data["notification"] = {"enabled": True, "to_addresses": []}
        path = _write_config(data)
        try:
            cfg = load_config(path)
            warnings = validate_config(cfg)
            self.assertTrue(any("to_addresses" in w for w in warnings))
        finally:
            os.unlink(path)

    def test_duplicate_job_ids(self):
        data = {
            "servers": {"srv1": {"host": "h"}},
            "jobs": [
                {"job_id": "dup", "server": "srv1"},
                {"job_id": "dup", "server": "srv1"},
            ],
        }
        path = _write_config(data)
        try:
            cfg = load_config(path)
            warnings = validate_config(cfg)
            self.assertTrue(any("Duplicate" in w for w in warnings))
        finally:
            os.unlink(path)


class TestOrchestratorConfigDefaults(unittest.TestCase):

    def test_defaults(self):
        cfg = OrchestratorConfig()
        self.assertEqual(cfg.poll_interval, 30)
        self.assertEqual(cfg.job_timeout, 28800)
        self.assertEqual(cfg.startup_timeout, 120)
        self.assertEqual(cfg.lock_file, "/tmp/jetbackup-remote.lock")

    def test_notification_defaults(self):
        cfg = NotificationConfig()
        self.assertFalse(cfg.enabled)
        self.assertTrue(cfg.on_failure)
        self.assertTrue(cfg.on_timeout)
        self.assertFalse(cfg.on_complete)


class TestJobTimeoutValidation(unittest.TestCase):

    def test_timeout_exceeds_maximum(self):
        data = dict(MINIMAL_CONFIG)
        data["orchestrator"] = {"job_timeout": 172801}
        path = _write_config(data)
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_config(path)
            self.assertIn("exceeds maximum", str(ctx.exception))
        finally:
            os.unlink(path)

    def test_timeout_below_minimum(self):
        data = dict(MINIMAL_CONFIG)
        data["orchestrator"] = {"job_timeout": 1799}
        path = _write_config(data)
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_config(path)
            self.assertIn("below minimum", str(ctx.exception))
        finally:
            os.unlink(path)

    def test_timeout_at_maximum_boundary(self):
        data = dict(MINIMAL_CONFIG)
        data["orchestrator"] = {"job_timeout": 86400}
        path = _write_config(data)
        try:
            cfg = load_config(path)
            self.assertEqual(cfg.orchestrator.job_timeout, 86400)
        finally:
            os.unlink(path)

    def test_timeout_at_minimum_boundary(self):
        data = dict(MINIMAL_CONFIG)
        data["orchestrator"] = {"job_timeout": 1800}
        path = _write_config(data)
        try:
            cfg = load_config(path)
            self.assertEqual(cfg.orchestrator.job_timeout, 1800)
        finally:
            os.unlink(path)

    def test_low_timeout_warning(self):
        data = dict(MINIMAL_CONFIG)
        data["orchestrator"] = {"job_timeout": 3600}
        path = _write_config(data)
        try:
            cfg = load_config(path)
            warnings = validate_config(cfg)
            self.assertTrue(
                any("less than 2 hours" in w for w in warnings),
                f"Expected low timeout warning, got: {warnings}",
            )
        finally:
            os.unlink(path)


class TestDestinationConfig(unittest.TestCase):

    def test_defaults(self):
        cfg = DestinationConfig()
        self.assertFalse(cfg.force_activate)
        self.assertTrue(cfg.skip_if_disabled)
        self.assertEqual(cfg.alert_days_without_jobs, 3)

    def test_destination_id_parsed(self):
        data = {
            "servers": {
                "srv1": {"host": "h", "destination_id": "dest_abc123"}
            },
            "jobs": [{"job_id": "a", "server": "srv1"}],
        }
        path = _write_config(data)
        try:
            cfg = load_config(path)
            self.assertEqual(cfg.servers["srv1"].destination_id, "dest_abc123")
        finally:
            os.unlink(path)

    def test_destination_id_optional(self):
        path = _write_config(MINIMAL_CONFIG)
        try:
            cfg = load_config(path)
            self.assertIsNone(cfg.servers["srv1"].destination_id)
        finally:
            os.unlink(path)

    def test_destination_config_parsed(self):
        data = dict(MINIMAL_CONFIG)
        data["destination"] = {
            "force_activate": True,
            "skip_if_disabled": False,
            "alert_days_without_jobs": 7,
        }
        path = _write_config(data)
        try:
            cfg = load_config(path)
            self.assertTrue(cfg.destination.force_activate)
            self.assertFalse(cfg.destination.skip_if_disabled)
            self.assertEqual(cfg.destination.alert_days_without_jobs, 7)
        finally:
            os.unlink(path)

    def test_destination_config_defaults(self):
        path = _write_config(MINIMAL_CONFIG)
        try:
            cfg = load_config(path)
            self.assertFalse(cfg.destination.force_activate)
            self.assertTrue(cfg.destination.skip_if_disabled)
        finally:
            os.unlink(path)

    def test_on_partial_default(self):
        cfg = NotificationConfig()
        self.assertTrue(cfg.on_partial)

    def test_warn_missing_destination_id(self):
        path = _write_config(MINIMAL_CONFIG)
        try:
            cfg = load_config(path)
            warnings = validate_config(cfg)
            self.assertTrue(
                any("destination_id" in w for w in warnings),
                f"Expected destination_id warning, got: {warnings}",
            )
        finally:
            os.unlink(path)

    def test_warn_duplicate_destination_id(self):
        data = {
            "servers": {
                "srv1": {"host": "h1", "destination_id": "dest1"},
                "srv2": {"host": "h2", "destination_id": "dest1"},
            },
            "jobs": [
                {"job_id": "a", "server": "srv1"},
                {"job_id": "b", "server": "srv2"},
            ],
        }
        path = _write_config(data)
        try:
            cfg = load_config(path)
            warnings = validate_config(cfg)
            self.assertTrue(
                any("Duplicate destination_id" in w for w in warnings),
                f"Expected duplicate warning, got: {warnings}",
            )
        finally:
            os.unlink(path)


class TestConfigV030(unittest.TestCase):
    """Tests for v0.3.0 config features."""

    def _make_config_dict(self):
        """Minimal valid config dict."""
        return {
            "servers": {
                "srv1": {"host": "test.example.com", "destination_id": "dest1"}
            },
            "jobs": [
                {"job_id": "job1", "server": "srv1", "label": "TestJob", "type": "accounts"}
            ],
            "orchestrator": {"job_timeout": 7200},
        }

    def _write_and_load(self, data):
        """Write config dict to temp file and load it."""
        fd, path = tempfile.mkstemp(suffix=".json")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            return load_config(path)
        finally:
            os.unlink(path)

    def test_loop_config_defaults(self):
        from jetbackup_remote.config import LoopConfig
        lc = LoopConfig()
        self.assertEqual(lc.target_interval, 86400)
        self.assertEqual(lc.min_pause, 3600)

    def test_loop_config_parsed(self):
        data = self._make_config_dict()
        data["loop"] = {"target_interval": 43200, "min_pause": 1800}
        config = self._write_and_load(data)
        self.assertEqual(config.loop.target_interval, 43200)
        self.assertEqual(config.loop.min_pause, 1800)

    def test_loop_min_pause_too_low(self):
        data = self._make_config_dict()
        data["loop"] = {"min_pause": 100}
        with self.assertRaises(ConfigError):
            self._write_and_load(data)

    def test_loop_min_pause_ge_target(self):
        data = self._make_config_dict()
        data["loop"] = {"target_interval": 3600, "min_pause": 3600}
        with self.assertRaises(ConfigError):
            self._write_and_load(data)

    def test_state_file_in_orchestrator(self):
        data = self._make_config_dict()
        data["orchestrator"]["state_file"] = "/tmp/test-state.json"
        config = self._write_and_load(data)
        self.assertEqual(config.orchestrator.state_file, "/tmp/test-state.json")

    def test_per_job_timeout_parsed(self):
        data = self._make_config_dict()
        data["jobs"][0]["timeout"] = 7200
        config = self._write_and_load(data)
        self.assertEqual(config.jobs[0].timeout, 7200)

    def test_per_job_timeout_too_low(self):
        data = self._make_config_dict()
        data["jobs"][0]["timeout"] = 500
        with self.assertRaises(ConfigError):
            self._write_and_load(data)

    def test_per_job_timeout_none_by_default(self):
        data = self._make_config_dict()
        config = self._write_and_load(data)
        self.assertIsNone(config.jobs[0].timeout)

    def test_on_daemon_lifecycle_default_true(self):
        nc = NotificationConfig()
        self.assertTrue(nc.on_daemon_lifecycle)

    def test_on_daemon_lifecycle_parsed(self):
        data = self._make_config_dict()
        data["notification"] = {"on_daemon_lifecycle": False}
        config = self._write_and_load(data)
        self.assertFalse(config.notification.on_daemon_lifecycle)

    def test_from_env_password(self):
        os.environ["TEST_SMTP_PASS"] = "secret123"
        try:
            data = self._make_config_dict()
            data["notification"] = {
                "enabled": True,
                "smtp_password": "FROM_ENV:TEST_SMTP_PASS",
                "to_addresses": ["test@test.com"],
            }
            config = self._write_and_load(data)
            self.assertEqual(config.notification.smtp_password, "secret123")
        finally:
            del os.environ["TEST_SMTP_PASS"]

    def test_from_env_missing_var(self):
        data = self._make_config_dict()
        data["notification"] = {
            "smtp_password": "FROM_ENV:NONEXISTENT_VAR_12345",
        }
        with self.assertRaises(ConfigError):
            self._write_and_load(data)

    def test_max_job_timeout_allows_86400(self):
        data = self._make_config_dict()
        data["orchestrator"]["job_timeout"] = 86400
        config = self._write_and_load(data)
        self.assertEqual(config.orchestrator.job_timeout, 86400)

    def test_max_job_timeout_allows_172800(self):
        data = self._make_config_dict()
        data["orchestrator"]["job_timeout"] = 172800
        config = self._write_and_load(data)
        self.assertEqual(config.orchestrator.job_timeout, 172800)

    def test_max_job_timeout_rejects_above(self):
        data = self._make_config_dict()
        data["orchestrator"]["job_timeout"] = 200000
        with self.assertRaises(ConfigError):
            self._write_and_load(data)



class TestGateCharsetValidation(unittest.TestCase):
    """Config IDs are validated at load time against the SSH gate charset."""

    def _load(self, data):
        path = _write_config(data)
        return load_config(path)

    def test_job_id_with_metacharacter_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load({
                "servers": {"srv1": {"host": "srv1.example.com"}},
                "jobs": [{"job_id": "x&evil=1", "server": "srv1"}],
            })
        self.assertIn("job_id", str(ctx.exception))

    def test_job_id_non_string_rejected_as_config_error(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load({
                "servers": {"srv1": {"host": "srv1.example.com"}},
                "jobs": [{"job_id": 123, "server": "srv1"}],
            })
        self.assertIn("job_id", str(ctx.exception))

    def test_job_id_with_space_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load({
                "servers": {"srv1": {"host": "srv1.example.com"}},
                "jobs": [{"job_id": "job 1", "server": "srv1"}],
            })
        self.assertIn("job_id", str(ctx.exception))

    def test_destination_id_with_metacharacter_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load({
                "servers": {"srv1": {"host": "h", "destination_id": "dest;x"}},
                "jobs": [{"job_id": "a", "server": "srv1"}],
            })
        self.assertIn("destination_id", str(ctx.exception))

    def test_valid_ids_accepted(self):
        cfg = self._load({
            "servers": {"srv1": {"host": "h", "destination_id": "67077f2f-abc-123"}},
            "jobs": [{"job_id": "67077f2f.abc_123", "server": "srv1"}],
        })
        self.assertEqual(cfg.jobs[0].job_id, "67077f2f.abc_123")
        self.assertEqual(cfg.servers["srv1"].destination_id, "67077f2f-abc-123")

    def test_destination_id_still_optional(self):
        cfg = self._load({
            "servers": {"srv1": {"host": "h"}},
            "jobs": [{"job_id": "a", "server": "srv1"}],
        })
        self.assertIsNone(cfg.servers["srv1"].destination_id)


if __name__ == "__main__":
    unittest.main()
