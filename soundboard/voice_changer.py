import ctypes
import json
import logging
import math
import os
import queue
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Optional

import numpy as np

from soundboard.config_manager import get_app_root

try:
    from scipy.signal import resample_poly as _scipy_resample_poly
    _HAS_SCIPY = True
except ImportError:
    _HAS_SCIPY = False

try:
    import pyrnnoise as _pyrnnoise
    _HAS_PYRNNOISE = True
except ImportError:
    _pyrnnoise = None
    _HAS_PYRNNOISE = False


def _resample_mono(audio: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
    """Resample 1D float32 mono audio from orig_sr to target_sr."""
    if orig_sr == target_sr or orig_sr <= 0 or target_sr <= 0 or len(audio) == 0:
        return audio.astype(np.float32, copy=False)

    g = math.gcd(int(orig_sr), int(target_sr))
    up = int(target_sr) // g
    down = int(orig_sr) // g

    if _HAS_SCIPY:
        resampled = _scipy_resample_poly(audio.astype(np.float64), up, down)
        return resampled.astype(np.float32)

    old_len = len(audio)
    new_len = max(1, int(round(old_len * target_sr / orig_sr)))
    old_idx = np.linspace(0, old_len - 1, old_len)
    new_idx = np.linspace(0, old_len - 1, new_len)
    return np.interp(new_idx, old_idx, audio).astype(np.float32)


def _send_frame(sock: socket.socket, payload: bytes) -> None:
    """Send a length-prefixed frame (4-byte big-endian uint32 + payload)."""
    header = struct.pack(">I", len(payload))
    sock.sendall(header + payload)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    """Receive exactly n bytes from socket or raise ConnectionError."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Voice engine socket closed by remote host")
        buf.extend(chunk)
    return bytes(buf)


def _recv_frame(sock: socket.socket, max_bytes: int = 16 * 1024 * 1024) -> bytes:
    """Receive a length-prefixed frame from socket."""
    header = _recv_exact(sock, 4)
    (length,) = struct.unpack(">I", header)
    if length <= 0 or length > max_bytes:
        if length == 0:
            return b""
        raise ValueError(f"Frame size {length} exceeds maximum allowed {max_bytes}")
    return _recv_exact(sock, length)


def _get_free_ram_mb() -> float:
    """Return available physical system RAM in megabytes."""
    try:
        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return round(status.ullAvailPhys / (1024.0 * 1024.0), 1)
    except Exception:
        pass
    return 0.0


class VoiceChangerClient:
    """
    Non-blocking TCP client for the MikuBoard RVC voice engine server process.

    Audio callbacks call `convert_chunk()`, which enqueues mic chunks and pulls
    from a double-buffered output queue without ever blocking on network I/O.
    A dedicated background thread batches chunks, performs TCP RPC with the
    voice engine server, and handles crashes / automatic reconnection.
    """

    DEFAULT_BATCH_SAMPLES = 4096
    LOW_LATENCY_BATCH_SAMPLES = 2048

    def __init__(self, host: str = "127.0.0.1", port: int = 50505, engine_script: Optional[str] = None):
        self.host = host
        self.port = int(port)

        project_root = get_app_root()
        self.project_root = project_root
        self.engine_script = engine_script or os.path.join(project_root, "voice_engine", "server.py")
        self.default_python_exe = os.path.join(project_root, "voice_engine", "venv", "Scripts", "python.exe")
        self._log_path = os.path.join(project_root, "voice_engine", "engine.log")

        # Public state properties
        self._is_enabled: bool = False
        self._is_ready: bool = False
        self._latency_ms: float = 0.0
        self._current_voice: str = ""
        self._last_error: Optional[str] = None

        # Saved / desired parameters (re-applied on start/reconnect)
        self._pitch_semitones: int = 12
        self._index_rate: float = 0.0
        self._low_latency: bool = False
        self._f0_method: str = "pm"
        self._chunk_size: int = self.DEFAULT_BATCH_SAMPLES
        self._context_sec: float = 0.25
        self._crossfade_ms: float = 30.0
        self._quality_mode: bool = False
        self._prebuffer_ms: float = 0.0
        self._eff_prebuffer_ms: float = 0.0
        self._max_prebuffer_ms: float = 1200.0
        self._prebuffering: bool = False
        self._need_resume_fade_in: bool = False
        self._has_emitted_audio: bool = False
        self._last_out_tail: np.ndarray = np.empty(0, dtype=np.float32)
        self._engine_too_slow: bool = False
        self._gate_threshold_db: float = -45.0
        self._gate_attack_ms: float = 10.0
        self._gate_hold_ms: float = 150.0
        self._gate_release_ms: float = 100.0
        self._gate_hold_rem_ms: float = 0.0
        self._gate_release_rem_ms: float = 0.0
        self._gate_was_open: bool = False
        self._gate_is_open: bool = False
        self._gate_skipped_total: int = 0
        self._input_level_db: float = -80.0
        self._noise_suppression_enabled: bool = True
        self._denoiser: Any = None
        self._denoiser_sr: int = 0
        self._denoise_ms: float = 0.0
        self._last_voice_name: str = ""
        self._last_voices_dir: str = ""
        self._python_exe: Optional[str] = None

        # Process & sockets
        self._process: Optional[subprocess.Popen] = None
        self._ctrl_lock = threading.RLock()
        self._conv_lock = threading.Lock()
        self._switch_lock = threading.RLock()
        self._worker_lock = threading.Lock()
        self._ctrl_sock: Optional[socket.socket] = None
        self._conv_sock: Optional[socket.socket] = None
        self._paused: bool = False

        # Producer-consumer queues & double-buffer state
        self._in_queue: queue.Queue = queue.Queue(maxsize=128)
        self._out_queue: queue.Queue = queue.Queue(maxsize=64)
        self._out_buf: np.ndarray = np.empty(0, dtype=np.float32)
        self._out_buf_gen: int = 0
        self._generation: int = 0

        # Background worker control
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._stopping = False

        # Live mic diagnostics counters (logged every 5s while VC is ON)
        self._diag_last_ts: float = time.monotonic()
        self._diag_converted_total: int = 0
        self._diag_converted_interval: int = 0
        self._diag_dropped_total: int = 0
        self._diag_dropped_interval: int = 0
        self._diag_underruns_total: int = 0
        self._diag_underruns_interval: int = 0
        self._diag_fallback_dry_total: int = 0
        self._diag_fallback_dry_interval: int = 0
        self._diag_latency_sum_ms: float = 0.0
        self._diag_latency_count: int = 0
        self._diag_pass_latency_sum_ms: float = 0.0
        self._diag_pass_latency_count: int = 0

        # Logger setup
        self._logger = logging.getLogger(f"voice_changer_client.{id(self)}")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        self._file_handler: Optional[logging.FileHandler] = None
        self._ensure_file_handler()

    # --- Properties ---

    @property
    def is_enabled(self) -> bool:
        return self._is_enabled

    @is_enabled.setter
    def is_enabled(self, value: bool) -> None:
        enabled = bool(value)
        if enabled != self._is_enabled:
            self._is_enabled = enabled
            if enabled:
                self._diag_last_ts = time.monotonic()
            else:
                self._clear_audio_buffers()

    @property
    def is_ready(self) -> bool:
        return self._is_ready

    @is_ready.setter
    def is_ready(self, value: bool) -> None:
        self._is_ready = bool(value)

    @property
    def latency_ms(self) -> float:
        return self._latency_ms

    @latency_ms.setter
    def latency_ms(self, value: float) -> None:
        self._latency_ms = float(value)

    @property
    def current_voice(self) -> str:
        return self._current_voice

    @current_voice.setter
    def current_voice(self, value: str) -> None:
        self._current_voice = str(value or "")

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    @property
    def input_level_db(self) -> float:
        return self._input_level_db

    @property
    def gate_is_open(self) -> bool:
        return self._gate_is_open

    @property
    def quality_mode(self) -> bool:
        return self._quality_mode

    @property
    def engine_too_slow(self) -> bool:
        return self._engine_too_slow

    @property
    def eff_prebuffer_ms(self) -> float:
        return self._eff_prebuffer_ms

    def clear_error(self) -> None:
        self._last_error = None

    # --- Logging ---

    def _ensure_file_handler(self) -> None:
        """Attach a FileHandler to E:\\new\\voice_engine\\engine.log if the directory exists."""
        if self._file_handler is not None:
            return
        log_dir = os.path.dirname(self._log_path)
        if os.path.isdir(log_dir):
            try:
                handler = logging.FileHandler(self._log_path, mode="a", encoding="utf-8")
                handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] [client] %(message)s"))
                self._logger.addHandler(handler)
                self._file_handler = handler
            except Exception:
                pass

    def _log(self, level: int, msg: str) -> None:
        self._ensure_file_handler()
        try:
            self._logger.log(level, msg)
        except Exception:
            pass

    def _close_file_handler(self) -> None:
        if self._file_handler is not None:
            try:
                self._logger.removeHandler(self._file_handler)
                self._file_handler.close()
            except Exception:
                pass
            self._file_handler = None

    # --- Lifecycle ---

    def is_installed(self, python_exe: Optional[str] = None) -> bool:
        exe = python_exe or self.default_python_exe
        return os.path.isfile(exe) and os.path.isfile(self.engine_script)

    def start_engine(self, python_exe: Optional[str] = None, _is_reconnect: bool = False) -> bool:
        """Starts the voice engine server process and connects to it."""
        exe = python_exe or self.default_python_exe
        self._python_exe = exe
        if not _is_reconnect:
            self._stopping = False
        elif self._stopping or self._stop_event.is_set():
            return False
        self._ensure_file_handler()

        # 1. Reuse if our managed process is alive and responsive
        if self._process is not None and self._process.poll() is None:
            if self._probe_server(timeout=1.0):
                self._start_worker()
                self._last_error = None
                return True

        # 2. Check if a server is already listening on host:port
        if self._probe_server(timeout=0.5):
            self._log(logging.INFO, f"Connected to existing voice engine at {self.host}:{self.port}")
            self._start_worker()
            self._last_error = None
            return True

        # 3. Validate installation before spawning
        if not os.path.isfile(exe):
            msg = "Voice engine not installed. Run setup_env.bat in E:\\new\\voice_engine\\ first."
            self._last_error = msg
            self._is_ready = False
            self._log(logging.ERROR, f"start_engine failed: python executable missing at {exe}")
            return False

        if not os.path.isfile(self.engine_script):
            msg = f"Voice engine server script not found: {self.engine_script}"
            self._last_error = msg
            self._is_ready = False
            self._log(logging.ERROR, f"start_engine failed: {msg}")
            return False

        cmd = [
            exe,
            self.engine_script,
            "--host",
            self.host,
            "--port",
            str(self.port),
        ]
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        work_dir = os.path.dirname(self.engine_script)

        self._log(logging.INFO, f"Starting voice engine: {' '.join(cmd)}")
        try:
            self._process = subprocess.Popen(
                cmd,
                cwd=work_dir,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except Exception as e:
            self._last_error = f"Failed to launch voice engine: {e}"
            self._is_ready = False
            self._log(logging.ERROR, self._last_error)
            return False

        # Wait up to 20s for socket bind
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if self._stopping:
                return False
            if self._process.poll() is not None:
                rc = self._process.returncode
                self._last_error = f"Voice engine exited during startup (code {rc})"
                self._is_ready = False
                self._log(logging.ERROR, self._last_error)
                self._process = None
                return False
            if self._probe_server(timeout=0.5):
                self._log(logging.INFO, f"Voice engine ready (pid={self._process.pid})")
                self._last_error = None
                self._start_worker()
                return True
            time.sleep(0.1)

        self._last_error = "Voice engine startup timed out"
        self._is_ready = False
        self._log(logging.ERROR, self._last_error)
        self._terminate_process()
        return False

    def stop_engine(self) -> None:
        """Sends stop command and terminates the server process cleanly."""
        self._stopping = True
        self._is_enabled = False
        self._is_ready = False
        self._stop_event.set()
        self._clear_audio_buffers()

        # Best-effort stop command over control socket
        with self._ctrl_lock:
            try:
                if self._ctrl_sock is not None or self._connect_control(timeout=0.5):
                    self._send_control_raw({"cmd": "stop"}, timeout=1.5)
            except Exception:
                pass
            self._close_control_sock()

        self._close_convert_sock()

        if self._worker_thread is not None and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=2.0)
        self._worker_thread = None

        self._terminate_process()
        self._log(logging.INFO, "Voice engine stopped")
        self._close_file_handler()

    def _terminate_process(self) -> None:
        proc = self._process
        self._process = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            except Exception:
                pass
        except Exception:
            pass

    # --- Control Commands ---

    def _probe_server(self, timeout: float = 0.5) -> bool:
        try:
            with self._ctrl_lock:
                if not self._connect_control(timeout=timeout):
                    return False
                resp = self._send_control_raw({"cmd": "get_status"}, timeout=timeout)
                return isinstance(resp, dict) and resp.get("status") == "ok"
        except Exception:
            with self._ctrl_lock:
                self._close_control_sock()
            return False

    def _connect_control(self, timeout: float = 3.0) -> bool:
        if self._ctrl_sock is not None:
            return True
        try:
            sock = socket.create_connection((self.host, self.port), timeout=timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._ctrl_sock = sock
            return True
        except Exception:
            self._ctrl_sock = None
            return False

    def _close_control_sock(self) -> None:
        if self._ctrl_sock is not None:
            try:
                self._ctrl_sock.close()
            except Exception:
                pass
            self._ctrl_sock = None

    def _send_control_raw(self, payload: Dict[str, Any], timeout: float = 10.0) -> Dict[str, Any]:
        if self._ctrl_sock is None:
            if not self._connect_control(timeout=min(timeout, 3.0)):
                raise ConnectionError("Cannot connect to voice engine control socket")
        assert self._ctrl_sock is not None
        self._ctrl_sock.settimeout(timeout)
        _send_frame(self._ctrl_sock, json.dumps(payload).encode("utf-8"))
        resp_bytes = _recv_frame(self._ctrl_sock)
        return json.loads(resp_bytes.decode("utf-8"))

    def _send_control(self, payload: Dict[str, Any], timeout: float = 10.0) -> Dict[str, Any]:
        with self._ctrl_lock:
            for attempt in range(2):
                try:
                    return self._send_control_raw(payload, timeout=timeout)
                except (ConnectionError, BrokenPipeError, ConnectionResetError, TimeoutError, OSError, ValueError) as e:
                    self._close_control_sock()
                    if attempt == 0 and not self._stopping:
                        continue
                    msg = f"Control command '{payload.get('cmd')}' failed: {e}"
                    self._log(logging.ERROR, msg)
                    return {"status": "error", "message": msg}
        return {"status": "error", "message": "Control command failed"}

    def load_voice(self, name: str, voices_dir: str) -> dict:
        """Pause convert stream, drain queues, switch voice safely (90s timeout), and resume."""
        with self._switch_lock:
            self._last_voice_name = name
            self._last_voices_dir = voices_dir
            self._log(logging.INFO, f"Loading voice '{name}' from '{voices_dir}' (pausing convert stream)")

            # 1. Pause convert stream and drain pending buffers BEFORE control RPC
            self._paused = True
            self._is_ready = False
            self._clear_audio_buffers()

            # Wait for any in-flight convert RPC to finish and close convert socket cleanly
            with self._conv_lock:
                self._close_convert_sock()
            self._clear_audio_buffers()

            try:
                resp = self._send_control(
                    {"cmd": "load_voice", "name": name, "voices_dir": voices_dir},
                    timeout=90.0,
                )
                if resp.get("status") == "ok":
                    self._current_voice = name
                    self._last_error = None
                    self._clear_audio_buffers()
                    self._apply_saved_params()
                    self._is_ready = True
                    self._paused = False
                    self._start_worker()
                    self._log(
                        logging.INFO,
                        f"Loaded voice '{name}' (vram_mb={resp.get('vram_mb')}, ram_free_mb={resp.get('ram_free_mb')})",
                    )
                else:
                    self._is_ready = False
                    self._paused = False
                    self._last_error = resp.get("message", f"Failed to load voice '{name}'")
                    self._log(logging.ERROR, f"Failed to load voice '{name}': {self._last_error}")
                return resp
            except Exception as e:
                self._is_ready = False
                self._paused = False
                self._last_error = f"Failed to load voice '{name}': {e}"
                self._log(logging.ERROR, self._last_error)
                return {"status": "error", "message": str(e)}

    def _apply_saved_params(self) -> None:
        """Sync locally configured params to the server."""
        self._send_control({"cmd": "set_chunk_size", "chunk_size": int(self._chunk_size)})
        self._send_control({"cmd": "set_context_sec", "seconds": float(self._context_sec)})
        self._send_control({"cmd": "set_crossfade_ms", "ms": float(self._crossfade_ms)})
        self._send_control({"cmd": "set_pitch", "semitones": int(self._pitch_semitones)})
        self._send_control({"cmd": "set_index_rate", "value": float(self._index_rate)})
        if self._low_latency:
            self._send_control({"cmd": "set_low_latency", "enabled": True})
        self._send_control({"cmd": "set_f0_method", "method": str(self._f0_method or "pm")})

    def set_pitch(self, semitones: int) -> dict:
        self._pitch_semitones = max(-24, min(24, int(semitones)))
        if self._ctrl_sock is None and not self._probe_server(timeout=0.3):
            return {"status": "ok", "deferred": True, "semitones": self._pitch_semitones}
        resp = self._send_control({"cmd": "set_pitch", "semitones": self._pitch_semitones})
        if resp.get("status") != "ok":
            self._log(logging.WARNING, f"set_pitch({self._pitch_semitones}) error: {resp.get('message')}")
        return resp

    def set_index_rate(self, value: float) -> dict:
        self._index_rate = float(value)
        if self._ctrl_sock is None and not self._probe_server(timeout=0.3):
            return {"status": "ok", "deferred": True, "value": self._index_rate}
        return self._send_control({"cmd": "set_index_rate", "value": self._index_rate})

    def set_low_latency(self, enabled: bool) -> dict:
        self._low_latency = bool(enabled)
        if self._ctrl_sock is None and not self._probe_server(timeout=0.3):
            return {"status": "ok", "deferred": True, "enabled": self._low_latency}
        return self._send_control({"cmd": "set_low_latency", "enabled": self._low_latency})

    def set_f0_method(self, method: str) -> dict:
        self._f0_method = str(method)
        if self._ctrl_sock is None and not self._probe_server(timeout=0.3):
            return {"status": "ok", "deferred": True, "method": self._f0_method}
        return self._send_control({"cmd": "set_f0_method", "method": self._f0_method})

    def set_chunk_size(self, chunk_size: int) -> dict:
        self._chunk_size = max(512, min(32768, int(chunk_size)))
        if self._ctrl_sock is None and not self._probe_server(timeout=0.3):
            return {"status": "ok", "deferred": True, "chunk_size": self._chunk_size}
        return self._send_control({"cmd": "set_chunk_size", "chunk_size": self._chunk_size})

    def set_context_sec(self, seconds: float) -> dict:
        self._context_sec = max(0.05, min(2.0, float(seconds)))
        if self._ctrl_sock is None and not self._probe_server(timeout=0.3):
            return {"status": "ok", "deferred": True, "context_sec": self._context_sec}
        return self._send_control({"cmd": "set_context_sec", "seconds": self._context_sec})

    def set_crossfade_ms(self, ms: float) -> dict:
        self._crossfade_ms = max(0.0, min(100.0, float(ms)))
        if self._ctrl_sock is None and not self._probe_server(timeout=0.3):
            return {"status": "ok", "deferred": True, "crossfade_ms": self._crossfade_ms}
        return self._send_control({"cmd": "set_crossfade_ms", "ms": self._crossfade_ms})

    def set_gate_threshold(self, threshold_db: float) -> None:
        self._gate_threshold_db = max(-80.0, min(-10.0, float(threshold_db)))

    def set_noise_suppression(self, enabled: bool) -> None:
        self._noise_suppression_enabled = bool(enabled)

    def set_quality_mode(self, enabled: bool) -> None:
        self._quality_mode = bool(enabled)
        if self._quality_mode:
            if self._prebuffer_ms <= 0.0:
                self._prebuffer_ms = 600.0
            self._eff_prebuffer_ms = self._prebuffer_ms
            self._prebuffering = True
            self._gate_hold_ms = 200.0
            self._gate_release_ms = 150.0
        else:
            self._eff_prebuffer_ms = 0.0
            self._prebuffering = False
            self._gate_hold_ms = 150.0
            self._gate_release_ms = 100.0
        self._has_emitted_audio = False
        self._need_resume_fade_in = False
        self._engine_too_slow = False

    def set_prebuffer_ms(self, ms: float) -> None:
        self._prebuffer_ms = max(0.0, min(1400.0, float(ms)))
        self._max_prebuffer_ms = max(1200.0, self._prebuffer_ms + 400.0)
        if self._quality_mode:
            self._eff_prebuffer_ms = self._prebuffer_ms
            if self._eff_prebuffer_ms > 0.0:
                self._prebuffering = True

    def _apply_noise_suppression(self, batch: np.ndarray, sample_rate: int) -> np.ndarray:
        """Optional lightweight RNNoise denoising before the noise gate."""
        if not self._noise_suppression_enabled or not _HAS_PYRNNOISE or len(batch) == 0:
            self._denoise_ms = 0.0
            return batch
        try:
            t0 = time.perf_counter()
            if self._denoiser is None or self._denoiser_sr != sample_rate:
                self._denoiser = _pyrnnoise.RNNoise(sample_rate=int(sample_rate))
                self._denoiser_sr = int(sample_rate)
            frames = [f for _, f in self._denoiser.denoise_chunk(batch, partial=True)]
            if not frames:
                return batch
            denoised = (np.concatenate(frames, axis=-1).reshape(-1).astype(np.float32)) / 32768.0
            if len(denoised) > len(batch):
                denoised = denoised[:len(batch)]
            elif len(denoised) < len(batch):
                denoised = np.pad(denoised, (0, len(batch) - len(denoised)))
            self._denoise_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return denoised
        except Exception:
            self._denoise_ms = 0.0
            return batch

    def _reset_gate_state(self) -> None:
        self._gate_hold_rem_ms = 0.0
        self._gate_release_rem_ms = 0.0
        self._gate_was_open = False
        self._gate_is_open = False

    def _evaluate_gate(self, batch: np.ndarray, sample_rate: int):
        """
        Evaluate RMS noise gate with attack (10ms), hold (150ms), and release (100ms).
        Returns (gate_open, is_attack, rel_start_gain, rel_end_gain).
        """
        if len(batch) == 0 or sample_rate <= 0:
            self._input_level_db = -80.0
            self._gate_is_open = False
            return False, False, 0.0, 0.0

        rms = float(np.sqrt(np.mean(np.square(batch, dtype=np.float32))))
        level_db = 20.0 * math.log10(max(rms, 1e-4)) if rms > 1e-4 else -80.0
        level_db = max(-80.0, min(0.0, level_db))
        # Smooth meter reading slightly while remaining responsive
        self._input_level_db = 0.4 * self._input_level_db + 0.6 * level_db

        # Threshold <= -79.5 dB effectively disables gating
        if self._gate_threshold_db <= -79.5:
            is_attack = not self._gate_was_open
            self._gate_is_open = True
            return True, is_attack, 1.0, 1.0

        dt_ms = (len(batch) / float(sample_rate)) * 1000.0
        is_above = level_db >= self._gate_threshold_db

        if is_above:
            is_attack = not self._gate_was_open
            self._gate_hold_rem_ms = self._gate_hold_ms
            self._gate_release_rem_ms = self._gate_release_ms
            self._gate_is_open = True
            return True, is_attack, 1.0, 1.0

        # Below threshold: check hold, then release
        if self._gate_hold_rem_ms > 0.0:
            self._gate_hold_rem_ms = max(0.0, self._gate_hold_rem_ms - dt_ms)
            self._gate_is_open = True
            return True, False, 1.0, 1.0

        if self._gate_release_rem_ms > 0.0 and self._gate_was_open:
            rel_total = max(1.0, self._gate_release_ms)
            start_gain = max(0.0, min(1.0, self._gate_release_rem_ms / rel_total))
            self._gate_release_rem_ms = max(0.0, self._gate_release_rem_ms - dt_ms)
            end_gain = max(0.0, min(1.0, self._gate_release_rem_ms / rel_total))
            self._gate_is_open = True
            return True, False, start_gain, end_gain

        self._gate_is_open = False
        return False, False, 0.0, 0.0

    def _apply_segment_fades(
        self,
        audio: np.ndarray,
        sample_rate: int,
        is_attack: bool,
        rel_start_gain: float,
        rel_end_gain: float,
    ) -> np.ndarray:
        """Apply attack fade-in at segment start and release fade-out at segment end."""
        if len(audio) == 0 or sample_rate <= 0:
            return audio
        out = audio
        if is_attack and self._gate_attack_ms > 0.0:
            attack_samples = min(len(out), max(1, int(sample_rate * self._gate_attack_ms / 1000.0)))
            ramp = np.linspace(0.0, 1.0, attack_samples, dtype=np.float32)
            out = out.copy()
            out[:attack_samples] *= ramp
        if rel_start_gain < 0.999 or rel_end_gain < 0.999:
            rel_samples = max(1, int(sample_rate * max(1.0, self._gate_release_ms) / 1000.0))
            fade_n = min(len(out), rel_samples)
            ramp = np.linspace(rel_start_gain, rel_end_gain, fade_n, dtype=np.float32)
            if out is audio:
                out = out.copy()
            out[:fade_n] *= ramp
            if fade_n < len(out):
                out[fade_n:] = rel_end_gain
        return out

    def get_status(self) -> dict:
        return self._send_control({"cmd": "get_status"}, timeout=2.0)

    # --- Real-Time Non-Blocking Audio Conversion ---

    def _clear_audio_buffers(self) -> None:
        self._generation += 1
        self._reset_gate_state()
        self._has_emitted_audio = False
        self._need_resume_fade_in = False
        self._last_out_tail = np.empty(0, dtype=np.float32)
        self._engine_too_slow = False
        self._eff_prebuffer_ms = self._prebuffer_ms if self._quality_mode else 0.0
        self._prebuffering = bool(self._quality_mode and self._eff_prebuffer_ms > 0.0)
        while True:
            try:
                self._in_queue.get_nowait()
            except queue.Empty:
                break
        while True:
            try:
                self._out_queue.get_nowait()
            except queue.Empty:
                break

    def reset_diagnostics(self) -> None:
        """Reset diagnostic counters and clear queued buffers (between sweep runs)."""
        self._clear_audio_buffers()
        self._diag_last_ts = time.monotonic()
        self._diag_converted_total = 0
        self._diag_converted_interval = 0
        self._diag_dropped_total = 0
        self._diag_dropped_interval = 0
        self._diag_underruns_total = 0
        self._diag_underruns_interval = 0
        self._diag_fallback_dry_total = 0
        self._diag_fallback_dry_interval = 0
        self._diag_latency_sum_ms = 0.0
        self._diag_latency_count = 0
        self._diag_pass_latency_sum_ms = 0.0
        self._diag_pass_latency_count = 0

    def get_diagnostics(self) -> Dict[str, Any]:
        """Return a snapshot of diagnostic counters and queue depths."""
        avg_lat = (
            round(self._diag_pass_latency_sum_ms / self._diag_pass_latency_count, 1)
            if self._diag_pass_latency_count > 0
            else round(self._latency_ms, 1)
        )
        return {
            "chunks_converted": self._diag_converted_total,
            "chunks_dropped": self._diag_dropped_total,
            "underruns": self._diag_underruns_total,
            "fallback_to_dry": self._diag_fallback_dry_total,
            "avg_latency_ms": avg_lat,
            "last_latency_ms": round(self._latency_ms, 1),
            "in_queue_depth": self._in_queue.qsize(),
            "out_queue_depth": self._out_queue.qsize(),
            "out_buf_samples": len(self._out_buf),
            "quality_mode": self._quality_mode,
            "eff_prebuffer_ms": round(self._eff_prebuffer_ms, 1),
            "engine_too_slow": self._engine_too_slow,
            "ram_free_mb": _get_free_ram_mb(),
        }

    def _maybe_log_diagnostics(self, force: bool = False) -> None:
        if not self._is_enabled and not force:
            return
        now = time.monotonic()
        if not force and (now - self._diag_last_ts) < 5.0:
            return
        self._diag_last_ts = now

        conv_win = self._diag_converted_interval
        drop_win = self._diag_dropped_interval
        under_win = self._diag_underruns_interval
        dry_win = self._diag_fallback_dry_interval
        lat_sum = self._diag_latency_sum_ms
        lat_cnt = self._diag_latency_count

        self._diag_converted_interval = 0
        self._diag_dropped_interval = 0
        self._diag_underruns_interval = 0
        self._diag_fallback_dry_interval = 0
        self._diag_latency_sum_ms = 0.0
        self._diag_latency_count = 0

        avg_lat = round(lat_sum / lat_cnt, 1) if lat_cnt > 0 else round(self._latency_ms, 1)
        ram_free = _get_free_ram_mb()
        self._log(
            logging.INFO,
            f"Diagnostics | voice={self._current_voice or '-'} f0={self._f0_method} "
            f"index={self._index_rate:.1f} chunk={self.LOW_LATENCY_BATCH_SAMPLES if self._low_latency else self._chunk_size} | "
            f"chunks_converted={conv_win} (total={self._diag_converted_total}) | "
            f"dropped={drop_win} underruns={under_win} | "
            f"fallback_to_dry={dry_win} (total={self._diag_fallback_dry_total}) | "
            f"avg_latency_ms={avg_lat} | "
            f"queue_depth(in={self._in_queue.qsize()}, out={self._out_queue.qsize()}, out_buf={len(self._out_buf)}) | "
            f"ram_free_mb={ram_free}",
        )

    def convert_chunk(self, audio_chunk: np.ndarray, sample_rate: int) -> Optional[np.ndarray]:
        """
        NON-BLOCKING: enqueues mic audio chunk and returns converted audio from the
        double-buffer queue, or None if not ready yet.
        """
        if not self._is_enabled:
            return None
        if self._paused or not self._is_ready:
            self._diag_fallback_dry_total += 1
            self._diag_fallback_dry_interval += 1
            return None
        if audio_chunk is None or audio_chunk.size == 0:
            return None

        try:
            frames = int(audio_chunk.shape[0])
            ndim = audio_chunk.ndim
            channels = int(audio_chunk.shape[1]) if ndim == 2 else 1

            if ndim == 2 and channels >= 2:
                mono = np.mean(audio_chunk[:, :2], axis=1, dtype=np.float32)
            elif ndim == 2:
                mono = np.asarray(audio_chunk[:, 0], dtype=np.float32).copy()
            else:
                mono = np.asarray(audio_chunk, dtype=np.float32).copy()

            gen = self._generation

            # Enqueue input without blocking
            if not self._quality_mode:
                # Fast mode keeps the 16-chunk cap so latency stays minimal
                while self._in_queue.qsize() >= 16:
                    try:
                        self._in_queue.get_nowait()
                        self._diag_dropped_total += 1
                        self._diag_dropped_interval += 1
                    except queue.Empty:
                        break
            else:
                # Quality mode never drops unless emergency limit (128 chunks) is hit
                in_q = self._in_queue.qsize()
                if in_q >= 12:
                    self._engine_too_slow = True
                elif in_q <= 4:
                    self._engine_too_slow = False
            try:
                self._in_queue.put_nowait((mono, int(sample_rate), gen))
            except queue.Full:
                self._diag_dropped_total += 1
                self._diag_dropped_interval += 1
                if self._quality_mode:
                    self._engine_too_slow = True

            # Reset local remainder buffer if voice/generation changed
            if self._out_buf_gen != gen:
                self._out_buf = np.empty(0, dtype=np.float32)
                self._out_buf_gen = gen

            # Drain any newly completed converted blocks from background thread
            while True:
                try:
                    out_gen, out_mono = self._out_queue.get_nowait()
                except queue.Empty:
                    break
                if out_gen == gen and out_mono is not None and len(out_mono) > 0:
                    if len(self._out_buf) == 0:
                        self._out_buf = out_mono
                    else:
                        self._out_buf = np.concatenate((self._out_buf, out_mono))

            # Cap output buffer backlog (preserve full prebuffer in Quality mode)
            eff_chunk = self.LOW_LATENCY_BATCH_SAMPLES if self._low_latency else self._chunk_size
            prebuf_samples = (
                int(round((self._eff_prebuffer_ms / 1000.0) * float(sample_rate)))
                if (self._quality_mode or self._eff_prebuffer_ms > 0.0)
                else 0
            )
            max_buf = (
                max(eff_chunk * 6, prebuf_samples + eff_chunk * 4)
                if self._quality_mode
                else eff_chunk * 4
            )
            if len(self._out_buf) > max_buf:
                self._out_buf = self._out_buf[-max_buf:]
                self._diag_dropped_total += 1
                self._diag_dropped_interval += 1

            # Quality mode jitter buffer / no-dropout underrun handling
            if self._quality_mode or prebuf_samples > 0:
                if self._prebuffering:
                    needed = max(frames, prebuf_samples)
                    if len(self._out_buf) >= needed:
                        self._prebuffering = False
                    else:
                        # Still prebuffering: output silence (do NOT return None -> never fall back to dry mic)
                        if ndim == 2 and channels >= 2:
                            return np.zeros((frames, 2), dtype=np.float32)
                        if ndim == 2:
                            return np.zeros((frames, 1), dtype=np.float32)
                        return np.zeros(frames, dtype=np.float32)

                if len(self._out_buf) < frames:
                    # Underrun in Quality mode: smooth fade-out, re-enter prebuffer, adapt +100 ms
                    self._diag_underruns_total += 1
                    self._diag_underruns_interval += 1
                    fade_out = np.zeros(frames, dtype=np.float32)
                    rem = self._out_buf
                    if len(rem) > 0:
                        take = min(frames, len(rem))
                        fade_out[:take] = rem[:take]
                        ramp = np.linspace(1.0, 0.0, take, dtype=np.float32)
                        fade_out[:take] *= ramp
                    elif len(self._last_out_tail) > 0:
                        fade_n = min(frames, len(self._last_out_tail), max(1, int(sample_rate * 0.005)))
                        last_val = float(self._last_out_tail[-1])
                        fade_out[:fade_n] = last_val * np.linspace(1.0, 0.0, fade_n, dtype=np.float32)
                    self._out_buf = np.empty(0, dtype=np.float32)
                    self._last_out_tail = np.empty(0, dtype=np.float32)
                    self._need_resume_fade_in = True
                    if self._eff_prebuffer_ms < self._max_prebuffer_ms:
                        self._eff_prebuffer_ms = min(self._max_prebuffer_ms, self._eff_prebuffer_ms + 100.0)
                    self._prebuffering = True
                    self._log(
                        logging.WARNING,
                        f"Quality underrun: faded out smoothly, prebuffer raised to {self._eff_prebuffer_ms:.0f} ms",
                    )
                    if ndim == 2 and channels >= 2:
                        return np.column_stack((fade_out, fade_out)).astype(np.float32, copy=False)
                    if ndim == 2:
                        return fade_out.reshape(-1, 1).astype(np.float32, copy=False)
                    return fade_out

                result_mono = self._out_buf[:frames].copy()
                self._out_buf = self._out_buf[frames:]
                if self._need_resume_fade_in:
                    fade_n = min(len(result_mono), max(1, int(sample_rate * 0.005)))
                    result_mono[:fade_n] *= np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
                    self._need_resume_fade_in = False
                self._has_emitted_audio = True
                self._last_out_tail = result_mono[-min(len(result_mono), 240):].copy()
            else:
                if len(self._out_buf) < frames:
                    self._diag_underruns_total += 1
                    self._diag_underruns_interval += 1
                    self._diag_fallback_dry_total += 1
                    self._diag_fallback_dry_interval += 1
                    return None

                result_mono = self._out_buf[:frames]
                self._out_buf = self._out_buf[frames:]

            if ndim == 2 and channels >= 2:
                return np.column_stack((result_mono, result_mono)).astype(np.float32, copy=False)
            if ndim == 2:
                return result_mono.reshape(-1, 1).astype(np.float32, copy=False)
            return result_mono.astype(np.float32, copy=False)
        except Exception:
            return None

    # --- Background Worker & Reconnect ---

    def _start_worker(self) -> None:
        with self._worker_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return
            self._stop_event.clear()
            self._worker_thread = threading.Thread(
                target=self._worker_loop,
                name="VoiceChangerWorker",
                daemon=True,
            )
            self._worker_thread.start()

    def _connect_convert(self, timeout: float = 3.0) -> bool:
        if self._conv_sock is not None:
            return True
        try:
            sock = socket.create_connection((self.host, self.port), timeout=timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(15.0)
            self._conv_sock = sock
            return True
        except Exception:
            self._conv_sock = None
            return False

    def _close_convert_sock(self) -> None:
        if self._conv_sock is not None:
            try:
                self._conv_sock.close()
            except Exception:
                pass
            self._conv_sock = None

    def _worker_loop(self) -> None:
        pending_chunks = []
        pending_samples = 0
        pending_sr = 48000
        pending_gen = self._generation
        reconnect_failures = 0

        while not self._stop_event.is_set():
            self._maybe_log_diagnostics()
            if self._paused or not self._is_enabled or not self._is_ready:
                pending_chunks.clear()
                pending_samples = 0
                self._stop_event.wait(0.02)
                continue

            target_batch = self.LOW_LATENCY_BATCH_SAMPLES if self._low_latency else self._chunk_size

            try:
                mono, sr, gen = self._in_queue.get(timeout=0.05)
                if gen != pending_gen:
                    pending_chunks.clear()
                    pending_samples = 0
                    pending_gen = gen
                pending_chunks.append(mono)
                pending_samples += len(mono)
                pending_sr = sr

                # Drain immediately available chunks up to target_batch
                while pending_samples < target_batch:
                    try:
                        m2, sr2, g2 = self._in_queue.get_nowait()
                        if g2 != pending_gen:
                            pending_chunks = [m2]
                            pending_samples = len(m2)
                            pending_sr = sr2
                            pending_gen = g2
                        else:
                            pending_chunks.append(m2)
                            pending_samples += len(m2)
                            pending_sr = sr2
                    except queue.Empty:
                        break

                if pending_samples < target_batch:
                    continue
            except queue.Empty:
                if pending_samples == 0:
                    continue
                # Flush partial batch if input paused

            batch = pending_chunks[0] if len(pending_chunks) == 1 else np.concatenate(pending_chunks)
            pending_chunks.clear()
            pending_samples = 0

            if pending_gen != self._generation or self._paused or not self._is_enabled or not self._is_ready:
                continue

            if self._quality_mode:
                # Never drop input chunks in Quality mode; slice target_batch and keep remainder
                if len(batch) > target_batch:
                    rem_batch = batch[target_batch:]
                    batch = batch[:target_batch]
                    pending_chunks.append(rem_batch)
                    pending_samples = len(rem_batch)
            else:
                # Keep only the latest window in Fast mode if queue accumulated excessive audio
                if len(batch) > target_batch * 2:
                    batch = batch[-target_batch:]

            # Optional lightweight noise suppression (RNNoise) BEFORE the noise gate
            batch = self._apply_noise_suppression(batch, pending_sr)

            # Noise gate / VAD BEFORE sending to engine: skip GPU conversion when silent
            gate_open, is_attack, rel_start_gain, rel_end_gain = self._evaluate_gate(batch, pending_sr)
            if not gate_open:
                self._gate_was_open = False
                self._gate_skipped_total += 1
                self._latency_ms = 0.0
                if pending_gen == self._generation and not self._paused and self._is_enabled:
                    silent_out = np.zeros(len(batch), dtype=np.float32)
                    if self._out_queue.full():
                        try:
                            self._out_queue.get_nowait()
                        except queue.Empty:
                            pass
                    try:
                        self._out_queue.put_nowait((pending_gen, silent_out))
                    except queue.Full:
                        pass
                continue

            try:
                with self._conv_lock:
                    if self._paused or not self._is_enabled or not self._is_ready or pending_gen != self._generation:
                        continue
                    if not self._connect_convert(timeout=2.0):
                        raise ConnectionError("Could not connect convert socket")

                    assert self._conv_sock is not None
                    t0 = time.perf_counter()
                    header_json = json.dumps({
                        "cmd": "convert",
                        "sample_rate": int(pending_sr),
                        "channels": 1,
                        "samples": int(len(batch)),
                        "reset_context": bool(is_attack and not self._gate_was_open),
                    }).encode("utf-8")
                    pcm_bytes = np.ascontiguousarray(batch, dtype="<f4").tobytes()

                    _send_frame(self._conv_sock, header_json)
                    _send_frame(self._conv_sock, pcm_bytes)

                    resp_raw = _recv_frame(self._conv_sock)
                    resp = json.loads(resp_raw.decode("utf-8"))
                    if resp.get("status") != "ok":
                        err_msg = resp.get("message", "Server returned convert error")
                        self._log(logging.WARNING, f"Convert error: {err_msg}")
                        if "no voice" in err_msg.lower() or "not loaded" in err_msg.lower():
                            self._is_ready = False
                        continue

                    audio_raw = _recv_frame(self._conv_sock)
                rtt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                self._latency_ms = rtt_ms
                self._last_error = None
                self._diag_converted_total += 1
                self._diag_converted_interval += 1
                self._diag_latency_sum_ms += rtt_ms
                self._diag_latency_count += 1
                self._diag_pass_latency_sum_ms += rtt_ms
                self._diag_pass_latency_count += 1
                reconnect_failures = 0

                out_sr = int(resp.get("sample_rate", pending_sr))
                out_audio = np.frombuffer(audio_raw, dtype="<f4").copy()
                if out_sr != pending_sr and len(out_audio) > 0:
                    out_audio = _resample_mono(out_audio, out_sr, pending_sr)
                # Keep converted chunk exact length == input batch length so gated & speech timing never drifts
                if len(out_audio) > len(batch):
                    out_audio = out_audio[:len(batch)]
                elif len(out_audio) < len(batch):
                    out_audio = np.pad(out_audio, (0, len(batch) - len(out_audio)))

                # Apply segment start/end fades (keeps SOLA crossfade intact)
                out_audio = self._apply_segment_fades(
                    out_audio, pending_sr, is_attack, rel_start_gain, rel_end_gain
                )
                self._gate_was_open = True

                if pending_gen == self._generation and not self._paused and self._is_enabled:
                    if self._out_queue.full():
                        try:
                            self._out_queue.get_nowait()
                            self._diag_dropped_total += 1
                            self._diag_dropped_interval += 1
                        except queue.Empty:
                            pass
                    try:
                        self._out_queue.put_nowait((pending_gen, out_audio))
                    except queue.Full:
                        self._diag_dropped_total += 1
                        self._diag_dropped_interval += 1

            except (ConnectionError, BrokenPipeError, ConnectionResetError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as e:
                with self._conv_lock:
                    self._close_convert_sock()
                self._clear_audio_buffers()
                if self._paused or self._stopping or not self._is_enabled:
                    continue

                self._is_ready = False
                self._log(logging.WARNING, f"Convert socket error / bad frame ({e}); reconnecting automatically...")

                # Check if managed process crashed
                if self._process is not None and self._process.poll() is not None:
                    rc = self._process.returncode
                    self._log(logging.ERROR, f"Voice engine process crashed (exit code {rc})")
                    self._process = None

                # Attempt reconnection silently before surfacing an error
                reconnect_failures += 1
                if reconnect_failures > 3:
                    self._last_error = "Engine crashed (reconnect failed)"
                    self._log(logging.ERROR, "Max reconnection attempts (3) reached; falling back to dry mic")
                    self._is_enabled = False
                    continue

                backoff = min(2.0, 0.5 * float(reconnect_failures))
                self._log(logging.INFO, f"Reconnection attempt {reconnect_failures}/3 in {backoff:.1f}s...")
                if self._stop_event.wait(backoff):
                    break

                if self._attempt_reconnect():
                    reconnect_failures = 0
                    self._last_error = None
                    self._log(logging.INFO, "Voice engine reconnected and voice reloaded")
                else:
                    self._log(logging.WARNING, f"Reconnection attempt {reconnect_failures}/3 failed")

    def _attempt_reconnect(self) -> bool:
        if self._stopping or not self._is_enabled:
            return False
        try:
            with self._ctrl_lock:
                self._close_control_sock()
            # Restart process if needed (or reconnect to running server)
            if not self._probe_server(timeout=1.0):
                if not self.start_engine(self._python_exe, _is_reconnect=True):
                    return False

            if self._last_voice_name and self._last_voices_dir:
                resp = self.load_voice(self._last_voice_name, self._last_voices_dir)
                return resp.get("status") == "ok"
            return False
        except Exception as e:
            self._log(logging.ERROR, f"Reconnect error: {e}")
            return False
