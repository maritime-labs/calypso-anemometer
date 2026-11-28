# -*- coding: utf-8 -*-
# (c) 2022 Andreas Motl <andreas.motl@panodata.org>
# License: GNU Affero General Public License, Version 3
import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from calypso_anemometer.model import BleCharSpec
from calypso_anemometer.util import make_sync, to_json, wait_forever


def test_json_encoder_primitive():
    assert to_json("foobar") == '"foobar"'


def test_json_encoder_object():
    with pytest.raises(TypeError) as ex:
        to_json(object())
    assert ex.match("Object of type object is not JSON serializable")


def test_json_encoder_dataclass():
    assert to_json(BleCharSpec("foo", "12345"), pretty=False) == '{"name": "foo", "uuid": "12345", "decoder": null}'


@pytest.mark.asyncio
async def test_wait_forever(mocker):
    if sys.version_info < (3, 8, 0):
        raise pytest.skip(reason="AsyncMock not supported on Python 3.7")

    from unittest.mock import AsyncMock

    mocker.patch("calypso_anemometer.util.asyncio.wait_for", AsyncMock(return_value=None))

    await wait_forever()


@pytest.mark.skipif(os.name != "posix", reason="POSIX process signals")
@pytest.mark.skipif(sys.version_info < (3, 8), reason="AsyncMock requires Python 3.8")
@pytest.mark.parametrize("stop_signal", [signal.SIGTERM, signal.SIGINT])
def test_cli_signal_disconnects(tmp_path, stop_signal):
    ready = tmp_path / "ready"
    disconnected = tmp_path / "disconnected"
    script = textwrap.dedent(
        """
        import asyncio
        import sys
        from pathlib import Path
        from unittest.mock import AsyncMock, patch
        from calypso_anemometer.cli import cli

        async def start_notify(*args, **kwargs):
            Path(sys.argv[1]).write_text("subscribed")

        async def disconnect(*args, **kwargs):
            await asyncio.sleep(0.01)
            Path(sys.argv[2]).write_text("disconnected")

        with patch("calypso_anemometer.core.BleakClient.connect", AsyncMock()), \
             patch("calypso_anemometer.core.BleakClient.start_notify", side_effect=start_notify), \
             patch("calypso_anemometer.core.BleakClient.disconnect", side_effect=disconnect):
            cli(["read", "--subscribe", "--ble-address=F8:C7:2C:EC:13:D0"])
        """
    )
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", script, str(ready), str(disconnected)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists(), "CLI did not subscribe before the deadline"
        process.send_signal(stop_signal)
        stdout, stderr = process.communicate(timeout=10)
        assert disconnected.exists(), (stdout, stderr)
        assert process.returncode == (128 + signal.SIGTERM if stop_signal == signal.SIGTERM else 1)
        assert "Traceback" not in stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process signals")
@pytest.mark.parametrize("error", [None, ValueError, asyncio.CancelledError])
def test_make_sync_restores_signal_handler(error):
    def previous_handler(signum, frame):
        pass

    original_handler = signal.signal(signal.SIGTERM, previous_handler)

    @make_sync
    async def operation():
        if error is not None:
            raise error()
        return 42

    try:
        if error is None:
            assert operation() == 42
        else:
            with pytest.raises(error):
                operation()
        assert signal.getsignal(signal.SIGTERM) is previous_handler
    finally:
        signal.signal(signal.SIGTERM, original_handler)


def test_make_sync_in_worker_thread():
    @make_sync
    async def operation():
        return 42

    with ThreadPoolExecutor(max_workers=1) as executor:
        assert executor.submit(operation).result(timeout=5) == 42
