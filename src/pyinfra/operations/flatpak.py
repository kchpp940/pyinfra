"""
Manage flatpak packages. See https://www.flatpak.org/
"""

from __future__ import annotations

from pyinfra import host
from pyinfra.api import operation
from pyinfra.facts.flatpak import FlatpakPackages
from pyinfra.operations.util.packaging import PackageChange, record_package_change


@operation()
def packages(
    packages: str | list[str] | None = None,
    remote: str | None = None,
    present=True,
):
    """
    Install/remove a flatpak package

    + packages: List of packages
    + remote: Source to install the application or runtime from
    + present: whether the package should be installed

    **Examples:**

    .. code:: python

        from pyinfra.operations import flatpak
        # Install vlc flatpak
        flatpak.package(
            name="Install vlc",
            packages="org.videolan.VLC",
        )

        # Install vlc flatpak from flathub
        flatpak.package(
            name="Install vlc",
            packages="org.videolan.VLC",
            remote="flathub",
        )

        # Install multiple flatpaks
        flatpak.package(
            name="Install vlc and kodi",
            packages=["org.videolan.VLC", "tv.kodi.Kodi"],
        )

        # Remove vlc
        flatpak.package(
            name="Remove vlc",
            packages="org.videolan.VLC",
            present=False,
        )
    """

    if packages is None:
        return

    if isinstance(packages, str):
        packages = [packages]

    flatpak_packages = host.get_fact(FlatpakPackages)

    install_packages = []
    remove_packages = []

    if remote is None:
        remote = ""
    else:
        # ensure we have a space between the remote and packages
        remote = remote.strip() + " "

    for package in packages:
        if package in flatpak_packages:
            if not present:
                remove_packages.append(package)
                record_package_change(host, "flatpak", package, PackageChange.REMOVE)
            else:
                record_package_change(host, "flatpak", package, PackageChange.SATISFIED)
        else:
            if present:
                install_packages.append(package)
                record_package_change(host, "flatpak", package, PackageChange.INSTALL)
            else:
                record_package_change(host, "flatpak", package, PackageChange.SATISFIED)
                host.noop(f"flatpak package {package} is not installed")

    if install_packages:
        yield f"flatpak install --noninteractive {remote}{' '.join(install_packages)}"

    if remove_packages:
        yield f"flatpak uninstall --noninteractive {' '.join(remove_packages)}"
