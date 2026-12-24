"""chrome.py — Just enough of the Chrome DevTools protocol to test a page in a headless Chrome or
Edge, with the standard library only.

The browser is one that is installed, or AAT_CHROME, the path of its program; the value none
turns these tests off. It gets a temporary profile, and is stopped afterwards.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import support


def find_browser() -> str | None:
    chosen = os.environ.get("AAT_CHROME")
    if chosen:
        return None if chosen.lower() == "none" else chosen
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        if found := shutil.which(name):
            return found
    folders = [os.environ.get(name) for name in ("ProgramFiles", "ProgramFiles(x86)")]
    candidates = [Path(folder, *rest) for rest in (("Google", "Chrome", "Application", "chrome.exe"),
                                                   ("Microsoft", "Edge", "Application", "msedge.exe"))
                  for folder in folders if folder]
    candidates.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    return next((str(path) for path in candidates if path.is_file()), None)


class _WebSocket:
    """A client that sends and receives whole texts."""

    def __init__(self, url: str) -> None:
        host, _, path = url.removeprefix("ws://").partition("/")
        address, _, port = host.partition(":")
        self._socket = socket.create_connection((address, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self._socket.sendall((f"GET /{path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                              f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                              "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        self._input = self._socket.makefile("rb")
        if b" 101 " not in self._input.readline():
            raise ConnectionError("the browser refused the connection")
        while self._input.readline().strip():
            pass

    def _send(self, kind: int, data: bytes) -> None:
        size = len(data)
        header = bytes([0x80 | kind]) + (
            bytes([0x80 | size]) if size < 126 else
            b"\xfe" + struct.pack(">H", size) if size < 65536 else b"\xff" + struct.pack(">Q", size))
        # Masked with zeros, which leaves the data as it is
        self._socket.sendall(header + bytes(4) + data)

    def send(self, text: str) -> None:
        self._send(1, text.encode())

    def receive(self) -> str:
        message = b""
        while True:
            head = self._input.read(2)
            if len(head) < 2:
                raise ConnectionError("the browser closed the connection")
            size = head[1] & 0x7F
            if size > 125:
                size, = struct.unpack(*((">H", self._input.read(2)) if size == 126
                                        else (">Q", self._input.read(8))))
            data, kind = self._input.read(size), head[0] & 0x0F
            if kind == 9:  # ping
                self._send(10, data)
            elif kind in (0, 1):
                message += data
                if head[0] & 0x80:
                    return message.decode()

    def close(self) -> None:
        self._input.close()
        self._socket.close()


class Page:
    """A tab."""

    _KEYS = {"Enter": 13, "Escape": 27, " ": 32, "ArrowUp": 38, "ArrowDown": 40}

    def __init__(self, url: str) -> None:
        self._connection = _WebSocket(url)
        self._last = 0
        self.errors: list[str] = []  # exceptions that the page did not catch
        for method, options in (("Runtime.enable", {}), ("Page.enable", {}),
                                ("Emulation.setFocusEmulationEnabled", {"enabled": True})):
            self.call(method, **options)

    def call(self, method: str, **params) -> dict:
        self._last += 1
        self._connection.send(json.dumps({"id": self._last, "method": method, "params": params}))
        while True:
            message = json.loads(self._connection.receive())
            if message.get("method") == "Runtime.exceptionThrown":
                details = message["params"]["exceptionDetails"]
                self.errors.append(details.get("exception", {}).get("description")
                                   or details["text"])
            elif message.get("id") == self._last:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']['message']}")
                return message["result"]

    def js(self, expression: str):
        """The value of an expression in the page, once it is known if it is a promise."""
        result = self.call("Runtime.evaluate", expression=expression, awaitPromise=True,
                           returnByValue=True)
        if "exceptionDetails" in result:
            raise RuntimeError(f"{expression}: {result['result'].get('description')}")
        return result["result"].get("value")

    def wait(self, expression: str):
        """Wait until an expression is true."""
        try:
            return support.wait_for(lambda: self.js(expression), expression, timeout=15)
        except AssertionError as exc:
            raise AssertionError(f"{exc}; page errors: {self.errors}") from None

    def open(self, url: str) -> None:
        self.call("Page.navigate", url=url)

    def key(self, key: str, ctrl: bool = False, shift: bool = False) -> None:
        """Press a key as the user does: it goes to the element with the focus."""
        event = {"key": key, "windowsVirtualKeyCode": self._KEYS.get(key) or ord(key.upper()),
                 "modifiers": 2 * ctrl + 8 * shift}
        text = "\r" if key == "Enter" else key if len(key) == 1 and not ctrl else None
        self.call("Input.dispatchKeyEvent", type="keyDown", **event,
                  **({"text": text} if text else {}))
        self.call("Input.dispatchKeyEvent", type="keyUp", **event)

    def type(self, text: str) -> None:
        self.call("Input.insertText", text=text)

    def click(self, x: float, y: float, count: int = 1) -> None:
        for n in range(1, count + 1):
            for kind in ("mousePressed", "mouseReleased"):
                self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left",
                          clickCount=n)

    def close(self) -> None:
        self._connection.close()


class Browser:
    def __init__(self, program: str) -> None:
        self._profile = Path(tempfile.mkdtemp(prefix="chrome-", dir=support.TEMP))
        self._process = subprocess.Popen(
            [program, "--headless=new", "--remote-debugging-port=0", "--no-first-run",
             "--no-default-browser-check", "--disable-extensions", "--disable-sync",
             "--disable-background-networking", "--disable-component-update",
             "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
             "--disable-backgrounding-occluded-windows", "--window-size=1400,900",
             f"--user-data-dir={self._profile}", "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self._address = f"127.0.0.1:{support.wait_for(self._port, 'the browser', 30)}"
        except BaseException:
            self.close()
            raise

    def _port(self) -> str | None:
        if self._process.poll() is not None:
            raise RuntimeError(f"the browser ended with code {self._process.returncode}")
        try:
            lines = (self._profile / "DevToolsActivePort").read_text().split("\n")
        except OSError:
            return None
        return lines[0] if len(lines) > 1 else None

    def _get(self, path: str, method: str = "GET") -> dict:
        request = urllib.request.Request(f"http://{self._address}/json/{path}", method=method)
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    def new_page(self) -> Page:
        return Page(self._get("new?about:blank", "PUT")["webSocketDebuggerUrl"])

    def close(self) -> None:
        """End the browser with all its processes, and remove the profile."""
        try:
            if self._process.poll() is None:
                socket_ = _WebSocket(self._get("version")["webSocketDebuggerUrl"])
                socket_.send(json.dumps({"id": 1, "method": "Browser.close"}))
                self._process.wait(10)
                socket_.close()
        except (AttributeError, OSError, subprocess.TimeoutExpired):
            self._process.kill()
            self._process.wait()
        support.remove_tree(self._profile, timeout=10)
