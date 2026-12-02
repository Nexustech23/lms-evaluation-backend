"""Opt-in pytest plugin: -p tests.report_offline_guard. Never uses a real DB/API."""
import ipaddress
import socket

import httpx
import pytest
import requests


def pytest_collection_modifyitems(items):
    requiring_database = [item.nodeid for item in items if 'test_db' in item.fixturenames]
    if requiring_database:
        raise pytest.UsageError('Offline report verification refuses real test_db fixtures: ' + ', '.join(requiring_database))


@pytest.fixture(autouse=True)
def offline_report_guard(monkeypatch):
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def allowed(sock, address):
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            return True
        try:
            return ipaddress.ip_address(address[0]).is_loopback
        except ValueError:
            return False

    def connect(sock, address):
        # Local socket pairs are needed by Windows asyncio. Real Mongo fixtures
        # are refused at collection and all HTTP transports are denied below.
        if not allowed(sock, address):
            raise AssertionError('External network disabled in offline report verification')
        return original_connect(sock, address)

    def connect_ex(sock, address):
        if not allowed(sock, address):
            raise AssertionError('External network disabled in offline report verification')
        return original_connect_ex(sock, address)

    def forbidden(*args, **kwargs):
        raise AssertionError('Real HTTP/paid API traffic disabled in offline report verification')

    async def forbidden_async(*args, **kwargs):
        forbidden()

    monkeypatch.setattr(socket.socket, 'connect', connect)
    monkeypatch.setattr(socket.socket, 'connect_ex', connect_ex)
    monkeypatch.setattr(requests.Session, 'request', forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', forbidden_async)
