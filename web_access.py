"""web_access.py — Who may reach the browser-mode server, and which files they may open."""
from __future__ import annotations

import ipaddress
import os
import re
import socket
from collections.abc import Iterable
from pathlib import Path

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_WILDCARDS = ("", "0.0.0.0", "::")  # listen on every address


def is_loopback(host: str) -> bool:
    """Whether a server on this address can only be reached from this computer."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def own_addresses() -> list[str]:
    """The IP addresses of this computer that others may reach it at, IPv4 first."""
    found: set[str] = set()
    try:
        found.update(info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None))
    except OSError:
        pass
    # The name may stand for 127.0.1.1 only, so also ask for the address used for routing.
    # Connecting a UDP socket sends nothing.
    for family, target in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as probe:
                probe.connect((target, 9))
                found.add(probe.getsockname()[0])
        except OSError:
            pass
    addresses = [ipaddress.ip_address(a.partition("%")[0]) for a in found]
    return [str(a) for a in sorted(addresses, key=lambda a: (a.version, a.is_link_local, a))
            if not a.is_loopback and not a.is_unspecified
            and not (a.version == 6 and a.is_link_local)]  # no browser takes those


def allowed_hosts(host: str) -> set[str]:
    """What the Host header may say for a server on this address. Any other name is one that
    was made to point here, by which another web page would get around the same-origin
    policy of the browser (DNS rebinding)."""
    allowed = set(LOOPBACK_HOSTS)
    if not is_loopback(host):
        name = socket.gethostname().lower()
        allowed.update(own_addresses(), (name, f"{name}.local"))
    if host not in _WILDCARDS:
        allowed.add(host.lower())
    return allowed


def links(host: str, port: int, token: str | None) -> tuple[str, list[str]]:
    """The link to open on this computer, and those for others."""
    def link(address: str) -> str:
        url = f"http://{f'[{address}]' if ':' in address else address}:{port}"
        return url if token is None else f"{url}/?token={token}"

    if host not in _WILDCARDS:
        return link(host), [] if is_loopback(host) else [link(host)]
    version = 6 if host == "::" else 4  # "::" does not take IPv4 connections on Windows
    return (link("::1" if version == 6 else "127.0.0.1"),
            [link(a) for a in own_addresses() if ipaddress.ip_address(a).version == version])


def check_token(token: str) -> str:
    """A token given by the user; ValueError if it won't do. Only characters that need no
    escaping in a link or cookie."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,}", token):
        raise ValueError("a token needs at least 16 characters, of A-Z, a-z, 0-9, _ and - only")
    return token


class BoardFolders:
    """The folders from which clients may open boards."""

    _DEPTH = 4  # levels of subfolders listed
    _LIMIT = 200  # boards listed
    _FOLDERS = 2000  # folders looked into for them

    def __init__(self, folders: Iterable[Path] = ()) -> None:
        # Each as given, and with links followed
        self._roots = list(dict.fromkeys(
            (Path(os.path.abspath(f)), Path(f).resolve()) for f in folders))

    def check(self, text: str, suffix: str) -> Path:
        """The file at a path sent by a client, or ValueError if it is not one of this type
        in the folders. Does not tell whether a file elsewhere exists."""
        refusal = ValueError("this file is not in a folder shared with --boards-dir")
        if "\0" in text:
            raise refusal
        # By its text first: merely looking at a network path makes Windows log on there
        path = Path(os.path.abspath(text))
        if not any(path.is_relative_to(given) for given, _real in self._roots):
            raise refusal
        try:
            real = path.resolve(strict=True)
        except (OSError, RuntimeError):
            raise refusal from None
        if (not any(real.is_relative_to(root) for _given, root in self._roots)
                or real.suffix.lower() != suffix.lower() or not real.is_file()):
            raise refusal
        return real

    def boards(self) -> list[dict[str, str]]:
        """The boards in the folders: name to show, path, and that of the project if there
        is just one next to it."""
        found: list[dict[str, str]] = []
        visited = 0
        for root, real in self._roots:
            def is_inside(path: Path) -> bool:
                return path.resolve().is_relative_to(real)  # links may lead out

            for folder, subfolders, files in os.walk(root):
                visited += 1
                if visited > self._FOLDERS:
                    return found
                here = Path(folder)
                below = here.relative_to(root)
                subfolders[:] = [] if len(below.parts) >= self._DEPTH else sorted(
                    s for s in subfolders if not s.startswith((".", "__")) and s != "History"
                    and is_inside(here / s))
                projects = [f for f in files if f.lower().endswith(".prjpcb")]
                for name in sorted(files):
                    if name.lower().endswith(".pcbdoc") and is_inside(here / name):
                        found.append({
                            "name": (Path(root.name) / below / name).as_posix(),
                            "pcb": str(here / name),
                            "prj": str(here / projects[0]) if len(projects) == 1 else "",
                        })
                        if len(found) >= self._LIMIT:
                            return found
        return found
