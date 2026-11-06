"""The Node facade: one persistent, sandboxed elkjs process speaking JSON lines.

**node runs in a container**: that is the standing supply-chain posture for npm code, and it
applies to elkjs as to any other package. `just elk-image` builds
`infra/elkjs/Containerfile`, which runs `npm ci --ignore-scripts` and the bundle-hash checks at
BUILD time, so a runnable image implies a verified artifact. At run time the worker's container
(`CONTAINER_ARGS`) has its network off, its rootfs read-only, its host mounts empty and its
capabilities dropped: a graph goes in on stdin, geometry comes out on stdout.

| mode                          | runs                       | for                            |
|-------------------------------|----------------------------|--------------------------------|
| default                       | `podman run … IMAGE`       | every machine with Podman      |
| `EFFECTIVE_ELK_HOST=1`        | `node layout_worker.mjs`   | a device without Podman; the   |
|                               | on the host, unsandboxed   | npm graph runs with host       |
|                               |                            | access, an opt-in spelled like |
|                               |                            | `just formal-verify-host`      |

This facade serves tests, snapshots, static export, and server-side rendering. The interactive
dashboard's default path runs the *same* elkjs bundle in a browser Web Worker, consuming the
*same* `envelope()` payload: one layout contract, two execution paths. The pinned
`elk-worker.min.js` hash in `infra/elkjs/PIN.txt` keeps both paths on one engine build.

The rest of the module handles failure around one line of protocol. A request that times out,
breaks protocol or answers out of order kills the process, and the next call starts a fresh one:
a cold start costs less than recovering a worker that holds half a response.
"""

import json
import os
import selectors
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path
from time import monotonic
from typing import Any, Self

from effective.graph.layout.elk import from_elk, to_elk
from effective.graph.layout.model import Geometry, LayoutGraph

IMAGE = "effective-elk:0.12.0"
"""Tagged `<package>:<version>`, matching `infra/elkjs/PIN.txt`. A bump changes the tag, so a
new pin finds no image until `just elk-image` builds one, and `available()` reports the gap."""

INFRA = Path(__file__).resolve().parents[3] / "infra" / "elkjs"
WORKER = INFRA / "layout_worker.mjs"

CONTAINER_ARGS = (
    "run",
    "--rm",
    "-i",
    "--pull=never",  # the image is built locally by `just elk-image`; run time uses that copy
    "--network=none",
    "--read-only",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
)


class ElkLayoutError(RuntimeError):
    """The layout engine failed, timed out, or broke protocol."""


def _host_mode() -> bool:
    return os.environ.get("EFFECTIVE_ELK_HOST", "") not in ("", "0")


def available() -> bool:
    """Whether this machine can lay out a graph: the test skip-gate.

    | mode                   | the answer is whether                                      |
    |------------------------|------------------------------------------------------------|
    | default (container)    | `podman` is on `PATH` and the *pinned image* `IMAGE`       |
    |                        | exists                                                     |
    | `EFFECTIVE_ELK_HOST=1` | `node` is on `PATH`, and the worker script and the         |
    |                        | `elkjs` package are installed under `infra/elkjs`          |

    In the default mode a machine with node installed and no built image answers False and
    skips; the unsandboxed run happens only when `EFFECTIVE_ELK_HOST` asks for it."""
    if _host_mode():
        return (
            shutil.which("node") is not None
            and WORKER.exists()
            and (INFRA / "node_modules" / "elkjs").exists()
        )
    podman = shutil.which("podman")
    if podman is None:
        return False
    probe = subprocess.run([podman, "image", "exists", IMAGE], capture_output=True, check=False)
    return probe.returncode == 0


class ElkJs:
    """A persistent elkjs worker. Use as a context manager, or rely on `close()`.

    One process serves many layouts because process start-up (a container spawn) exceeds a small
    graph's layout time by an order of magnitude. A lock serializes access: the protocol is one
    request per line and one response per line, and two concurrent callers would interleave two
    conversations on one pipe."""

    def __init__(self, *, timeout: float = 10.0, image: str = IMAGE) -> None:
        self.timeout = timeout
        self.image = image
        self._process: subprocess.Popen[bytes] | None = None
        self._stderr: Any = None
        self._buffer = bytearray()
        self._lock = threading.Lock()
        self._next_id = 0

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _command(self) -> list[str]:
        if _host_mode():
            return ["node", str(WORKER)]
        return ["podman", *CONTAINER_ARGS, self.image]

    def _start(self) -> subprocess.Popen[bytes]:
        if self._process is not None and self._process.poll() is None:
            return self._process
        # A file in place of a PIPE: a pipe nobody drains deadlocks a chatty worker. The file
        # lives as long as the process, so it is closed in `close()` instead of a `with` block.
        self._stderr = tempfile.TemporaryFile()  # noqa: SIM115
        self._buffer = bytearray()
        self._process = subprocess.Popen(
            self._command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
        )
        return self._process

    def _diagnostics(self) -> str:
        if self._stderr is None:
            return ""
        try:
            self._stderr.seek(0)
            return self._stderr.read().decode("utf-8", "replace").strip()
        except OSError, ValueError:  # already closed
            return ""

    def close(self) -> None:
        process, self._process = self._process, None
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        for stream in (process.stdin, process.stdout) if process else ():
            if stream is not None:
                stream.close()
        if self._stderr is not None:
            self._stderr.close()
            self._stderr = None

    def _read_line(self, process: subprocess.Popen[bytes], deadline: float) -> bytes:
        """One response line, or a timeout.

        Blocking `readline()` on a pipe waits without a deadline, so a wedged worker would hang
        the caller forever. `selectors` bounds the wait on the calling thread; a reader thread
        would outlive the request it belongs to."""
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while b"\n" not in self._buffer:
                remaining = deadline - monotonic()
                if remaining <= 0 or not selector.select(timeout=remaining):
                    raise TimeoutError("elkjs worker did not answer in time")
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    raise ElkLayoutError(f"elkjs worker exited: {self._diagnostics()}")
                self._buffer.extend(chunk)
        # Keep the remainder: a read can return more than one line, and a dropped tail would
        # desync every later response by one.
        line, _, rest = bytes(self._buffer).partition(b"\n")
        self._buffer = bytearray(rest)
        return line

    def request(self, elk_graph: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
        """One layout round trip: the raw ELK result and the engine version that produced it."""
        with self._lock:
            process = self._start()
            self._next_id += 1
            request_id = str(self._next_id)
            payload = json.dumps({"id": request_id, "graph": elk_graph}) + "\n"
            try:
                assert process.stdin is not None
                process.stdin.write(payload.encode("utf-8"))
                process.stdin.flush()
                line = self._read_line(process, monotonic() + self.timeout)
            except (TimeoutError, BrokenPipeError, OSError) as exc:
                self.close()  # a worker mid-response is worth less than a cold start
                raise ElkLayoutError(f"elkjs layout failed: {exc}") from exc

            try:
                response = json.loads(line)
            except json.JSONDecodeError as exc:
                self.close()
                raise ElkLayoutError(f"elkjs worker broke protocol: {line!r}") from exc

            if (answered := response.get("id")) != request_id:
                self.close()
                raise ElkLayoutError(
                    f"elkjs response out of order: wanted {request_id!r}, got {answered!r}"
                )
            if not response.get("ok"):
                raise ElkLayoutError(f"elkjs layout failed: {response.get('error')}")
            return response["result"], response.get("engine_version")

    def layout(self, graph: LayoutGraph, *, options: Mapping[str, str] | None = None) -> Geometry:
        """`LayoutGraph` → `Geometry`: `to_elk`, one round trip, `from_elk`."""
        result, version = self.request(to_elk(graph, options=options))
        return from_elk(result, engine="elkjs", engine_version=version)


_ENGINE: ElkJs | None = None
_ENGINE_LOCK = threading.Lock()


def engine() -> ElkJs:
    """The process-wide worker: started on first use, reused after.

    A module singleton because the expensive thing is the process, not the object, and every
    caller in one server process wants the same one."""
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is None:
            _ENGINE = ElkJs()
        return _ENGINE


def layout(graph: LayoutGraph, *, options: Mapping[str, str] | None = None) -> Geometry:
    """Lay out a graph on the shared worker."""
    return engine().layout(graph, options=options)


def shutdown() -> None:
    """Stop the shared worker (tests, and a server's lifespan teardown)."""
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is not None:
            _ENGINE.close()
            _ENGINE = None


__all__ = [
    "CONTAINER_ARGS",
    "IMAGE",
    "ElkJs",
    "ElkLayoutError",
    "available",
    "engine",
    "layout",
    "shutdown",
]
