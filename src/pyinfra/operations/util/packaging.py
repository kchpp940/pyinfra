from __future__ import annotations

from collections import defaultdict
from io import StringIO
from typing import NamedTuple, cast, override
from collections.abc import Callable
from urllib.parse import urlparse

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from pyinfra import logger
from pyinfra.api import Host, OperationValueError, State
from pyinfra.api.command import QuoteString, StringCommand
from pyinfra.facts.files import File
from pyinfra.facts.rpm import RpmPackage
from pyinfra.operations import files


def default_inst_vers_format_fn(name: str, operator: str, version: str):
    return f"{name}{operator}{version}"


class PkgInfo(NamedTuple):
    name: str
    version: str
    operator: str
    url: str
    extras: str
    profile: PackageIdentityProfile | None = None
    inst_vers_format_fn: Callable = default_inst_vers_format_fn
    specifier_set: SpecifierSet | None = None
    """
    The key packaging information needed: version, operator, url, extras,
    profile and specifier_set are optional.

    ``extras`` holds the bracket portion of a PEP-508 requirement
    (e.g. ``"[security,socks]"`` for ``requests[security,socks]``).
    It is empty string when absent.

    ``profile`` is the PackageIdentityProfile used to create this PkgInfo,
    used for consistent normalization during lookup and display.

    ``specifier_set`` holds the full PEP-440 specifier set when the
    requirement contains one or more version constraints (e.g.
    ``>=1.0,<2.0``).  When present, version matching uses the full
    specifier set instead of the single ``version`` / ``operator`` pair.
    """

    @property
    def lkup_name(self) -> str | list[str]:
        if self.specifier_set is not None:
            return self.name
        return self.name if self.version == "" else [self.name, self.version]

    @property
    def has_version(self) -> bool:
        return self.version != "" or self.specifier_set is not None

    @property
    def inst_vers(self) -> str:
        """String that represents how a program can be installed.

        - If self.url exists, then url is always returned.
        - If self.specifier_set exists, inst_vers_format_fn is used
        with the first specifier's operator/version (the format_fn may
        override this to emit the full requirement string).
        - If self.version exists, then inst_vers_format_fn is used
        to create the string. The default template is '{name}{operator}{version}'.
        - Otherwise, self.name is returned.

        When ``extras`` is non-empty the name portion is ``name[extras]``
        so that pip/uv/pipx install the requested optional dependencies.

        Note, the result string will be quoted, so input is shell safe.
        """

        if self.url:
            return StringCommand(QuoteString(self.url)).get_raw_value()

        display_name = f"{self.name}{self.extras}" if self.extras else self.name

        if self.version:
            return StringCommand(
                QuoteString(self.inst_vers_format_fn(display_name, self.operator, self.version))
            ).get_raw_value()
        return StringCommand(QuoteString(display_name)).get_raw_value()

    def normalize_for_lookup(self) -> str:
        """Normalize this package's name for fact lookup using its profile.

        Falls back to returning the raw name if no profile is set.
        """
        if self.profile is not None:
            return self.profile.normalize_name(self.name)
        return self.name

    @classmethod
    def from_possible_pair(cls, s: str, join: str | None) -> PkgInfo:
        if join is not None:
            pieces = s.rsplit(join, 1)
            return cls(pieces[0], pieces[1] if len(pieces) > 1 else "", join, "", "")
        return cls(s, "", "", "", "")

    @classmethod
    def from_pep508(cls, s: str) -> PkgInfo | None:
        """Legacy wrapper that delegates to PythonPackageProfile.parse()."""
        return PYTHON_PACKAGE_PROFILE.parse(s)


class PackageIdentityProfile:
    """Base class defining how a package manager identifies packages.

    A profile encapsulates *all* identity-related rules so that fact reading,
    desired-package declaration, and command generation use the exact same
    normalization and parsing logic.

    Subclass this for each package manager family (Python, Debian, RPM, etc.)
    and override the relevant methods.
    """

    def normalize_name(self, name: str) -> str:
        """Normalize a package name for fact lookup and comparison.

        The default is the identity function (no normalization).
        """
        return name

    def parse(self, s: str) -> PkgInfo:
        """Parse a package specification string into a PkgInfo.

        The default implementation treats the entire string as a bare
        package name with no version, URL, or extras.
        """
        return PkgInfo(s, "", "", "", "", self)

    def normalize_fact_keys(self, packages: dict[str, set[str]]) -> dict[str, set[str]]:
        """Normalize the keys of a fact result dictionary.

        Call this on the result of ``host.get_fact(SomePackages)`` before
        passing it to ``ensure_packages`` so that lookups use consistent
        keys.
        """
        return {self.normalize_name(k): v for k, v in packages.items()}

    def normalize_for_command(self, name: str) -> str:
        """Return the name as it should appear in the install command.

        Some package managers (e.g. apt) store packages under a canonical
        lowercase name but accept mixed-case on the command line.  This
        hook lets the profile preserve the user's original spelling for
        the command while still normalizing for lookup.

        The default is to return the raw (un-normalized) name.
        """
        return name


class PythonPackageProfile(PackageIdentityProfile):
    """Package identity rules for Python package managers (pip, uv, pipx).

    - PEP-0426 / PEP-503 name normalization (``canonicalize_name``)
    - PEP-508 requirement parsing with extras, URL, and version specifiers
    - Case-insensitive; ``python-pip``, ``python_pip``, and ``Python.Pip``
      all resolve to ``python-pip``
    """

    @override
    def normalize_name(self, name: str) -> str:
        return canonicalize_name(name)

    @override
    def parse(self, s: str) -> PkgInfo:
        """Parse a PEP-508 dependency string.

        Extracts name (canonicalized), extras, URL, and version specifier(s).

        Invalid requirements fall back to treating the whole string as a
        package name with a warning.

        For version constraints, the full ``SpecifierSet`` is preserved for
        correct version matching: ``pkg>=1.0,<2.0`` only matches installed
        versions that satisfy *all* constraints.  The install command
        always carries the original requirement string so that pip/uv/pipx
        receive the complete specification.
        """
        pep_508 = "PEP 508 non-compliant "
        will_change = "4.x will make this an error"
        try:
            reqt = Requirement(s)
        except InvalidRequirement as e:
            logger.warning(f"{pep_508} :{e}\n{will_change}")
            return PkgInfo(s, "", "", "", "", self)

        extras_str = f"[{','.join(sorted(reqt.extras))}]" if reqt.extras else ""
        spec_set = reqt.specifier if len(reqt.specifier) > 0 else None
        original = s

        if len(reqt.specifier) > 1:
            spec = next(iter(reqt.specifier), None)

            def _format_fn(
                display_name: str, operator: str, version: str, _orig: str = original
            ) -> str:
                return _orig

            return PkgInfo(
                self.normalize_name(reqt.name),
                spec.version if spec is not None else "",
                spec.operator if spec is not None else "",
                reqt.url or "",
                extras_str,
                self,
                _format_fn,
                spec_set,
            )

        spec = next(iter(reqt.specifier), None)
        return PkgInfo(
            self.normalize_name(reqt.name),
            spec.version if spec is not None else "",
            spec.operator if spec is not None else "",
            reqt.url or "",
            extras_str,
            self,
            default_inst_vers_format_fn,
            spec_set,
        )

    @override
    def normalize_for_command(self, name: str) -> str:
        return self.normalize_name(name)


class SystemPackageProfile(PackageIdentityProfile):
    """Package identity rules for system package managers (apt, dnf, yum, etc.).

    System packages don't have PEP-508 extras, URL requirements, or
    multi-specifier version constraints. They use a simple ``name=version``
    format with a manager-specific join character.

    Normalization behaviour is controlled by the ``name_policy`` argument:

    * ``"case-insensitive"`` — lowercases names (Debian policy: package
      names are lowercase-only; any mixed-case input is normalized).
      Use this for ``apt``, ``zypper``.
    * ``"case-sensitive"`` (default) — identity function.  RPM names
      are case-sensitive, so ``MyPackage`` and ``mypackage`` are distinct.
      Use this for ``dnf``, ``yum``.
    """

    NAME_POLICIES = frozenset({"case-sensitive", "case-insensitive"})

    def __init__(
        self,
        version_join: str = "=",
        name_policy: str = "case-sensitive",
    ):
        if name_policy not in self.NAME_POLICIES:
            raise ValueError(
                f"name_policy must be one of {self.NAME_POLICIES}, got {name_policy!r}"
            )
        self.version_join = version_join
        self.name_policy = name_policy

    @override
    def normalize_name(self, name: str) -> str:
        if self.name_policy == "case-insensitive":
            return name.lower()
        return name

    @override
    def parse(self, s: str) -> PkgInfo:
        if self.version_join is not None:
            pieces = s.rsplit(self.version_join, 1)
            return PkgInfo(
                pieces[0],
                pieces[1] if len(pieces) > 1 else "",
                self.version_join,
                "",
                "",
                self,
            )
        return PkgInfo(s, "", "", "", "", self)

    @override
    def normalize_for_command(self, name: str) -> str:
        return name


# ---------------------------------------------------------------------------
# Package manager profile instances for reuse
# ---------------------------------------------------------------------------

PYTHON_PACKAGE_PROFILE: PythonPackageProfile = PythonPackageProfile()
APT_PACKAGE_PROFILE: SystemPackageProfile = SystemPackageProfile(
    version_join="=", name_policy="case-insensitive"
)
DNF_PACKAGE_PROFILE: SystemPackageProfile = SystemPackageProfile(
    version_join="=", name_policy="case-sensitive"
)
YUM_PACKAGE_PROFILE: SystemPackageProfile = DNF_PACKAGE_PROFILE
ZYPPER_PACKAGE_PROFILE: SystemPackageProfile = SystemPackageProfile(
    version_join="=", name_policy="case-insensitive"
)


# ---------------------------------------------------------------------------
# Lookup helpers
# ---------------------------------------------------------------------------


def _has_package(
    package: str | list[str],
    packages: dict[str, set[str]],
    expand_package_fact: Callable[[str], list[str | list[str]]] | None = None,
    match_any: bool = False,
    profile: PackageIdentityProfile | None = None,
    specifier_set: SpecifierSet | None = None,
) -> tuple[bool, dict]:
    def in_packages(pkg_name: str, pkg_versions: set[str]) -> bool:
        norm_name = profile.normalize_name(pkg_name) if profile else pkg_name
        if norm_name not in packages:
            return False
        installed = packages[norm_name]
        if specifier_set is not None:
            return any(v in specifier_set for v in installed)
        if not pkg_versions:
            return True
        return any(version in installed for version in pkg_versions)

    packages_to_check: list[str | list[str]] = [package]
    if expand_package_fact:
        if isinstance(package, list):
            packages_to_check = expand_package_fact(package[0]) or packages_to_check
        else:
            packages_to_check = expand_package_fact(package) or packages_to_check

    package_name_to_versions = defaultdict(set)
    for pkg in packages_to_check:
        if isinstance(pkg, list):
            package_name_to_versions[pkg[0]].add(pkg[1])
        else:
            package_name_to_versions[pkg]

    checks = (
        in_packages(pkg_name, pkg_versions)
        for pkg_name, pkg_versions in package_name_to_versions.items()
    )

    if match_any:
        return any(checks), package_name_to_versions
    return all(checks), package_name_to_versions


def ensure_packages(
    host: Host,
    packages_to_ensure: str | list[str] | list[PkgInfo] | None,
    current_packages: dict[str, set[str]],
    present: bool,
    install_command: str | StringCommand,
    uninstall_command: str | StringCommand,
    latest: bool = False,
    upgrade_command: str | StringCommand | None = None,
    version_join: str | None = None,
    expand_package_fact: Callable[[str], list[str | list[str]]] | None = None,
    expand_match_any: bool = False,
    profile: PackageIdentityProfile | None = None,
):
    """
    Handles this common scenario:

    + We have a list of packages(/versions/urls) to ensure
    + We have a map of existing package -> versions
    + We have the common command bits (install, uninstall, version "joiner")
    + Outputs commands to ensure our desired packages/versions
    + Optionally upgrades packages w/o specified version when present

    Args:
        packages_to_ensure (list): list of packages or package/versions or PkgInfo's
        current_packages (dict): dict of package names -> version. Keys **must**
            already be normalized using the *profile* before being passed in —
            use ``profile.normalize_fact_keys()`` to do this.
        present (bool): whether packages should exist or not
        install_command (str): command to prefix to list of packages to install
        uninstall_command (str): as above for uninstalling packages
        latest (bool): whether to upgrade installed packages when present
        upgrade_command (str): as above for upgrading
        version_join (str): the package manager specific "joiner", ie ``=`` for \
            ``<apt_pkg>=<version>``.  Not allowed if (pkg, ver, url) tuples are provided.
        expand_package_fact: fact returning packages providing a capability \
            (ie ``yum whatprovides``)
        expand_match_any: whether matching any expanded package is sufficient
        profile: a ``PackageIdentityProfile`` instance that controls how \
            package names are normalized, parsed, and formatted. When provided, \
            string package specifications are parsed via the profile and all \
            lookups use its normalization rules.
    """

    if packages_to_ensure is None:
        return
    if isinstance(packages_to_ensure, str):
        packages_to_ensure = [packages_to_ensure]
    if len(packages_to_ensure) == 0:
        return

    packages: list[PkgInfo] = []
    if isinstance(packages_to_ensure[0], PkgInfo):
        packages = cast("list[PkgInfo]", packages_to_ensure)
        if version_join is not None:
            raise OperationValueError("cannot specify version_join and provide list[PkgInfo]")
    else:
        str_packages = cast("list[str]", packages_to_ensure)
        if profile is not None:
            packages = [profile.parse(p) for p in str_packages]
        else:
            packages = [
                PkgInfo.from_possible_pair(package, version_join) for package in str_packages
            ]

    diff_packages = []
    diff_expanded_packages = {}

    upgrade_packages = []

    if present is True:
        for package in packages:
            has_package, expanded_packages = _has_package(
                package.lkup_name,
                current_packages,
                expand_package_fact,
                match_any=expand_match_any,
                profile=profile,
                specifier_set=package.specifier_set,
            )

            if not has_package:
                diff_packages.append(package.inst_vers)
                diff_expanded_packages[package.name] = expanded_packages
            else:
                if not package.has_version:
                    upgrade_packages.append(package.inst_vers)

                if not latest:
                    norm_lookup = profile.normalize_name(package.name) if profile else package.name
                    if norm_lookup in current_packages:
                        host.noop(
                            f"package {package.name} is installed ({','.join(current_packages[norm_lookup])})"
                        )
                    else:
                        host.noop(f"package {package.name} is installed")
    if present is False:
        for package in packages:
            has_package, expanded_packages = _has_package(
                package.lkup_name,
                current_packages,
                expand_package_fact,
                match_any=True,
                profile=profile,
                specifier_set=package.specifier_set,
            )

            if has_package:
                diff_packages.append(package.inst_vers)
                diff_expanded_packages[package.name] = expanded_packages
            else:
                host.noop(f"package {package.name} is not installed")

    if diff_packages:
        command = install_command if present else uninstall_command
        yield f"{command} {' '.join([pkg for pkg in diff_packages])}"

    if latest and upgrade_command and upgrade_packages:
        yield f"{upgrade_command} {' '.join([pkg for pkg in upgrade_packages])}"


# ---------------------------------------------------------------------------
# Legacy helpers (kept for backwards compatibility)
# ---------------------------------------------------------------------------

# Backwards-compatible alias for callers that imported normalize_package_name
normalize_package_name = PYTHON_PACKAGE_PROFILE.normalize_name


# ---------------------------------------------------------------------------
# RPM and yum repo helpers (unchanged)
# ---------------------------------------------------------------------------


def ensure_rpm(state: State, host: Host, source: str, present: bool, package_manager_command: str):
    original_source = source

    if urlparse(source).scheme:
        temp_filename = f"{host.get_temp_filename(source)}.rpm"
        yield from files.download._inner(src=source, dest=temp_filename)
        source = temp_filename

    info = host.get_fact(RpmPackage, package=source)
    exists = False

    if info:
        current_package = host.get_fact(RpmPackage, package=info["name"])
        if current_package and current_package["version"] == info["version"]:
            exists = True

    if present and not exists:
        if info:
            yield f"rpm -i {source}"
        else:
            yield f"rpm -q `rpm -qp {source}` 2> /dev/null || rpm -i {source}"

    elif exists and not present:
        yield f"{package_manager_command} remove -y {info['name']}"
    else:
        host.noop(
            f"rpm {original_source} is {'installed' if present else 'not installed'}",
        )


def ensure_yum_repo(
    host: Host,
    name_or_url: str,
    baseurl: str | None,
    present: bool,
    description: str | None,
    enabled: bool,
    gpgcheck: bool,
    gpgkey: str | None,
    repo_directory="/etc/yum.repos.d/",
    type_: str | None = None,
):
    url = None
    url_parts = urlparse(name_or_url)
    if url_parts.scheme:
        url = name_or_url
        name_or_url = url_parts.path.split("/")[-1]
        if name_or_url.endswith(".repo"):
            name_or_url = name_or_url[:-5]

    filename = f"{repo_directory}{name_or_url}.repo"

    if not present:
        yield from files.file._inner(path=filename, present=False)
        return

    if url:
        if not host.get_fact(File, path=filename):
            yield from files.download._inner(src=url, dest=filename)
        return

    assert isinstance(baseurl, str)

    description = description or name_or_url

    repo_lines = [
        f"[{name_or_url}]",
        f"name={description}",
        f"baseurl={baseurl}",
        f"enabled={1 if enabled else 0}",
        f"gpgcheck={1 if gpgcheck else 0}",
    ]

    if type_:
        repo_lines.append(f"type={type_}")

    if gpgkey:
        repo_lines.append(f"gpgkey={gpgkey}")

    repo_lines.append("")
    repo = "\n".join(repo_lines)
    repo_file = StringIO(repo)

    yield from files.put._inner(src=repo_file, dest=filename)
