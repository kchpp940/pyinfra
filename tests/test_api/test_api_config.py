from unittest import TestCase
from unittest.mock import MagicMock, patch

from pyinfra.api import Config, ConfigResolver, ConfigSource, SourceRegistry
from pyinfra.api.exceptions import PyinfraError


class TestStateApi(TestCase):
    def test_require_pyinfra_requirement_ok(self):
        with patch("pyinfra.api.config.__version__", "100"):
            Config(REQUIRE_PYINFRA_VERSION=">=100")

    def test_require_pyinfra_requirement_too_low(self):
        with self.assertRaises(PyinfraError) as context:
            with patch("pyinfra.api.config.__version__", "99"):
                Config(REQUIRE_PYINFRA_VERSION=">=100")

        assert context.exception.args[0] == (
            "pyinfra version requirement not met (requires >=100, running 99)"
        )


class TestConfigSourceTracking(TestCase):
    def test_config_source_after_copy(self):
        config = Config(PARALLEL=10)
        config._registry.set_active_source(ConfigSource.CONFIG_FILE, "test_config.py")
        config.SUDO = True
        config._registry.reset_active_source()

        original_sudo_source = config.get_source("SUDO")

        copied = config.copy()

        assert copied.SUDO is True
        assert copied.PARALLEL == 10

        copied_sudo_source = copied.get_source("SUDO")
        copied_parallel_source = copied.get_source("PARALLEL")

        assert copied_sudo_source is not None
        assert copied_sudo_source.source == ConfigSource.CONFIG_FILE
        assert copied_sudo_source.detail == "test_config.py"

        assert copied_parallel_source is not None
        assert copied_parallel_source.source == ConfigSource.FRAMEWORK_DEFAULT

        assert original_sudo_source is not None
        assert original_sudo_source.source == copied_sudo_source.source
        assert original_sudo_source.detail == copied_sudo_source.detail

    def test_config_source_after_lock_reset(self):
        config = Config()

        config._registry.set_active_source(ConfigSource.CONFIG_FILE, "test_config.py")
        config.SUDO = True
        config._registry.reset_active_source()

        assert config.get_source("SUDO") is not None
        assert config.get_source("SUDO").source == ConfigSource.CONFIG_FILE

        config.lock_current_state()

        config._registry.set_active_source(ConfigSource.CLI_ARG, "--no-sudo")
        config.SUDO = False
        config._registry.reset_active_source()

        assert config.SUDO is False
        assert config.get_source("SUDO").source == ConfigSource.CLI_ARG

        config.reset_locked_state()

        assert config.SUDO is True
        assert config.get_source("SUDO").source == ConfigSource.CONFIG_FILE
        assert config.get_source("SUDO").detail == "test_config.py"

    def test_config_copy_independent_sources(self):
        original = Config()
        original._registry.set_active_source(ConfigSource.CONFIG_FILE, "original.py")
        original.SUDO = True
        original._registry.reset_active_source()

        copied = original.copy()

        copied._registry.set_active_source(ConfigSource.CLI_ARG, "--no-sudo")
        copied.SUDO = False
        copied._registry.reset_active_source()

        assert original.SUDO is True
        assert original.get_source("SUDO").source == ConfigSource.CONFIG_FILE

        assert copied.SUDO is False
        assert copied.get_source("SUDO").source == ConfigSource.CLI_ARG

    def test_source_registry_deep_copy(self):
        registry = SourceRegistry()
        registry.record("TEST", "value1", ConfigSource.FRAMEWORK_DEFAULT)

        snapshot = registry.snapshot()
        snapshot["TEST"][0].detail = "modified"

        current = registry.get_current("TEST")
        assert current is not None
        assert current.detail == ""

        restored = snapshot["TEST"][0]
        assert restored.detail == "modified"

    def test_overridden_sources_sorted_by_priority(self):
        config = Config()

        config._registry.set_active_source(ConfigSource.CONFIG_FILE, "config.py")
        config.SUDO = True
        config._registry.reset_active_source()

        config._registry.set_active_source(ConfigSource.ENV_VAR, "PYINFRA_SUDO")
        config.SUDO = False
        config._registry.reset_active_source()

        config._registry.set_active_source(ConfigSource.CLI_ARG, "--sudo")
        config.SUDO = True
        config._registry.reset_active_source()

        overridden = config._registry.get_overridden("SUDO")

        assert len(overridden) == 3

        priorities = [_SOURCE_PRIORITY[e.source] for e in overridden]
        assert priorities == sorted(priorities)

    def test_debug_output_order_matches_priority(self):
        config = Config()

        config._registry.set_active_source(ConfigSource.CONFIG_FILE, "config.py")
        config.SUDO = True
        config._registry.reset_active_source()

        config._registry.set_active_source(ConfigSource.ENV_VAR, "PYINFRA_SUDO")
        config.SUDO = False
        config._registry.reset_active_source()

        config._registry.set_active_source(ConfigSource.CLI_ARG, "--sudo")
        config.SUDO = True
        config._registry.reset_active_source()

        resolver = ConfigResolver(config)
        mock_logger = MagicMock()
        resolver.print_debug_summary(mock_logger)

        all_output = "\n".join(str(call[0][0]) for call in mock_logger.debug.call_args_list)

        assert "SUDO" in all_output
        assert "from:" in all_output
        assert "command line (--sudo)" in all_output
        assert "overridden:" in all_output

        sudo_line = None
        for call in mock_logger.debug.call_args_list:
            line = str(call[0][0])
            if "SUDO = " in line and "from: command line" in line:
                sudo_line = line
                break

        assert sudo_line is not None
        assert "overridden:" in sudo_line

        overridden_part = sudo_line.split("overridden:")[1]

        config_file_pos = overridden_part.find("config file")
        env_var_pos = overridden_part.find("environment variable")
        framework_pos = overridden_part.find("framework default")

        assert framework_pos < config_file_pos < env_var_pos


_SOURCE_PRIORITY = {
    ConfigSource.FRAMEWORK_DEFAULT: 0,
    ConfigSource.DEPLOY_CODE: 1,
    ConfigSource.CONFIG_FILE: 2,
    ConfigSource.ENV_VAR: 3,
    ConfigSource.CLI_ARG: 4,
}
