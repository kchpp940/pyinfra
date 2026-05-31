try:
    import importlib_metadata
except ImportError:
    import importlib.metadata as importlib_metadata  # type: ignore[no-redef]

from enum import Enum
from os import environ, path
from collections.abc import Iterable, Sequence

from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version
from typing_extensions import override

from pyinfra import __version__, state

from .exceptions import PyinfraError


class ConfigSource(str, Enum):
    FRAMEWORK_DEFAULT = "framework_default"
    DEPLOY_CODE = "deploy_code"
    CONFIG_FILE = "config_file"
    ENV_VAR = "env_var"
    CLI_ARG = "cli_arg"

    @override
    def __str__(self) -> str:
        return _SOURCE_DISPLAY[self]


_SOURCE_PRIORITY: dict[ConfigSource, int] = {
    ConfigSource.FRAMEWORK_DEFAULT: 0,
    ConfigSource.DEPLOY_CODE: 1,
    ConfigSource.CONFIG_FILE: 2,
    ConfigSource.ENV_VAR: 3,
    ConfigSource.CLI_ARG: 4,
}

_SOURCE_DISPLAY: dict[ConfigSource, str] = {
    ConfigSource.FRAMEWORK_DEFAULT: "framework default",
    ConfigSource.DEPLOY_CODE: "deploy file",
    ConfigSource.CONFIG_FILE: "config file",
    ConfigSource.ENV_VAR: "environment variable",
    ConfigSource.CLI_ARG: "command line",
}


class _SourceEntry:
    __slots__ = ("value", "source", "detail")

    def __init__(self, value: object, source: ConfigSource, detail: str = ""):
        self.value = value
        self.source = source
        self.detail = detail

    def copy(self) -> "_SourceEntry":
        return _SourceEntry(self.value, self.source, self.detail)

    @override
    def __repr__(self) -> str:
        display = _SOURCE_DISPLAY.get(self.source, str(self.source))
        if self.detail:
            return f"{display} ({self.detail})"
        return display


class SourceRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, list[_SourceEntry]] = {}
        self._active_source: ConfigSource = ConfigSource.FRAMEWORK_DEFAULT
        self._active_detail: str = ""

    def record(self, key: str, value: object, source: ConfigSource | None = None, detail: str = "") -> None:
        src = source or self._active_source
        det = detail or self._active_detail
        entry = _SourceEntry(value, src, det)

        if key not in self._entries:
            self._entries[key] = [entry]
            return

        stack = self._entries[key]
        top = stack[-1]
        incoming_priority = _SOURCE_PRIORITY.get(src, 0)
        current_priority = _SOURCE_PRIORITY.get(top.source, 0)

        if incoming_priority >= current_priority:
            stack.append(entry)
        else:
            stack.insert(len(stack) - 1, entry)

    def get_current(self, key: str) -> _SourceEntry | None:
        stack = self._entries.get(key)
        if stack:
            return stack[-1]
        return None

    def get_overridden(self, key: str) -> list[_SourceEntry]:
        stack = self._entries.get(key, [])
        if len(stack) <= 1:
            return []
        return sorted(stack[:-1], key=lambda e: _SOURCE_PRIORITY.get(e.source, 0))

    def get_all_keys(self) -> set[str]:
        return set(self._entries.keys())

    def set_active_source(self, source: ConfigSource, detail: str = "") -> None:
        self._active_source = source
        self._active_detail = detail

    def reset_active_source(self) -> None:
        self._active_source = ConfigSource.FRAMEWORK_DEFAULT
        self._active_detail = ""

    def snapshot(self) -> dict[str, list[_SourceEntry]]:
        return {key: [e.copy() for e in entries] for key, entries in self._entries.items()}

    def restore(self, snapshot: dict[str, list[_SourceEntry]]) -> None:
        self._entries = {key: [e.copy() for e in entries] for key, entries in snapshot.items()}


class ConfigSourceInfo:
    __slots__ = ("source", "detail")

    def __init__(self, source: ConfigSource, detail: str = ""):
        self.source = source
        self.detail = detail

    @override
    def __repr__(self) -> str:
        display = _SOURCE_DISPLAY.get(self.source, str(self.source))
        if self.detail:
            return f"{display} ({self.detail})"
        return display


class ConfigDefaults:
    # % of hosts which have to fail for all operations to stop
    FAIL_PERCENT: int | None = None
    # Seconds to timeout SSH connections
    CONNECT_TIMEOUT: int = 10
    # Temporary directory (on the remote side) to use for caching any files/downloads, the default
    # None value first tries to load the hosts' temporary directory configured via "TMPDIR" env
    # variable, falling back to DEFAULT_TEMP_DIR if not set.
    TEMP_DIR: str | None = None
    DEFAULT_TEMP_DIR: str = "/tmp"
    # Gevent pool size (defaults to #of target hosts)
    PARALLEL: int = 0
    # Specify the required pyinfra version (using PEP 440 setuptools specifier)
    REQUIRE_PYINFRA_VERSION: str | None = None
    # Specify any required packages (either using PEP 440 or a requirements file)
    # Note: this can also include pyinfra potentially replacing REQUIRE_PYINFRA_VERSION
    REQUIRE_PACKAGES: str | None = None
    # All these can be overridden inside individual operation calls:
    # Switch to this user (from ssh_user) using su before executing operations
    SU_USER: str | None = None
    USE_SU_LOGIN: bool = False
    SU_SHELL: bool = False
    PRESERVE_SU_ENV: bool = False
    SU_PASSWORD: str | None = None
    # Use sudo and optional user
    SUDO: bool = False
    SUDO_USER: str | None = None
    PRESERVE_SUDO_ENV: bool = False
    USE_SUDO_LOGIN: bool = False
    SUDO_PASSWORD: str | None = None
    # Use doas and optional user
    DOAS: bool = False
    DOAS_USER: str | None = None
    # Use dzdo and optional user
    DZDO: bool = False
    DZDO_USER: str | None = None
    # Only show errors but don't count as failure
    IGNORE_ERRORS: bool = False
    # Shell to use to execute commands
    SHELL: str = "sh"
    # Whether to display full diffs for files
    DIFF: bool = False
    # Number of times to retry failed operations
    RETRY: int = 0
    # Delay in seconds between retry attempts
    RETRY_DELAY: int = 5
    # List of environment variable names to inherit from the local process environment.
    # These are passed to every shell command, with lower priority than config.ENV.
    INHERIT_ENV: Sequence[str] = ()
    # Auto-approve all operations without prompting (used by CLI --yes flag)
    YES: bool = False


config_defaults = {key: value for key, value in ConfigDefaults.__dict__.items() if key.isupper()}


def check_pyinfra_version(version: str):
    if not version:
        return
    running_version = Version(__version__)
    required_versions = SpecifierSet(version)

    if running_version not in required_versions:
        raise PyinfraError(
            f"pyinfra version requirement not met (requires {version}, running {__version__})"
        )


def _check_requirements(requirements: Iterable[str]) -> set[Requirement]:
    """
    Check whether each of the given requirements and all their dependencies are
    installed.

    Or more precisely, this checks that each of the given *requirements* is
    satisfied by some installed *distribution package*, and so on recursively
    for each of the dependencies of those distribution packages. The terminology
    here is as follows:

    * A *distribution package* is essentially a thing that can be installed with
      ``pip``, from an sdist or wheel or Git repo or so on.
    * A *requirement* is the expectation that a distribution package satisfying
      some constraint is installed.
    * A *dependency* is a requirement specified by a distribution package (as
      opposed to the requirements passed in to this function).

    So what this function does is start from the given requirements, for each
    one check that it is satisfied by some installed distribution package, and
    if so recursively perform the same check on all the dependencies of that
    distribution package. In short, it's traversing the graph of package
    requirements. It stops whenever it finds a requirement that is not satisfied
    (i.e. a required package that is not installed), or when it runs out of
    requirements to check.

    .. note::
        This is basically equivalent to ``pkg_resources.require()`` except that
        when ``require()`` succeeds, it will return the list of distribution
        packages that satisfy the given requirements and their dependencies, and
        when it fails, it will raise an exception. This function just returns
        the requirements which were not satisfied instead.

    :param requirements: The requirements to check for in the set of installed
        packages (along with their dependencies).
    :return: The set of requirements that were not satisfied, which will be
        an empty set if all requirements (recursively) were satisfied.
    """

    # Based on pkg_resources.require() from setuptools. The implementation of
    # hbutils.system.check_reqs() from the hbutils package was also helpful in
    # clarifying what this is supposed to do.

    reqs_to_check: set[Requirement] = set(Requirement(r) for r in requirements)
    reqs_satisfied: set[Requirement] = set()
    reqs_not_satisfied: set[Requirement] = set()

    while reqs_to_check:
        req = reqs_to_check.pop()
        assert req not in reqs_satisfied and req not in reqs_not_satisfied

        # Check for an installed distribution package with the right name and version
        try:
            dist = importlib_metadata.distribution(req.name)
        except importlib_metadata.PackageNotFoundError:
            # No installed package with the right name
            # This would raise a DistributionNotFound error from pkg_resources.require()
            reqs_not_satisfied.add(req)
            continue

        if dist.version not in req.specifier:
            # There is a distribution with the right name but wrong version
            # This would raise a VersionConflict error from pkg_resources.require()
            reqs_not_satisfied.add(req)
            continue

        reqs_satisfied.add(req)

        # If the distribution package has dependencies of its own, go through
        # those dependencies and for each one add it to the set to be checked if
        # - it's unconditional (no marker)
        # - or it's conditional and the condition is satisfied (the marker
        #   evaluates to true) in the current environment
        # Markers can check things like the Python version and system version
        # etc., and/or they can check which extras of the distribution package
        # were required. To facilitate checking extras we have to pass the extra
        # in the environment when calling Marker.evaluate().
        if dist.requires:
            if req.extras:
                extras_envs = [{"extra": extra} for extra in req.extras]

                def evaluate_marker(marker: Marker) -> bool:
                    return any(map(marker.evaluate, extras_envs))

            else:

                def evaluate_marker(marker: Marker) -> bool:
                    return marker.evaluate()

            for dist_req_str in dist.requires:
                dist_req = Requirement(dist_req_str)
                if dist_req in reqs_satisfied or dist_req in reqs_not_satisfied:
                    continue
                if (not dist_req.marker) or evaluate_marker(dist_req.marker):
                    reqs_to_check.add(dist_req)

    return reqs_not_satisfied


def check_require_packages(requirements_config):
    if not requirements_config:
        return

    if isinstance(requirements_config, (list, tuple)):
        requirements = requirements_config
    else:
        with open(path.join(state.cwd or "", requirements_config), encoding="utf-8") as f:
            requirements = [line.split("#egg=")[-1] for line in f.read().splitlines()]

    requirements_not_met = _check_requirements(requirements)
    if requirements_not_met:
        raise PyinfraError(
            f"Deploy requirements ({requirements_config}) not met: missing {', '.join(str(r) for r in requirements_not_met)}"
        )


config_checkers = {
    "REQUIRE_PYINFRA_VERSION": check_pyinfra_version,
    "REQUIRE_PACKAGES": check_require_packages,
}


ENV_VAR_PREFIX = "PYINFRA_"

ENV_VAR_TO_CONFIG_KEY: dict[str, str] = {
    "FAIL_PERCENT": "FAIL_PERCENT",
    "CONNECT_TIMEOUT": "CONNECT_TIMEOUT",
    "TEMP_DIR": "TEMP_DIR",
    "PARALLEL": "PARALLEL",
    "REQUIRE_PYINFRA_VERSION": "REQUIRE_PYINFRA_VERSION",
    "REQUIRE_PACKAGES": "REQUIRE_PACKAGES",
    "SU_USER": "SU_USER",
    "USE_SU_LOGIN": "USE_SU_LOGIN",
    "SU_SHELL": "SU_SHELL",
    "PRESERVE_SU_ENV": "PRESERVE_SU_ENV",
    "SU_PASSWORD": "SU_PASSWORD",
    "SUDO": "SUDO",
    "SUDO_USER": "SUDO_USER",
    "PRESERVE_SUDO_ENV": "PRESERVE_SUDO_ENV",
    "USE_SUDO_LOGIN": "USE_SUDO_LOGIN",
    "SUDO_PASSWORD": "SUDO_PASSWORD",
    "DOAS": "DOAS",
    "DOAS_USER": "DOAS_USER",
    "DZDO": "DZDO",
    "DZDO_USER": "DZDO_USER",
    "IGNORE_ERRORS": "IGNORE_ERRORS",
    "SHELL": "SHELL",
    "DIFF": "DIFF",
    "RETRY": "RETRY",
    "RETRY_DELAY": "RETRY_DELAY",
    "YES": "YES",
}


def _parse_env_value(value: str, target_type: type):
    if target_type is bool:
        return value.lower() in ("1", "true", "yes", "on")
    if target_type is int:
        return int(value)
    if target_type in (list, tuple, Sequence):
        return [v.strip() for v in value.split(",") if v.strip()]
    return value


class ConfigResolver:
    def __init__(self, config: "Config"):
        self.config = config
        self._registry = config._registry

    def set_from(self, source: ConfigSource, detail: str = "") -> "ConfigResolver":
        self._registry.set_active_source(source, detail)
        return self

    def load_env_vars(self) -> None:
        for env_suffix, config_key in ENV_VAR_TO_CONFIG_KEY.items():
            env_var = f"{ENV_VAR_PREFIX}{env_suffix}"
            if env_var in environ:
                raw_value = environ[env_var]
                default_value = getattr(ConfigDefaults, config_key, None)
                target_type = type(default_value) if default_value is not None else str
                try:
                    parsed_value = _parse_env_value(raw_value, target_type)
                except (ValueError, TypeError):
                    parsed_value = raw_value
                self._registry.record(config_key, parsed_value, ConfigSource.ENV_VAR, env_var)
                object.__setattr__(self.config, config_key, parsed_value)

    def load_config_file(self, config_filename: str) -> None:
        from pyinfra_cli.util import exec_file

        resolved = config_filename
        if state.cwd:
            resolved = path.join(state.cwd, config_filename)
        if path.exists(resolved):
            self._registry.set_active_source(ConfigSource.CONFIG_FILE, resolved)
            try:
                exec_file(resolved)
            finally:
                self._registry.reset_active_source()

    def apply_all(self, config_filename: str, cli_args: dict[str, tuple[object, str]]) -> "Config":
        self.load_env_vars()
        self.load_config_file(config_filename)
        for config_key, (cli_value, cli_arg_name) in cli_args.items():
            self._registry.record(config_key, cli_value, ConfigSource.CLI_ARG, cli_arg_name)
            object.__setattr__(self.config, config_key, cli_value)
        self.config.lock_current_state()
        return self.config

    def get_source_summary(self) -> dict[str, tuple[object, ConfigSourceInfo, list[ConfigSourceInfo]]]:
        result = {}
        for key in config_defaults.keys():
            entry = self._registry.get_current(key)
            if entry is None:
                continue
            overridden = self._registry.get_overridden(key)
            overridden_infos = [
                ConfigSourceInfo(e.source, e.detail) for e in overridden
            ]
            result[key] = (
                entry.value,
                ConfigSourceInfo(entry.source, entry.detail),
                overridden_infos,
            )
        return result

    def print_debug_summary(self, log) -> None:
        log.debug("--> Configuration:")
        for key, (value, source_info, overridden) in sorted(self.get_source_summary().items()):
            display_value = repr(value)
            if len(display_value) > 80:
                display_value = display_value[:77] + "..."
            line = f"    {key} = {display_value}"
            line += f"  [from: {source_info}]"
            if overridden:
                parts = "; ".join(
                    f"{_SOURCE_DISPLAY.get(o.source, str(o.source))} ({o.detail})"
                    if o.detail else _SOURCE_DISPLAY.get(o.source, str(o.source))
                    for o in overridden
                )
                line += f"  [overridden: {parts}]"
            log.debug(line)


class Config(ConfigDefaults):
    """
    The default/base configuration options for a pyinfra deploy.
    """

    def __init__(self, **kwargs):
        self._registry = SourceRegistry()

        env = kwargs.pop("ENV", {})
        object.__setattr__(self, "ENV", env)

        for key, value in config_defaults.items():
            self._registry.record(key, value, ConfigSource.FRAMEWORK_DEFAULT)
            object.__setattr__(self, key, value)

        for key, value in kwargs.items():
            self._registry.record(key, value, ConfigSource.FRAMEWORK_DEFAULT, "constructor")
            object.__setattr__(self, key, value)
            checker = config_checkers.get(key)
            if checker:
                checker(value)

    @override
    def __setattr__(self, key, value):
        if key.startswith("_"):
            object.__setattr__(self, key, value)
            return

        if key == "ENV":
            object.__setattr__(self, key, value)
            return

        self._registry.record(key, value)
        object.__setattr__(self, key, value)

        checker = config_checkers.get(key)
        if checker:
            checker(value)

    def get_source(self, key: str) -> ConfigSourceInfo | None:
        entry = self._registry.get_current(key)
        if entry:
            return ConfigSourceInfo(entry.source, entry.detail)
        return None

    def get_all_sources(self) -> dict[str, ConfigSourceInfo]:
        result = {}
        for key in self._registry.get_all_keys():
            entry = self._registry.get_current(key)
            if entry:
                result[key] = ConfigSourceInfo(entry.source, entry.detail)
        return result

    def get_current_state(self):
        return [(key, getattr(self, key)) for key in config_defaults.keys()]

    def set_current_state(self, config_state):
        for key, value in config_state:
            setattr(self, key, value)

    def lock_current_state(self) -> None:
        self._locked_config = self.get_current_state()
        self._locked_registry = self._registry.snapshot()

    def reset_locked_state(self) -> None:
        if hasattr(self, "_locked_registry"):
            self._registry.restore(self._locked_registry)
        for key, value in self._locked_config:
            object.__setattr__(self, key, value)

    def copy(self) -> "Config":
        new_config = object.__new__(Config)
        new_config._registry = SourceRegistry()
        env = self.ENV  # type: ignore[attr-defined]
        object.__setattr__(new_config, "ENV", env)
        for key, value in self.get_current_state():
            object.__setattr__(new_config, key, value)
        new_config._registry.restore(self._registry.snapshot())
        return new_config
