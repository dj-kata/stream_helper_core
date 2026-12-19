"""Windows Spout texture capture using SpoutGL and a Qt offscreen surface.

The native setup and texture-read sequence is adapted from dj-kata/sdvx_helper
and dj-kata/inf_daken_counter_obsw under Apache-2.0 (see _licenses).
"""

from __future__ import annotations

import ctypes
import logging
import math
import platform
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from numpy import uint8
    from numpy.typing import NDArray

logger = logging.getLogger(__name__)

_GL_TEXTURE_2D = 0x0DE1
_GL_RGBA = 0x1908
_GL_UNSIGNED_BYTE = 0x1401
_GL_TEXTURE_MIN_FILTER = 0x2801
_GL_TEXTURE_MAG_FILTER = 0x2800
_GL_LINEAR = 0x2601


class SpoutUnavailableError(RuntimeError):
    """The native Spout backend or a required capability is unavailable."""


def _dependencies() -> tuple[Any, Any, Any, Any, Any, Any]:
    if (
        sys.platform != "win32"
        or platform.machine() != "AMD64"
        or sys.implementation.name != "cpython"
        or not (3, 11) <= sys.version_info[:2] < (3, 14)
    ):
        raise SpoutUnavailableError("Spout requires Windows x64 and CPython 3.11–3.13.")
    try:
        import numpy
        import SpoutGL
        from PySide6.QtCore import QThread
        from PySide6.QtGui import QGuiApplication, QOffscreenSurface, QOpenGLContext
    except (ImportError, OSError) as exc:
        raise SpoutUnavailableError(
            f"Could not load Spout dependencies; install stream-helper-core[spout]: {exc}"
        ) from exc
    return numpy, SpoutGL, QGuiApplication, QThread, QOffscreenSurface, QOpenGLContext


@dataclass(frozen=True)
class SpoutStatus:
    connected: bool = False
    senders: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True, eq=False)
class FrameSample:
    rgb: NDArray[uint8]
    generation: int
    sequence: int
    completed_ns: int
    fallback: bool


class SpoutReceiver:
    """Keep the latest full-size RGB frame from a named Windows Spout sender.

    Start and stop on the Qt GUI thread, after creating a QGuiApplication.
    Frame reads, the status property and the optional callback are worker-safe.
    The application owns scaling, capture policy, and its status UI.
    """

    def __init__(
        self,
        sender_name: str,
        *,
        on_frame: Callable[[NDArray[uint8]], None] | None = None,
        on_sample: Callable[[FrameSample], None] | None = None,
        rgb_converter: Callable[[NDArray[uint8]], NDArray[uint8]] | None = None,
        read_interval: float = 0.0,
        retry_interval: float = 2.0,
        frame_timeout: float = 5.0,
    ):
        if not sender_name.strip():
            raise ValueError("sender_name must not be blank")
        if retry_interval <= 0 or frame_timeout <= 0:
            raise ValueError("retry_interval and frame_timeout must be positive")
        self._sender_name = sender_name
        if on_sample is not None and on_frame is not None:
            raise ValueError("Choose either on_sample or on_frame")
        self._on_sample = on_sample
        self._on_frame = on_frame
        self._converter = rgb_converter
        self._retry_interval = retry_interval
        self._frame_timeout = frame_timeout
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._owner: int | None = None
        self._backend: _QtBackend | None = None
        self._status = SpoutStatus()
        self._generation = self._sequence = 0
        self._next_callback_log = 0.0
        self._sample: FrameSample | None = None
        self.read_interval = read_interval

    @property
    def read_interval(self) -> float:
        with self._lock:
            return self._interval

    @read_interval.setter
    def read_interval(self, seconds: float) -> None:
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("read_interval must be finite and nonnegative")
        with self._lock:
            self._interval = seconds

    @property
    def latest_sample(self) -> FrameSample | None:
        with self._lock:
            return self._sample

    @staticmethod
    def check_dependencies() -> None:
        """Raise SpoutUnavailableError if the native dependencies cannot load."""
        _dependencies()

    @property
    def status(self) -> SpoutStatus:
        with self._lock:
            return self._status

    @property
    def latest_frame(self) -> NDArray[uint8] | None:
        """A read-only H×W×3 uint8 array, or None until a frame is available."""
        sample = self.latest_sample
        return sample.rgb if sample is not None else None

    def _check_owner(self) -> None:
        if self._owner is not None and self._owner != threading.get_ident():
            raise RuntimeError("Start and stop SpoutReceiver on its Qt GUI thread.")

    def start(self) -> bool:
        """Start receiving (or return False if already started)."""
        self._check_owner()
        if self._thread is not None:
            if self._stop.is_set():
                raise RuntimeError("Complete stop() before restarting SpoutReceiver.")
            return False
        backend = _QtBackend()
        self._stop.clear()
        thread = threading.Thread(
            target=self._run, args=(backend,), name="stream-helper-spout", daemon=True,
        )
        self._owner = threading.get_ident()
        self._backend = backend
        self._thread = thread
        try:
            thread.start()
        except BaseException:
            self._thread = None
            self._backend = None
            self._owner = None
            backend.close()
            raise
        return True

    def stop(self, timeout: float = 1.0) -> bool:
        """Stop and release the surface; on timeout, call stop() again."""
        self._check_owner()
        if self._thread is None:
            return True
        with self._lock:
            self._stop.set()
        self._thread.join(timeout)
        if self._thread.is_alive():
            return False
        if self._backend is not None:
            self._backend.close()
        self._thread = None
        self._backend = None
        self._owner = None
        self._publish(SpoutStatus())
        return True

    def _publish(
        self, status: SpoutStatus, frame: NDArray[uint8] | None = None,
        *, invalidate: bool = False, completed_ns: int = 0, fallback: bool = False,
    ) -> FrameSample | None:
        # Admission and stop share one lock. join waits for admitted callbacks.
        with self._lock:
            if status.connected and self._stop.is_set():
                return None
            if invalidate or (status.connected and not self._status.connected):
                self._generation += 1
                self._sequence = 0
                self._sample = None
            self._status = status
            if not status.connected:
                self._sample = None
            if frame is None:
                return None
            self._sequence += 1
            self._sample = FrameSample(
                frame, self._generation, self._sequence, completed_ns, fallback,
            )
            return self._sample

    def _run(self, backend: _QtBackend) -> None:
        while not self._stop.is_set():
            try:
                with backend.open(self._sender_name) as session:
                    self._receive(session)
            except Exception as exc:
                if not self._stop.is_set():
                    logger.debug("Spout receive failed; retrying", exc_info=True)
                    self._publish(SpoutStatus(error=str(exc)))
            if self._stop.wait(self._retry_interval):
                break
        self._publish(SpoutStatus())

    def _receive(self, session: _NativeSession) -> None:
        if self._converter is not None:
            session.set_converter(self._converter)
        last_success = time.monotonic()
        next_sender_check = 0.0
        status = SpoutStatus(error=self.status.error)
        while not self._stop.is_set():
            now = time.monotonic()
            connected, received, frame = session.poll(read_interval=self.read_interval)
            completed_ns = time.perf_counter_ns() if frame is not None else 0
            if self._stop.is_set():
                return
            invalidate = getattr(session, "invalidated", False) is True
            if not connected:
                if status.connected or now >= next_sender_check:
                    status = SpoutStatus(senders=session.senders(), error=status.error)
                    self._publish(status)
                    next_sender_check = now + 1.0
                self._stop.wait(0.05)
                continue
            if not status.connected:
                last_success = now
            if received and not invalidate:
                last_success = now
            elif now - last_success >= self._frame_timeout:
                raise TimeoutError(
                    f"No Spout texture received for {self._frame_timeout:g} seconds "
                    f"({session.diagnostics})."
                )
            status = SpoutStatus(connected=True, error=None if frame is not None else status.error)
            sample = self._publish(
                status, frame, invalidate=invalidate, completed_ns=completed_ns,
                fallback=getattr(session, "fallback", False) is True,
            )
            if sample is not None:
                if self._on_frame is not None or self._on_sample is not None:
                    try:
                        if self._on_sample is not None:
                            self._on_sample(sample)
                        elif self._on_frame is not None:
                            self._on_frame(sample.rgb)
                    except Exception:
                        if now >= self._next_callback_log:
                            logger.exception(
                                "Spout callback failed generation=%d sequence=%d",
                                self._generation, self._sequence,
                            )
                            self._next_callback_log = now + 5
                    else:
                        self._next_callback_log = 0.0
            if not self._stop.is_set():
                if received:
                    session.wait()
                else:
                    self._stop.wait(0.01)


class _QtBackend:
    def __init__(self):
        (
            self._numpy, self._spout, app_class, thread_class, surface_class,
            self._context_class,
        ) = _dependencies()
        app = app_class.instance()
        if not isinstance(app, app_class) or thread_class.currentThread() != app.thread():
            raise SpoutUnavailableError(
                "Start Spout on the Qt GUI thread with a QGuiApplication."
            )
        self._surface = surface_class()
        self._surface.create()
        if not self._surface.isValid():
            self.close()
            raise SpoutUnavailableError("Could not create a Qt offscreen surface.")

    def close(self) -> None:
        self._surface.destroy()

    @contextmanager
    def open(self, sender_name: str) -> Iterator[_NativeSession]:
        context = self._context_class()
        context.setFormat(self._surface.format())
        if not context.create() or not context.makeCurrent(self._surface):
            raise SpoutUnavailableError("Could not create or activate the OpenGL context.")
        try:
            with _Texture(ctypes.WinDLL("opengl32"), self._numpy) as texture:
                with self._spout.SpoutReceiver() as receiver:
                    receiver.setReceiverName(sender_name)
                    yield _NativeSession(receiver, texture, sender_name)
        finally:
            context.doneCurrent()


class _Texture:
    def __init__(self, gl: Any, numpy: Any):
        self.gl = gl
        self._numpy = numpy
        self.converter = None
        self._pixels: Any = None
        self.id = ctypes.c_uint()
        uint, sint = ctypes.c_uint, ctypes.c_int
        bindings = (
            (gl.glGenTextures, [sint, ctypes.POINTER(uint)]),
            (gl.glDeleteTextures, [sint, ctypes.POINTER(uint)]),
            (gl.glBindTexture, [uint, uint]),
            (gl.glTexParameteri, [uint, uint, sint]),
            (gl.glTexImage2D, [uint, sint, sint, sint, sint, sint, uint, uint, ctypes.c_void_p]),
            (gl.glGetTexImage, [uint, sint, uint, uint, ctypes.c_void_p]),
        )
        for function, argtypes in bindings:
            function.argtypes = argtypes
            function.restype = None

    def __enter__(self) -> _Texture:
        self.gl.glGenTextures(1, ctypes.byref(self.id))
        if not self.id.value:
            raise RuntimeError("Could not allocate an OpenGL texture.")
        try:
            self._bind()
            for param in (_GL_TEXTURE_MIN_FILTER, _GL_TEXTURE_MAG_FILTER):
                self.gl.glTexParameteri(_GL_TEXTURE_2D, param, _GL_LINEAR)
            self.resize(1, 1)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self.gl.glDeleteTextures(1, ctypes.byref(self.id))

    def _bind(self) -> None:
        self.gl.glBindTexture(_GL_TEXTURE_2D, self.id.value)

    def resize(self, width: int, height: int) -> None:
        self._bind()
        self.gl.glTexImage2D(
            _GL_TEXTURE_2D, 0, _GL_RGBA, width, height, 0, _GL_RGBA, _GL_UNSIGNED_BYTE, None,
        )
        self._pixels = self._numpy.empty((height, width, 4), dtype=self._numpy.uint8)

    def read_rgb(self) -> NDArray[uint8]:
        self._bind()
        self.gl.glGetTexImage(
            _GL_TEXTURE_2D, 0, _GL_RGBA, _GL_UNSIGNED_BYTE,
            self._pixels.ctypes.data_as(ctypes.c_void_p),
        )
        # Copy: the next texture read must not mutate an already published frame.
        if self.converter is None:
            frame = self._pixels[:, :, :3].copy()
        else:
            frame = self.converter(self._pixels)
            np = self._numpy
            if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
                    or frame.shape != (*self._pixels.shape[:2], 3)):
                raise ValueError("rgb_converter must return H×W×3 uint8")
            if not frame.flags.owndata or not frame.flags.c_contiguous or np.shares_memory(
                frame, self._pixels
            ):
                frame = frame.copy(order="C")
        frame.setflags(write=False)
        return frame


class _NativeSession:
    def __init__(self, receiver: Any, texture: _Texture, sender_name: str):
        self._receiver = receiver
        self._texture = texture
        self._sender_name = sender_name
        self._last_read_ns: int | None = None
        self._pending_new = False
        self._size: tuple[int, int] | None = None
        self._last_receive: tuple[bool, bool, bool, int, int] | None = None

    @property
    def diagnostics(self) -> str:
        if self._last_receive is None:
            return "no samples"
        result, new, updated, width, height = self._last_receive
        return f"receiveTexture={result}, isFrameNew={new}, isUpdated={updated}, size={width}x{height}"

    def set_converter(self, converter: Callable) -> None:
        self._texture.converter = converter

    def _reset_read(self) -> None:
        self._pending_new = False
        self._last_read_ns = None

    def poll(
        self, read_due: bool | None = None, *, read_interval: float = 0.0,
    ) -> tuple[bool, bool, NDArray[uint8] | None]:
        self.invalidated = False
        receiver = self._receiver
        result = bool(receiver.receiveTexture(self._texture.id.value, _GL_TEXTURE_2D, False, 0))
        if not receiver.isConnected():
            self._reset_read()
            self._size = None
            return False, False, None
        width, height = int(receiver.getSenderWidth()), int(receiver.getSenderHeight())
        updated, new = bool(receiver.isUpdated()), bool(receiver.isFrameNew())
        self._last_receive = (result, new, updated, width, height)
        if width <= 0 or height <= 0:
            self.invalidated = self._size is not None
            self._reset_read()
            self._size = None
            return True, False, None
        size = (width, height)
        if updated or size != self._size:
            self._reset_read()
            self.invalidated = True
            self._texture.resize(*size)
            self._size = size
            return True, result, None
        self._pending_new |= result and new
        if not result:
            return True, False, None

        # receiveTexture can block. Pace successful read starts, not poll starts.
        start_ns = time.monotonic_ns()
        elapsed = (math.inf if self._last_read_ns is None
                   else (start_ns - self._last_read_ns) / 1_000_000_000)
        if read_due is None:
            read_due = elapsed >= 0.1
        if elapsed < read_interval or not (read_due or self._pending_new):
            return True, True, None
        self.fallback = not self._pending_new
        frame = self._texture.read_rgb()
        self._last_read_ns = start_ns
        self._pending_new = False
        return True, True, frame

    def wait(self) -> None:
        self._receiver.waitFrameSync(self._sender_name, 16)

    def senders(self) -> tuple[str, ...]:
        return tuple(str(name) for name in self._receiver.getSenderList())
