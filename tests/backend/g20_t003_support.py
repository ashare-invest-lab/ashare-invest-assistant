# ruff: noqa: S101
"""G2-0-T003 共用：零出网守卫（全部出口）。非 test_ 开头，不会被收集。

只用假 transport / 假客户端，零真调麦蕊。任一未声明的出网出口被触碰即记录并抛 EgressTripped；
用例结束时再断言 calls 为空（防止产品代码吞掉异常）。依据：G2-0-T003 实施卡 §3.1。
出口：egress.mairui_get、egress._https_get、socket.socket.connect / connect_ex / sendto / sendmsg、
socket.create_connection、socket.getaddrinfo / gethostbyname / gethostbyname_ex / getnameinfo、
http.client.HTTP(S)Connection.connect、
urllib.request.urlopen、requests Session.request、httpx Client.send / AsyncClient.send。
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest


class EgressTripped(AssertionError):  # noqa: N818 - 测试守卫，语义同断言失败
    """未声明的出网出口被触碰。"""


def _host_of(address: Any) -> str | None:  # noqa: ANN401
    if isinstance(address, tuple) and address:
        return str(address[0])
    if isinstance(address, (str, bytes)):
        return None
    return None


FORBIDDEN_PORTS = frozenset({55431, 55432, 8080})  # 任务硬约束：这些端口一律不碰


def _port_of(address: Any) -> int | None:  # noqa: ANN401
    if isinstance(address, tuple) and len(address) >= 2 and isinstance(address[1], int):
        return address[1]
    return None


def _loopback(host: str | None) -> bool:
    if host is None:
        return False
    bare = host.split("%", 1)[0]
    if bare in {"localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(bare).is_loopback
    except ValueError:
        return False


class EgressGuard:
    """allow_loopback=True 只给真 PG 用例：回环地址与 AF_UNIX 的 connect 放行，其余一律拦。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, allow_loopback: bool) -> None:
        self.calls: list[str] = []
        self.allowed_calls: list[dict[str, Any]] = []
        self.allow_loopback = allow_loopback
        self._mp = monkeypatch
        self._install()

    # ---- 记录与拦截 ----------------------------------------------------------------
    def trip(self, exit_name: str) -> EgressTripped:
        self.calls.append(exit_name)
        return EgressTripped(exit_name)

    def _socket_ok(self, sock: socket.socket, address: Any) -> bool:  # noqa: ANN401
        if not self.allow_loopback:
            return False
        if sock.family == socket.AF_UNIX:
            return True
        return (
            sock.family in (socket.AF_INET, socket.AF_INET6)
            and _loopback(_host_of(address))
            and _port_of(address) not in FORBIDDEN_PORTS
        )

    def _install(self) -> None:
        from app.ingest import egress

        mp, guard = self._mp, self

        def make_sock(name: str, address_at: int) -> Callable[..., Any]:
            def spy(self: socket.socket, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
                address = args[address_at] if len(args) > address_at else kwargs.get("address")
                if len(args) > 2 and name == "socket.sendto":
                    address = args[-1]
                if name == "socket.sendmsg":
                    address = args[3] if len(args) > 3 else None
                if guard._socket_ok(self, address):
                    return guard._originals[name](self, *args, **kwargs)
                raise guard.trip(name)

            return spy

        self._originals = {
            "socket.connect": socket.socket.connect,
            "socket.connect_ex": socket.socket.connect_ex,
            "socket.sendto": socket.socket.sendto,
            "socket.sendmsg": socket.socket.sendmsg,
        }
        mp.setattr(socket.socket, "connect", make_sock("socket.connect", 0))
        mp.setattr(socket.socket, "connect_ex", make_sock("socket.connect_ex", 0))
        mp.setattr(socket.socket, "sendto", make_sock("socket.sendto", 1))
        mp.setattr(socket.socket, "sendmsg", make_sock("socket.sendmsg", 3))

        def deny(name: str) -> Callable[..., Any]:
            def spy(*_a: Any, **_k: Any) -> Any:  # noqa: ANN401
                raise guard.trip(name)

            return spy

        def create_connection(address: Any, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            if (guard.allow_loopback and _loopback(_host_of(address))
                    and _port_of(address) not in FORBIDDEN_PORTS):
                return guard._create_connection(address, *_a, **_k)
            raise guard.trip("socket.create_connection")

        self._create_connection = socket.create_connection
        mp.setattr(socket, "create_connection", create_connection)
        mp.setattr(socket, "getaddrinfo", deny("socket.getaddrinfo"))
        mp.setattr(socket, "gethostbyname", deny("socket.gethostbyname"))
        mp.setattr(socket, "gethostbyname_ex", deny("socket.gethostbyname_ex"))
        mp.setattr(socket, "getnameinfo", deny("socket.getnameinfo"))
        mp.setattr(egress, "mairui_get", deny("egress.mairui_get"))
        mp.setattr(egress, "_https_get", deny("egress._https_get"))
        import http.client
        import urllib.request

        mp.setattr(http.client.HTTPConnection, "connect", deny("http.client.HTTPConnection"))
        mp.setattr(http.client.HTTPSConnection, "connect", deny("http.client.HTTPSConnection"))
        mp.setattr(urllib.request, "urlopen", deny("urllib.request.urlopen"))
        import httpx
        import requests

        mp.setattr(requests.sessions.Session, "request", deny("requests.Session.request"))
        mp.setattr(httpx.Client, "send", deny("httpx.Client.send"))
        mp.setattr(httpx.AsyncClient, "send", deny("httpx.AsyncClient.send"))

    # ---- 唯一放行的假 transport --------------------------------------------------------
    def allow_fake_mairui_get(self, body: object, *, status: int = 200) -> Mock:
        """声明本用例的假 transport：egress.mairui_get 返回固定 body，调用被记录在 allowed_calls。"""
        from app.ingest import egress
        from app.ingest.upstream import Signal

        def fake(**kwargs: Any) -> Any:  # noqa: ANN401
            self.allowed_calls.append(kwargs)
            return egress.EgressResult(status, body, Signal.OK, [])

        mock = Mock(side_effect=fake)
        self._mp.setattr(egress, "mairui_get", mock)
        return mock

    def acknowledge(self) -> list[str]:
        """元用例专用：取走并清空已被守卫拦下的记录。"""
        seen, self.calls = self.calls, []
        return seen


def trip_probe_calls(guard: EgressGuard) -> dict[str, Callable[[], object]]:
    """每个出口一次触碰（地址均为文档保留的 TEST-NET-3 / 不存在路径，守卫先于 OS 拦下）。"""
    import http.client
    import urllib.request

    import httpx
    import requests
    from app.ingest import egress

    def inet(connect: str) -> Callable[[], object]:
        def call() -> object:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                return getattr(s, connect)(("203.0.113.9", 9))

        return call

    def inet6() -> object:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            return s.connect(("2001:db8::9", 9, 0, 0))

    def unix() -> object:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            return s.connect("/nonexistent/g20-t003.sock")

    def sendmsg() -> object:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            return s.sendmsg([b"x"], [], 0, ("203.0.113.9", 9))

    def loopback_pg_port() -> object:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            return s.connect(("127.0.0.1", 55432))

    def sendto() -> object:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            return s.sendto(b"x", ("203.0.113.9", 9))

    async def aclient() -> object:
        return await httpx.AsyncClient().send(httpx.Request("GET", "http://203.0.113.9/"))

    def run_async() -> object:
        import asyncio

        return asyncio.run(aclient())

    return {
        "egress.mairui_get": lambda: egress.mairui_get(),
        "egress._https_get": lambda: egress._https_get("/", ""),
        "socket.connect": inet("connect"),
        "socket.connect_ex": inet("connect_ex"),
        "socket.sendto": sendto,
        "socket.sendmsg": sendmsg,
        "socket.connect#loopback55432": loopback_pg_port,
        "socket.connect#AF_INET6": inet6,
        "socket.connect#AF_UNIX": unix,
        "socket.create_connection": lambda: socket.create_connection(("203.0.113.9", 9)),
        "socket.getaddrinfo": lambda: socket.getaddrinfo("example.invalid", 443),
        "socket.gethostbyname": lambda: socket.gethostbyname("example.invalid"),
        "socket.gethostbyname_ex": lambda: socket.gethostbyname_ex("example.invalid"),
        "socket.getnameinfo": lambda: socket.getnameinfo(("203.0.113.9", 9), 0),
        "http.client.HTTPConnection": lambda: http.client.HTTPConnection("203.0.113.9").connect(),
        "http.client.HTTPSConnection": lambda: http.client.HTTPSConnection("203.0.113.9").connect(),
        "urllib.request.urlopen": lambda: urllib.request.urlopen("http://203.0.113.9/"),  # noqa: S310
        "requests.Session.request": lambda: requests.get("http://203.0.113.9/", timeout=1),
        "httpx.Client.send": lambda: httpx.get("http://203.0.113.9/", timeout=1),
        "httpx.AsyncClient.send": run_async,
    }
