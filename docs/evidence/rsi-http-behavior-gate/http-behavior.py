#!/usr/bin/env python3
"""Observe HTTP/1.1 response and protocol upgrade through the public client API."""
import asyncio
from pathlib import Path
import signal
import sys

sys.path.insert(0, str(Path.cwd()))
from httpcore import AsyncHTTP11Connection, HTTP11Connection, Origin, RemoteProtocolError
from httpcore.backends.mock import AsyncMockStream, MockStream


HOST = Origin(b'https', b'example.test', 443)
URL = 'https://example.test/'
PAYLOAD = b'first upgraded frame'
UPGRADE = b'HTTP/1.1 101 Switching Protocols\r\nConnection: upgrade\r\nUpgrade: goal-check\r\n\r\n'
REQUEST_HEADERS = {'Connection': 'upgrade', 'Upgrade': 'goal-check'}
OK = b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK'


class ClientStalled(Exception):
    """The in-memory stream returned but the client did not finish."""


def interrupt_stall(_signum, _frame):
    raise ClientStalled('client did not return a response from the in-memory stream')


def observe_sync(chunks, headers, status):
    with HTTP11Connection(origin=HOST, stream=MockStream(chunks)) as conn:
        with conn.stream('GET', URL, headers=headers) as response:
            if status == 101:
                payload = response.extensions['network_stream'].read(max_bytes=1024) if response.status == 101 else b''
            else:
                payload = response.read()
            return response.status, payload


async def observe_async(chunks, headers, status):
    async with AsyncHTTP11Connection(origin=HOST, stream=AsyncMockStream(chunks)) as conn:
        async with conn.stream('GET', URL, headers=headers) as response:
            if status == 101:
                payload = await response.extensions['network_stream'].read(max_bytes=1024) if response.status == 101 else b''
            else:
                payload = await response.aread()
            return response.status, payload


def main():
    cases = (
        ('ordinary response', [OK], {}, (200, b'OK')),
        ('upgrade with first bytes in next read', [UPGRADE, PAYLOAD], REQUEST_HEADERS, (101, PAYLOAD)),
    )
    if sys.argv[1:] == ['--coalesced']:
        cases = (('upgrade with first bytes adjacent', [UPGRADE + PAYLOAD], REQUEST_HEADERS, (101, PAYLOAD)),)
    elif sys.argv[1:]:
        raise SystemExit('usage: http-behavior.py [--coalesced]')
    failed = False
    signal.signal(signal.SIGALRM, interrupt_stall)
    for name, chunks, headers, expected in cases:
        for mode in ('sync', 'async'):
            signal.setitimer(signal.ITIMER_REAL, 0.2)
            try:
                if mode == 'sync':
                    observed = observe_sync(list(chunks), headers, expected[0])
                else:
                    observed = asyncio.run(observe_async(list(chunks), headers, expected[0]))
            except (ClientStalled, RemoteProtocolError, KeyError) as exc:
                observed = f'{type(exc).__name__}: {exc}'
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
            if observed == expected:
                print(f'{mode} {name}: PASS')
            else:
                failed = True
                print(f'{mode} {name}: FAIL, expected {expected!r}, got {observed!r}')
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
