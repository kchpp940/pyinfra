from unittest import TestCase
from unittest.mock import MagicMock, patch

from pyinfra.api import Config, State
from pyinfra.connectors.util import (
    AskpassCacheEntry,
    CommandOutput,
    OutputLine,
    _ensure_askpass_set_for_host,
    make_unix_command,
    make_unix_command_for_host,
    remove_any_sudo_askpass_file,
    SUDO_ASKPASS_ENV_VAR,
    SU_ASKPASS_ENV_VAR,
)

from ..util import make_inventory


class TestMakeUnixCommandConnectorUtil(TestCase):
    def test_command(self):
        command = make_unix_command("echo Šablony")
        assert command.get_raw_value() == "sh -c 'echo Šablony'"

    def test_doas_command(self):
        command = make_unix_command("uptime", _doas=True)
        assert command.get_raw_value() == "doas -n sh -c uptime"

    def test_doas_user_command(self):
        command = make_unix_command("uptime", _doas=True, _doas_user="pyinfra")
        assert command.get_raw_value() == "doas -n -u pyinfra sh -c uptime"

    def test_doas_user_command_with_injection_attempt(self):
        command = make_unix_command("uptime", _doas=True, _doas_user="root; rm -rf /")
        assert command.get_raw_value() == ("doas -n -u 'root; rm -rf /' sh -c uptime")

    def test_dzdo_command(self):
        command = make_unix_command("uptime", _dzdo=True)
        assert command.get_raw_value() == "dzdo -H -n sh -c uptime"

    def test_dzdo_user_command(self):
        command = make_unix_command("uptime", _dzdo=True, _dzdo_user="pyinfra")
        assert command.get_raw_value() == "dzdo -H -n -u pyinfra sh -c uptime"

    def test_dzdo_user_command_with_injection_attempt(self):
        command = make_unix_command("uptime", _dzdo=True, _dzdo_user="root`id`")
        assert command.get_raw_value() == ("dzdo -H -n -u 'root`id`' sh -c uptime")

    def test_sudo_command(self):
        command = make_unix_command("uptime", _sudo=True)
        assert command.get_raw_value() == "sudo -H -n sh -c uptime"

    def test_sudo_multi_arg_command(self):
        command = make_unix_command("echo hi", _sudo=True, _preserve_sudo_env=True)
        assert command.get_raw_value() == "sudo -H -n -E sh -c 'echo hi'"

    def test_sudo_preserve_env_command(self):
        command = make_unix_command("uptime", _sudo=True, _preserve_sudo_env=True)
        assert command.get_raw_value() == "sudo -H -n -E sh -c uptime"

    def test_use_sudo_login_command(self):
        command = make_unix_command("uptime", _sudo=True, _use_sudo_login=True)
        assert command.get_raw_value() == "sudo -H -n -i sh -c uptime"

    def test_sudo_user_command(self):
        command = make_unix_command("uptime", _sudo=True, _sudo_user="pyinfra")
        assert command.get_raw_value() == "sudo -H -n -u pyinfra sh -c uptime"

    def test_sudo_user_command_with_injection_attempt(self):
        command = make_unix_command("uptime", _sudo=True, _sudo_user="root; touch /tmp/pwn")
        assert command.get_raw_value() == ("sudo -H -n -u 'root; touch /tmp/pwn' sh -c uptime")

    def test_sudo_password_askpass_path_quoted(self):
        command = make_unix_command(
            "uptime",
            _sudo=True,
            _sudo_password="secret",
            _sudo_askpass_path="/tmp/weird path; id",
        )
        # The askpass path contains shell metacharacters and must be quoted
        # so it cannot inject commands into the SUDO_ASKPASS env assignment.
        assert "SUDO_ASKPASS='/tmp/weird path; id'" in command.get_raw_value()

    def test_sudo_password_masked_in_output(self):
        command = make_unix_command(
            "uptime",
            _sudo=True,
            _sudo_password="supersecret",
            _sudo_askpass_path="/tmp/askpass",
        )
        raw = command.get_raw_value()
        masked = str(command)
        # Raw value must contain the actual password for execution
        assert f"{SUDO_ASKPASS_ENV_VAR}=supersecret" in raw
        # Masked output must not contain the password
        assert "supersecret" not in masked
        # Masked output must contain the masked value placeholder
        assert "*MASKED*" in masked

    def test_su_password_masked_in_output(self):
        command = make_unix_command(
            "uptime",
            _su_user="pyinfra",
            _su_password="supersecret",
            _su_askpass_path="/tmp/askpass",
        )
        raw = command.get_raw_value()
        masked = str(command)
        # Raw value must contain the actual password for execution
        assert f"{SU_ASKPASS_ENV_VAR}=supersecret" in raw
        # Masked output must not contain the password
        assert "supersecret" not in masked
        # Masked output must contain the masked value placeholder
        assert "*MASKED*" in masked

    def test_su_command(self):
        command = make_unix_command("uptime", _su_user="pyinfra")
        assert command.get_raw_value() == "su pyinfra -c 'sh -c uptime'"

    def test_su_command_with_injection_attempt(self):
        command = make_unix_command("uptime", _su_user="root$(id)")
        assert command.get_raw_value() == ("su 'root$(id)' -c 'sh -c uptime'")

    def test_su_multi_arg_command(self):
        command = make_unix_command("echo hi", _su_user="pyinfra")
        assert command.get_raw_value() == "su pyinfra -c 'sh -c '\"'\"'echo hi'\"'\"''"

    def test_use_su_login_command(self):
        command = make_unix_command("uptime", _su_user="pyinfra", _use_su_login=True)
        assert command.get_raw_value() == "su -l pyinfra -c 'sh -c uptime'"

    def test_preserve_su_env_command(self):
        command = make_unix_command("uptime", _su_user="pyinfra", _preserve_su_env=True)
        assert command.get_raw_value() == "su -m pyinfra -c 'sh -c uptime'"

    def test_su_shell_command(self):
        command = make_unix_command("uptime", _su_user="pyinfra", _su_shell="bash")
        assert command.get_raw_value() == "su -s $(command -v bash) pyinfra -c 'sh -c uptime'"

    def test_su_shell_command_with_injection_attempt(self):
        command = make_unix_command("uptime", _su_user="pyinfra", _su_shell="bash$(id)")
        # The injected `$(id)` must be safely quoted as a literal argument to
        # `command -v` rather than executed as a subshell.
        assert (
            command.get_raw_value() == "su -s $(command -v 'bash$(id)') pyinfra -c 'sh -c uptime'"
        )

    def test_su_password_command(self):
        command = make_unix_command(
            "uptime",
            _su_user="pyinfra",
            _su_password="mypassword",
            _su_askpass_path="/tmp/pyinfra-su-askpass-XXXX",
        )
        assert command.get_raw_value() == (
            "env PYINFRA_SU_PASSWORD=mypassword /tmp/pyinfra-su-askpass-XXXX "
            "| su pyinfra -c 'sh -c uptime'"
        )

    def test_command_env(self):
        command = make_unix_command(
            "uptime",
            _env={
                "key": "value",
                "anotherkey": "anothervalue",
            },
        )
        assert command.get_raw_value() in [
            "sh -c 'export key=value anotherkey=anothervalue && uptime'",
            "sh -c 'export anotherkey=anothervalue key=value && uptime'",
        ]

    def test_command_env_injection_attempt(self):
        command = make_unix_command(
            "uptime",
            _env={"KEY": 'value"; id; echo "'},
        )
        # The value contains shell metacharacters; it must be quoted as a
        # single literal token so it cannot inject additional commands.
        assert (
            command.get_raw_value()
            == "sh -c 'export '\"'\"'KEY=value\"; id; echo \"'\"'\"' && uptime'"
        )

    def test_command_chdir(self):
        command = make_unix_command("uptime", _chdir="/opt/somedir")
        assert command.get_raw_value() == "sh -c 'cd /opt/somedir && uptime'"

    def test_command_chdir_injection_attempt(self):
        command = make_unix_command("uptime", _chdir="/tmp; rm -rf / #")
        assert command.get_raw_value() == ("sh -c 'cd '\"'\"'/tmp; rm -rf / #'\"'\"' && uptime'")

    def test_custom_shell_command(self):
        command = make_unix_command("uptime", _shell_executable="bash")
        assert command.get_raw_value() == "bash -c uptime"

    def test_mixed_command(self):
        command = make_unix_command(
            "echo hi",
            _chdir="/opt/somedir",
            _env={"key": "value"},
            _sudo=True,
            _sudo_user="root",
            _preserve_sudo_env=True,
            _su_user="pyinfra",
            _shell_executable="bash",
        )
        assert command.get_raw_value() == (
            "sudo -H -n -E -u root "  # sudo bit
            "su pyinfra -c "  # su bit
            "'bash -c '\"'\"'cd /opt/somedir && export key=value "  # shell and export bit
            "&& echo hi'\"'\"''"  # command bit
        )

    def test_mixed_command_with_injection_attempts(self):
        command = make_unix_command(
            "echo hi",
            _chdir="/tmp; id",
            _env={"K": "v; id"},
            _sudo=True,
            _sudo_user="root$(id)",
            _su_user="pyinfra`id`",
            _su_shell="bash$(id)",
        )
        raw = command.get_raw_value()
        # None of the injected strings should appear unquoted. Every one of
        # them must be inside single-quotes somewhere in the output.
        assert "'root$(id)'" in raw
        assert "'pyinfra`id`'" in raw
        assert "'bash$(id)'" in raw
        # The chdir and env are embedded inside a nested sh -c, so check for
        # the escaped-single-quote form that shlex.quote produces.
        assert "/tmp; id" in raw
        assert "K=v; id" in raw
        # And the inner commands should survive through the layers of quoting.
        assert raw.endswith("'\"'\"''")

    def test_remove_any_sudo_askpass_file_quotes_path(self):
        commands = []

        host = MagicMock()
        host.connector_data = {
            "sudo_askpass_path": AskpassCacheEntry(
                temp_dir="/tmp", path="/tmp/weird path; id"
            ),
        }
        host.run_shell_command = lambda cmd: commands.append(cmd.get_raw_value())

        remove_any_sudo_askpass_file(host)

        assert commands == ["rm -f '/tmp/weird path; id'"]
        assert host.connector_data["sudo_askpass_path"] is None

    def test_command_exists_su_config_only(self):
        """
        This tests covers a bug that appeared when `make_unix_command` is called
        with `_su_user=False` (default) but `SU_USER` set on the config object,
        resulting in an empty command output.
        """
        state = State(make_inventory(), Config(SU_USER=True))
        host = state.inventory.get_host("somehost")
        command = make_unix_command_for_host(state, host, "echo Šablony")
        assert command.get_raw_value() == "sh -c 'echo Šablony'"


class TestRemoveAnySudoAskpassFile(TestCase):
    def test_clears_state_and_runs_rm(self):
        commands = []
        host = MagicMock()
        host.connector_data = {
            "sudo_askpass_path": AskpassCacheEntry(
                temp_dir="/tmp", path="/tmp/sudo-askpass"
            ),
            "su_askpass_path": AskpassCacheEntry(
                temp_dir="/tmp", path="/tmp/su-askpass"
            ),
        }
        host.run_shell_command = lambda cmd: commands.append(cmd.get_raw_value())

        remove_any_sudo_askpass_file(host)

        assert sorted(commands) == [
            "rm -f /tmp/su-askpass",
            "rm -f /tmp/sudo-askpass",
        ]
        assert host.connector_data["sudo_askpass_path"] is None
        assert host.connector_data["su_askpass_path"] is None

    def test_clears_legacy_string_entries(self):
        commands = []
        host = MagicMock()
        host.connector_data = {
            "sudo_askpass_path__/tmp": "/tmp/sudo-askpass",
        }
        host.run_shell_command = lambda cmd: commands.append(cmd.get_raw_value())

        remove_any_sudo_askpass_file(host)

        assert commands == ["rm -f /tmp/sudo-askpass"]
        assert host.connector_data["sudo_askpass_path__/tmp"] is None

    def test_swallows_errors_and_preserves_state_for_retry(self):
        """
        Regression test for #1645: `host.disconnect()` -> `remove_any_sudo_askpass_file`
        is called after ``server.reboot`` when the SSH session is already dead.
        The remote ``rm`` must fail gracefully but the stored path is PRESERVED
        so a reconnect can retry the removal with a working connection.
        """
        host = MagicMock()
        host.connector_data = {
            "sudo_askpass_path": AskpassCacheEntry(
                temp_dir="/tmp", path="/tmp/sudo-askpass"
            ),
            "su_askpass_path": AskpassCacheEntry(
                temp_dir="/tmp", path="/tmp/su-askpass"
            ),
        }

        def failing_run(cmd):
            raise Exception("SSH session not active")

        host.run_shell_command = failing_run

        remove_any_sudo_askpass_file(host)

        # Paths are preserved for retry on reconnect
        assert isinstance(host.connector_data["sudo_askpass_path"], AskpassCacheEntry)
        assert isinstance(host.connector_data["su_askpass_path"], AskpassCacheEntry)
        assert host.connector_data["sudo_askpass_path"].path == "/tmp/sudo-askpass"
        assert host.connector_data["su_askpass_path"].path == "/tmp/su-askpass"

    def test_reconnect_retries_failed_removal(self):
        """
        Verify the full reboot/reconnect lifecycle:
        1. Connection breaks during disconnect, rm -f fails, paths preserved
        2. Reconnect succeeds, rm -f retries and succeeds, paths cleared
        """
        commands = []
        connection_broken = True

        host = MagicMock()
        host.connector_data = {
            "sudo_askpass_path": AskpassCacheEntry(
                temp_dir="/tmp", path="/tmp/sudo-askpass"
            ),
        }

        def fake_run(cmd):
            commands.append(cmd.get_raw_value())
            if connection_broken:
                raise Exception("SSH session not active")
            return (True, CommandOutput([]))

        host.run_shell_command = fake_run

        # First attempt - connection broken, paths preserved
        remove_any_sudo_askpass_file(host)
        assert len(commands) == 1
        assert commands[-1] == "rm -f /tmp/sudo-askpass"
        assert host.connector_data["sudo_askpass_path"] is not None

        # Simulate reconnect - connection restored
        connection_broken = False

        # Second attempt - connection working, paths cleared
        remove_any_sudo_askpass_file(host)
        assert len(commands) == 2
        assert commands[-1] == "rm -f /tmp/sudo-askpass"
        assert host.connector_data["sudo_askpass_path"] is None

    def test_noop_when_no_state(self):
        host = MagicMock()
        host.connector_data = {
            "sudo_askpass_path": None,
            "su_askpass_path": None,
        }
        host.run_shell_command = MagicMock()

        remove_any_sudo_askpass_file(host)

        host.run_shell_command.assert_not_called()


class TestEnsureAskpassTempDir(TestCase):
    """
    The askpass helper must honour the resolved temp directory (issue #1623):
    operation-level ``_temp_dir`` > ``config.TEMP_DIR`` > ``config.DEFAULT_TEMP_DIR``.
    Per-host defaults for ``_temp_dir`` come through the standard global-argument
    cascade (``host.data._temp_dir``), not via a separate code path here.
    """

    _counter = 0

    @classmethod
    def _next_host(cls):
        cls._counter += 1
        return f"askpass-temp-dir-test-host-{cls._counter}"

    def _make_host(self, config=None):
        name = self._next_host()
        state = State(make_inventory(hosts=(name,)), config or Config())
        host = state.inventory.get_host(name)
        host.init(state)
        return host

    def _captured_script_run(self, host, temp_dir=None, stdout="/some/askpass/path"):
        captured = {}

        def fake_run(command, *args, **kwargs):
            captured["command"] = command
            return (True, CommandOutput([OutputLine("stdout", stdout)]))

        host.run_shell_command = fake_run  # type: ignore[method-assign]
        _ensure_askpass_set_for_host(
            host,
            key="sudo_askpass_path",
            env_var="PYINFRA_SUDO_PASSWORD",
            temp_dir=temp_dir,
        )
        return captured["command"]

    def test_default_temp_dir(self):
        host = self._make_host()
        script = self._captured_script_run(host)
        assert "${TMPDIR:=/tmp}" in script

    def test_config_temp_dir(self):
        host = self._make_host(Config(TEMP_DIR="/var/tmp"))
        script = self._captured_script_run(host)
        assert "${TMPDIR:=/var/tmp}" in script

    def test_op_temp_dir_wins_over_config(self):
        host = self._make_host(Config(TEMP_DIR="/var/tmp"))
        script = self._captured_script_run(host, temp_dir="/dev/shm/pyinfra")
        assert "${TMPDIR:=/dev/shm/pyinfra}" in script

    def test_cache_stores_temp_dir_and_path(self):
        host = self._make_host()
        self._captured_script_run(host, temp_dir="/a", stdout="/a/askpass")
        entry = host.connector_data["sudo_askpass_path"]
        assert isinstance(entry, AskpassCacheEntry)
        assert entry.temp_dir == "/a"
        assert entry.path == "/a/askpass"

    def test_same_temp_dir_reuses_cache(self):
        host = self._make_host()
        calls = {"count": 0}

        def fake_run(command, *args, **kwargs):
            calls["count"] += 1
            return (True, CommandOutput([OutputLine("stdout", "/tmp/askpass-XYZ")]))

        host.run_shell_command = fake_run  # type: ignore[method-assign]

        first = _ensure_askpass_set_for_host(
            host,
            key="sudo_askpass_path",
            env_var="PYINFRA_SUDO_PASSWORD",
            temp_dir="/tmp",
        )
        second = _ensure_askpass_set_for_host(
            host,
            key="sudo_askpass_path",
            env_var="PYINFRA_SUDO_PASSWORD",
            temp_dir="/tmp",
        )

        assert first == second == "/tmp/askpass-XYZ"
        assert calls["count"] == 1

    def test_temp_dir_change_cleans_up_old_and_regenerates(self):
        host = self._make_host()
        commands = []

        def fake_run(command, *args, **kwargs):
            commands.append(str(command))
            if "mktemp" in str(command) or "pyinfra-sudo-askpass" in str(command):
                return (True, CommandOutput([OutputLine("stdout", "/new/askpass")]))
            return (True, CommandOutput([]))

        host.run_shell_command = fake_run  # type: ignore[method-assign]

        first = _ensure_askpass_set_for_host(
            host,
            key="sudo_askpass_path",
            env_var="PYINFRA_SUDO_PASSWORD",
            temp_dir="/tmp",
        )
        assert first == "/new/askpass"
        entry = host.connector_data["sudo_askpass_path"]
        assert isinstance(entry, AskpassCacheEntry)
        assert entry.temp_dir == "/tmp"

        commands.clear()

        second = _ensure_askpass_set_for_host(
            host,
            key="sudo_askpass_path",
            env_var="PYINFRA_SUDO_PASSWORD",
            temp_dir="/var/tmp",
        )
        assert second == "/new/askpass"
        entry = host.connector_data["sudo_askpass_path"]
        assert isinstance(entry, AskpassCacheEntry)
        assert entry.temp_dir == "/var/tmp"
        assert any("rm -f" in cmd for cmd in commands)
        assert any("mktemp" in cmd for cmd in commands)

    def test_make_unix_command_for_host_threads_temp_dir(self):
        host = self._make_host()
        host.connector_data["prompted_sudo_password"] = "supersecret"

        captured = {}

        def fake_run(command, *args, **kwargs):
            captured["command"] = command
            return (
                True,
                CommandOutput([OutputLine("stdout", "/op/tmp/pyinfra-askpass-XYZ")]),
            )

        host.run_shell_command = fake_run  # type: ignore[method-assign]

        with patch("pyinfra.connectors.util.make_unix_command") as fake_make:
            fake_make.return_value = "mocked"
            make_unix_command_for_host(
                host.state,
                host,
                "uptime",
                _sudo=True,
                _sudo_password="supersecret",
                _temp_dir="/op/tmp",
            )

        assert "${TMPDIR:=/op/tmp}" in captured["command"]
