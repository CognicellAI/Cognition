"""Run a bounded command inside an isolated Linux sandbox."""

import asyncio
import contextlib
import os
import signal
from typing import Any


async def _capture(stream: asyncio.StreamReader, limit: int) -> tuple[str, bool]:
    data = bytearray()
    truncated = False
    while chunk := await stream.read(32768):
        available = limit - len(data)
        data.extend(chunk[:available])
        truncated |= len(chunk) > available
    return data.decode("utf-8", errors="replace"), truncated


async def run_command(
    argv: list[str], cwd: str, timeout: float, output_limit: int
) -> dict[str, Any]:
    if not 0 < timeout <= 3600:
        raise ValueError("Invalid command timeout")
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        start_new_session=True,
        env={"HOME": cwd, "PATH": os.defpath, "COGNITION_WORKSPACE_ROOT": cwd},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdout is not None and proc.stderr is not None
    try:
        async with asyncio.timeout(timeout):
            (stdout, out_cut), (stderr, err_cut), code = await asyncio.gather(
                _capture(proc.stdout, output_limit),
                _capture(proc.stderr, output_limit),
                proc.wait(),
            )
            return {
                "stdout": stdout,
                "stderr": stderr,
                "exit_code": code,
                "truncated": out_cut or err_cut,
            }
    except TimeoutError:
        return {
            "stdout": "",
            "stderr": "Command deadline exceeded",
            "exit_code": 124,
            "timed_out": True,
        }
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
