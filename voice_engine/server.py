"""Standalone RVC real-time voice conversion TCP server for MikuBoard.

Listens on localhost TCP (default 127.0.0.1:50505) with length-prefixed JSON
control messages and raw float32 PCM audio frames. Optimized for 4 GB VRAM
cards (e.g., GTX 1650): single voice loaded at a time, FP16 by default with
automatic FP32 fallback on error/NaN, and lazy FAISS index loading.
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import glob
import json
import logging
import os
import signal
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import faiss
import numpy as np
import parselmouth
import pyworld
import soxr
import torch
import torch.nn.functional as F
from scipy import signal as scipy_signal

try:
    import psutil
except ImportError:
    psutil = None

import rvc_python
from rvc_python.download_model import download_rvc_models
from rvc_python.lib.infer_pack.models import (
    SynthesizerTrnMs256NSFsid,
    SynthesizerTrnMs256NSFsid_nono,
    SynthesizerTrnMs768NSFsid,
    SynthesizerTrnMs768NSFsid_nono,
)
from rvc_python.lib.rmvpe import RMVPE
from rvc_python.modules.vc.utils import load_hubert

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 50505
DEFAULT_VOICES_DIR = r"D:\voices"
DEFAULT_CHUNK_SIZE = 4096
LOW_LATENCY_CHUNK_SIZE = 2048
DEFAULT_CONTEXT_SEC = 0.25
DEFAULT_CROSSFADE_MS = 30.0
DEFAULT_INDEX_RATE = 0.0
DEFAULT_PITCH_SEMITONES = 12
DEFAULT_F0_METHOD = "pm"
LOW_RAM_WARN_MB = 3072.0
MAX_FRAME_BYTES = 16 * 1024 * 1024  # 16 MB safety cap
VALID_F0_METHODS = ("rmvpe", "pm", "harvest", "crepe")

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_LOG_FILE = BASE_DIR / "engine.log"

# High-pass filter at 48 Hz (16 kHz internal RVC rate) matching RVC pipeline
_HPF_B, _HPF_A = scipy_signal.butter(N=5, Wn=48, btype="high", fs=16000)


def setup_logging(log_file: Path) -> logging.Logger:
    """Configure structured logging to engine.log and stderr."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("voice_engine.server")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if logger.handlers:
        logger.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | [server] | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    fh = logging.FileHandler(str(log_file), mode="a", encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


def get_free_ram_mb() -> float:
    """Return available system RAM in megabytes."""
    if psutil is not None:
        return round(psutil.virtual_memory().available / (1024.0 * 1024.0), 1)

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
    return 0.0


def get_vram_stats_mb(device: str) -> Dict[str, float]:
    """Return allocated, reserved, and total GPU VRAM in MB."""
    if not torch.cuda.is_available() or not device.startswith("cuda"):
        return {"vram_mb": 0.0, "vram_reserved_mb": 0.0, "vram_total_mb": 0.0}
    idx = int(device.split(":")[-1]) if ":" in device else 0
    alloc = torch.cuda.memory_allocated(idx) / (1024.0 * 1024.0)
    reserved = torch.cuda.memory_reserved(idx) / (1024.0 * 1024.0)
    total = torch.cuda.get_device_properties(idx).total_memory / (1024.0 * 1024.0)
    return {
        "vram_mb": round(alloc, 1),
        "vram_reserved_mb": round(reserved, 1),
        "vram_total_mb": round(total, 1),
    }


class _IdleTimeout(Exception):
    """Raised only when socket times out before reading any byte of a frame."""


def _recv_exact(sock: socket.socket, n: int, allow_idle_timeout: bool = False) -> bytes:
    """Receive exactly n bytes from a TCP socket or raise ConnectionError."""
    buf = bytearray(n)
    view = memoryview(buf)
    received = 0
    while received < n:
        try:
            chunk = sock.recv_into(view[received:], n - received)
        except socket.timeout as exc:
            if allow_idle_timeout and received == 0:
                raise _IdleTimeout() from exc
            raise ConnectionError("Socket timed out mid-frame") from exc
        if chunk == 0:
            raise ConnectionError("Socket closed by peer")
        received += chunk
    return bytes(buf)


def recv_frame(sock: socket.socket, allow_idle_timeout: bool = False) -> bytes:
    """Read a 4-byte big-endian length-prefixed payload."""
    header = _recv_exact(sock, 4, allow_idle_timeout=allow_idle_timeout)
    (length,) = struct.unpack(">I", header)
    if length > MAX_FRAME_BYTES:
        raise ValueError(f"Frame length {length} exceeds limit {MAX_FRAME_BYTES}")
    if length == 0:
        return b""
    return _recv_exact(sock, length, allow_idle_timeout=False)


def send_frame(sock: socket.socket, payload: bytes) -> None:
    """Write a 4-byte big-endian length-prefixed payload."""
    header = struct.pack(">I", len(payload))
    sock.sendall(header + payload)


def send_json(sock: socket.socket, obj: Dict[str, Any]) -> None:
    """Serialize obj as UTF-8 JSON and send as a length-prefixed frame."""
    send_frame(sock, json.dumps(obj).encode("utf-8"))


class _HubertConfig:
    """Minimal config object expected by rvc_python.modules.vc.utils.load_hubert."""

    def __init__(self, device: str, is_half: bool) -> None:
        self.device = device
        self.is_half = is_half


class VoiceEngine:
    """Manages RVC model lifecycle, lazy index loading, and chunked inference."""

    def __init__(
        self,
        voices_dir: str,
        chunk_size: int,
        force_fp32: bool,
        logger: logging.Logger,
        context_sec: float = DEFAULT_CONTEXT_SEC,
        crossfade_ms: float = DEFAULT_CROSSFADE_MS,
    ) -> None:
        self.logger = logger
        self.voices_dir = voices_dir
        self.lib_dir = os.path.dirname(os.path.abspath(rvc_python.__file__))

        self.device = "cuda:0" if torch.cuda.is_available() else "cpu"
        self.gpu_name = (
            torch.cuda.get_device_name(0) if self.device.startswith("cuda") else "CPU"
        )
        self.fp16_supported = self.device.startswith("cuda") and not force_fp32
        self.is_half = self.fp16_supported

        # Active conversion parameters
        self.f0_up_key: int = DEFAULT_PITCH_SEMITONES
        self.index_rate: float = DEFAULT_INDEX_RATE
        self.f0_method: str = DEFAULT_F0_METHOD
        self._normal_f0_method: str = DEFAULT_F0_METHOD
        self.chunk_size: int = max(512, int(chunk_size))
        self._normal_chunk_size: int = self.chunk_size
        self.context_sec: float = max(0.05, min(2.0, float(context_sec)))
        self.crossfade_ms: float = max(0.0, min(100.0, float(crossfade_ms)))
        self.low_latency: bool = False
        self.filter_radius: int = 3
        self.protect: float = 0.33
        self.rms_mix_rate: float = 0.25

        # Loaded model state (one voice at a time)
        self.current_voice: Optional[str] = None
        self.current_pth: Optional[str] = None
        self.pending_index_path: str = ""
        self.index: Any = None
        self.big_npy: Optional[np.ndarray] = None
        self.index_loaded: bool = False
        self.index_skipped_reason: Optional[str] = None

        self.hubert_model: Any = None
        self.rmvpe_model: Any = None
        self.net_g: Any = None
        self.cpt: Optional[Dict[str, Any]] = None
        self.tgt_sr: int = 40000
        self.version: str = "v2"
        self.if_f0: int = 1

        # Streaming state (rolling 16 kHz left context, stateful HPF/resample margins, SOLA crossfade)
        self._in_history_16k = np.zeros(0, dtype=np.float32)
        self._in_history_raw = np.zeros(0, dtype=np.float32)
        self._in_history_raw_sr: int = 0
        self._hpf_zi = np.zeros(max(len(_HPF_B), len(_HPF_A)) - 1, dtype=np.float64)
        self._sola_buf = np.zeros(0, dtype=np.float32)
        self._sola_sr: int = 0

        # Cached constant / shape-reusable GPU tensors to avoid per-chunk allocations
        self._sid_t = torch.tensor([0], device=self.device, dtype=torch.long)
        self._plen_cache: Dict[int, torch.Tensor] = {}
        self._mask_cache: Dict[Tuple[int, int], torch.Tensor] = {}

        # Latency metrics
        self.last_latency_ms: float = 0.0
        self.total_latency_ms: float = 0.0
        self.chunks_processed: int = 0

        self.lock = threading.RLock()

        # Ensure base models (hubert_base.pt, rmvpe.pt) exist
        self.logger.info(
            "Initializing VoiceEngine (device=%s, gpu=%s, fp16_try=%s, voices_dir=%s)",
            self.device,
            self.gpu_name,
            self.is_half,
            self.voices_dir,
        )
        download_rvc_models(self.lib_dir)

    def _resolve_voice_files(self, name: str, voices_dir: str) -> Tuple[str, str]:
        """Find the .pth and optional .index file for a voice name."""
        voice_folder = os.path.join(voices_dir, name)
        if not os.path.isdir(voice_folder):
            raise FileNotFoundError(f"Voice folder not found: {voice_folder}")

        pth_files = sorted(glob.glob(os.path.join(voice_folder, "*.pth")))
        if not pth_files:
            raise FileNotFoundError(f"No .pth model file found in {voice_folder}")

        # Prefer file matching folder name
        pth_path = pth_files[0]
        for candidate in pth_files:
            if name.lower() in os.path.basename(candidate).lower():
                pth_path = candidate
                break

        index_files = sorted(glob.glob(os.path.join(voice_folder, "*.index")))
        index_path = ""
        if index_files:
            non_trained = [
                f for f in index_files if "trained" not in os.path.basename(f).lower()
            ]
            pool = non_trained or index_files
            index_path = pool[0]
            for candidate in pool:
                if name.lower() in os.path.basename(candidate).lower():
                    index_path = candidate
                    break

        return pth_path, index_path

    def _reset_stream_state(self) -> None:
        self._in_history_16k = np.zeros(0, dtype=np.float32)
        self._in_history_raw = np.zeros(0, dtype=np.float32)
        self._in_history_raw_sr = 0
        self._hpf_zi = np.zeros(max(len(_HPF_B), len(_HPF_A)) - 1, dtype=np.float64)
        self._sola_buf = np.zeros(0, dtype=np.float32)
        self._sola_sr = 0

    def _unload_voice_only(self) -> None:
        """Free active voice synthesizer and FAISS index, keeping shared base models if compatible."""
        self.current_voice = None
        self.current_pth = None
        self.pending_index_path = ""
        self.index_loaded = False
        self.index_skipped_reason = None

        if self.index is not None:
            del self.index
            self.index = None
        if self.big_npy is not None:
            del self.big_npy
            self.big_npy = None
        if self.net_g is not None:
            del self.net_g
            self.net_g = None
        if self.cpt is not None:
            del self.cpt
            self.cpt = None

        self._reset_stream_state()
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    def unload_all(self) -> None:
        """Unload voice, HuBERT, RMVPE, and index, freeing all GPU memory."""
        with self.lock:
            self._unload_voice_only()
            if self.hubert_model is not None:
                del self.hubert_model
                self.hubert_model = None
            if self.rmvpe_model is not None:
                del self.rmvpe_model
                self.rmvpe_model = None
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            self.logger.info("Unloaded all models; %s", get_vram_stats_mb(self.device))

    def _ensure_hubert(self) -> None:
        if self.hubert_model is None:
            t0 = time.perf_counter()
            self.hubert_model = load_hubert(
                _HubertConfig(self.device, self.is_half), self.lib_dir
            )
            self.logger.info(
                "Loaded HuBERT (is_half=%s) in %.1f ms",
                self.is_half,
                (time.perf_counter() - t0) * 1000.0,
            )

    def _ensure_rmvpe(self) -> None:
        if self.rmvpe_model is None:
            t0 = time.perf_counter()
            rmvpe_path = os.path.join(self.lib_dir, "base_model", "rmvpe.pt")
            self.rmvpe_model = RMVPE(
                rmvpe_path, is_half=self.is_half, device=self.device
            )
            self.logger.info(
                "Loaded RMVPE (is_half=%s) in %.1f ms",
                self.is_half,
                (time.perf_counter() - t0) * 1000.0,
            )

    def _instantiate_net_g(self, pth_path: str) -> None:
        """Load RVC .pth checkpoint into synthesizer network on target device."""
        cpt = torch.load(pth_path, map_location="cpu")
        config = list(cpt["config"])
        config[-3] = cpt["weight"]["emb_g.weight"].shape[0]
        tgt_sr = int(config[-1])
        version = str(cpt.get("version", "v2"))
        if_f0 = int(cpt.get("f0", 1))

        synthesizer_cls = {
            ("v1", 1): SynthesizerTrnMs256NSFsid,
            ("v1", 0): SynthesizerTrnMs256NSFsid_nono,
            ("v2", 1): SynthesizerTrnMs768NSFsid,
            ("v2", 0): SynthesizerTrnMs768NSFsid_nono,
        }.get((version, if_f0), SynthesizerTrnMs768NSFsid)

        net_g = synthesizer_cls(*config, is_half=self.is_half)
        if hasattr(net_g, "enc_q"):
            del net_g.enc_q
        net_g.load_state_dict(cpt["weight"], strict=False)
        net_g.eval().to(self.device)
        net_g = net_g.half() if self.is_half else net_g.float()

        self.cpt = cpt
        self.net_g = net_g
        self.tgt_sr = tgt_sr
        self.version = version
        self.if_f0 = if_f0

    def _run_sanity_pass(self) -> None:
        """Run a short forward pass to verify FP16/FP32 produces finite audio."""
        test_16k = np.sin(2.0 * np.pi * 220.0 * np.arange(3200) / 16000.0).astype(
            np.float32
        ) * 0.2
        out = self._infer_16k(test_16k, use_index=False, f0_override="rmvpe")
        if out.size == 0 or not np.isfinite(out).all():
            raise RuntimeError("RVC inference produced non-finite (NaN/Inf) output")

    def _fallback_to_fp32(self, reason: str) -> None:
        """Switch engine to FP32 and reload base models + current voice if loaded."""
        self.logger.warning(
            "FP16 failed on %s (%s); falling back to FP32", self.gpu_name, reason
        )
        pth_path = self.current_pth
        voice_name = self.current_voice
        pending_index = self.pending_index_path

        if self.hubert_model is not None:
            del self.hubert_model
            self.hubert_model = None
        if self.rmvpe_model is not None:
            del self.rmvpe_model
            self.rmvpe_model = None
        if self.net_g is not None:
            del self.net_g
            self.net_g = None
        if self.cpt is not None:
            del self.cpt
            self.cpt = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

        self.fp16_supported = False
        self.is_half = False
        self._ensure_hubert()
        if pth_path:
            self._instantiate_net_g(pth_path)
            self.current_voice = voice_name
            self.current_pth = pth_path
            self.pending_index_path = pending_index

    def load_voice(self, name: str, voices_dir: Optional[str] = None) -> Dict[str, Any]:
        """Load a voice .pth (and register .index for lazy load), freeing previous voice first."""
        vdir = voices_dir or self.voices_dir
        with self.lock:
            t_start = time.perf_counter()
            self.logger.info("Loading voice '%s' from '%s'", name, vdir)

            # Free previous voice before loading next
            self._unload_voice_only()

            pth_path, index_path = self._resolve_voice_files(name, vdir)
            ram_free_mb = get_free_ram_mb()

            warning_msg: Optional[str] = None
            if index_path:
                index_size_mb = os.path.getsize(index_path) / (1024.0 * 1024.0)
                if self.index_rate > 0.0 and not self.low_latency and ram_free_mb < LOW_RAM_WARN_MB:
                    warning_msg = (
                        f"Low free RAM ({ram_free_mb:.0f} MB < {LOW_RAM_WARN_MB:.0f} MB) "
                        f"for index '{os.path.basename(index_path)}' ({index_size_mb:.0f} MB)"
                    )
                    self.logger.warning(warning_msg)
            else:
                index_size_mb = 0.0

            self._ensure_hubert()
            self._instantiate_net_g(pth_path)
            self.current_voice = name
            self.current_pth = pth_path
            self.pending_index_path = index_path
            self.index_loaded = False
            self.index_skipped_reason = None

            # Verify FP16 works on this GPU; fall back to FP32 automatically if needed
            if self.is_half:
                try:
                    self._run_sanity_pass()
                except Exception as exc:
                    self._fallback_to_fp32(str(exc))
                    self._run_sanity_pass()

            vram = get_vram_stats_mb(self.device)
            ram_free_after = get_free_ram_mb()
            elapsed_ms = round((time.perf_counter() - t_start) * 1000.0, 1)

            self.logger.info(
                "Loaded voice '%s' (version=%s, tgt_sr=%d, fp16=%s, vram_mb=%.1f, "
                "ram_free_mb=%.1f, index='%s' [%.0f MB, lazy], elapsed=%.1f ms)",
                name,
                self.version,
                self.tgt_sr,
                self.is_half,
                vram["vram_mb"],
                ram_free_after,
                os.path.basename(index_path) if index_path else "none",
                index_size_mb,
                elapsed_ms,
            )

            resp: Dict[str, Any] = {
                "status": "ok",
                "voice": name,
                "version": self.version,
                "tgt_sr": self.tgt_sr,
                "fp16": self.is_half,
                "vram_mb": vram["vram_mb"],
                "vram_reserved_mb": vram["vram_reserved_mb"],
                "ram_free_mb": ram_free_after,
                "index_file": os.path.basename(index_path) if index_path else None,
                "load_ms": elapsed_ms,
            }
            if warning_msg:
                resp["warning"] = warning_msg
            return resp

    def _ensure_index_loaded(self) -> None:
        """Lazily load FAISS index on first convert when not in low-latency mode."""
        if (
            self.index_loaded
            or self.low_latency
            or self.index_rate <= 0.0
            or not self.pending_index_path
            or self.index_skipped_reason is not None
        ):
            return

        if not os.path.isfile(self.pending_index_path):
            self.index_skipped_reason = "Index file missing"
            return

        index_size_mb = os.path.getsize(self.pending_index_path) / (1024.0 * 1024.0)
        ram_free_mb = get_free_ram_mb()
        if ram_free_mb < LOW_RAM_WARN_MB:
            self.logger.warning(
                "Free RAM is %.1f MB (< %.0f MB) while lazy-loading index '%s' (%.1f MB)",
                ram_free_mb,
                LOW_RAM_WARN_MB,
                os.path.basename(self.pending_index_path),
                index_size_mb,
            )

        # Avoid hard OOM crash if available RAM cannot hold the index
        min_safe_mb = max(512.0, index_size_mb * 1.05)
        if ram_free_mb > 0 and ram_free_mb < min_safe_mb:
            self.index_skipped_reason = (
                f"Skipped index: free RAM {ram_free_mb:.0f} MB < required {min_safe_mb:.0f} MB"
            )
            self.logger.error(self.index_skipped_reason)
            return

        t0 = time.perf_counter()
        try:
            idx = faiss.read_index(self.pending_index_path)
            big_npy = idx.reconstruct_n(0, idx.ntotal)
            self.index = idx
            self.big_npy = big_npy
            self.index_loaded = True
            self.logger.info(
                "Lazy-loaded FAISS index '%s' (ntotal=%d, %.1f ms, ram_free_mb=%.1f)",
                os.path.basename(self.pending_index_path),
                idx.ntotal,
                (time.perf_counter() - t0) * 1000.0,
                get_free_ram_mb(),
            )
        except Exception as exc:
            self.index_skipped_reason = f"Failed to load index: {exc}"
            self.logger.exception("Failed to lazy-load FAISS index")

    def _compute_f0(
        self, x_16k: np.ndarray, p_len: int, method: str
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Extract quantized coarse F0 and continuous F0 at 100 Hz frame rate."""
        window = 160
        f0_min = 50.0
        f0_max = 1100.0
        f0_mel_min = 1127.0 * np.log(1.0 + f0_min / 700.0)
        f0_mel_max = 1127.0 * np.log(1.0 + f0_max / 700.0)

        if method == "pm":
            time_step = window / 16000.0
            f0 = (
                parselmouth.Sound(x_16k.astype(np.float64), 16000.0)
                .to_pitch_ac(
                    time_step=time_step,
                    voicing_threshold=0.6,
                    pitch_floor=f0_min,
                    pitch_ceiling=f0_max,
                )
                .selected_array["frequency"]
            )
            pad_size = (p_len - len(f0) + 1) // 2
            if pad_size > 0 or p_len - len(f0) - pad_size > 0:
                left = max(0, pad_size)
                right = max(0, p_len - len(f0) - left)
                f0 = np.pad(f0, [[left, right]], mode="constant")
        elif method == "harvest":
            f0, t = pyworld.harvest(
                x_16k.astype(np.float64),
                fs=16000,
                f0_ceil=f0_max,
                f0_floor=f0_min,
                frame_period=10.0,
            )
            f0 = pyworld.stonemask(x_16k.astype(np.float64), f0, t, 16000)
            if self.filter_radius > 2 and len(f0) >= 3:
                f0 = scipy_signal.medfilt(f0, 3)
        elif method == "crepe":
            import torchcrepe

            audio_t = torch.tensor(np.copy(x_16k))[None].float()
            f0_t, pd_t = torchcrepe.predict(
                audio_t,
                16000,
                window,
                f0_min,
                f0_max,
                "tiny" if self.low_latency else "full",
                batch_size=512,
                device=self.device,
                return_periodicity=True,
            )
            pd_t = torchcrepe.filter.median(pd_t, 3)
            f0_t = torchcrepe.filter.mean(f0_t, 3)
            f0_t[pd_t < 0.1] = 0
            f0 = f0_t[0].cpu().numpy()
        else:
            # Default: rmvpe
            self._ensure_rmvpe()
            f0 = self.rmvpe_model.infer_from_audio(x_16k, thred=0.03)

        f0 = np.asarray(f0, dtype=np.float32)[:p_len]
        if len(f0) < p_len:
            f0 = np.pad(f0, (0, p_len - len(f0)), mode="edge")

        if self.f0_up_key != 0:
            f0 = f0 * (2.0 ** (self.f0_up_key / 12.0))

        f0_bak = f0.copy()
        f0_mel = 1127.0 * np.log(1.0 + f0 / 700.0)
        nonzero = f0_mel > 0
        f0_mel[nonzero] = (f0_mel[nonzero] - f0_mel_min) * 254.0 / (
            f0_mel_max - f0_mel_min
        ) + 1.0
        f0_mel[f0_mel <= 1.0] = 1.0
        f0_mel[f0_mel > 255.0] = 255.0
        f0_coarse = np.rint(f0_mel).astype(np.int64)
        return f0_coarse, f0_bak

    def _infer_16k(
        self,
        audio_16k: np.ndarray,
        use_index: bool = True,
        f0_override: Optional[str] = None,
    ) -> np.ndarray:
        """Run HuBERT -> optional FAISS index -> F0 -> net_g on a 16 kHz mono float32 window."""
        window = 160
        p_len = audio_16k.shape[0] // window
        if p_len <= 0:
            return np.zeros(0, dtype=np.float32)

        # Normalize peak only if clipping
        peak = float(np.abs(audio_16k).max())
        if peak > 0.95:
            audio_16k = (audio_16k / (peak / 0.95)).astype(np.float32)

        pitch_t = None
        pitchf_t = None
        method = f0_override or self.f0_method
        if self.if_f0 == 1:
            f0_coarse, f0_bak = self._compute_f0(audio_16k, p_len, method)
            pitch_t = torch.from_numpy(f0_coarse).to(self.device).unsqueeze(0).long()
            pitchf_t = torch.from_numpy(f0_bak).to(self.device).unsqueeze(0).float()

        feats = torch.from_numpy(audio_16k).to(self.device)
        feats = feats.half() if self.is_half else feats.float()
        feats = feats.view(1, -1)
        shape_key = (int(feats.shape[0]), int(feats.shape[1]))
        padding_mask = self._mask_cache.get(shape_key)
        if padding_mask is None:
            if len(self._mask_cache) >= 32:
                self._mask_cache.clear()
            padding_mask = torch.zeros(shape_key, dtype=torch.bool, device=self.device)
            self._mask_cache[shape_key] = padding_mask

        inputs = {
            "source": feats,
            "padding_mask": padding_mask,
            "output_layer": 9 if self.version == "v1" else 12,
        }

        index_active = bool(
            use_index
            and not self.low_latency
            and self.index is not None
            and self.big_npy is not None
            and self.index_rate > 0.0
        )

        with torch.inference_mode():
            logits = self.hubert_model.extract_features(**inputs)
            feats = (
                self.hubert_model.final_proj(logits[0])
                if self.version == "v1"
                else logits[0]
            )

            # Protect-blend is a no-op when FAISS index is inactive because feats0 == feats
            feats0 = (
                feats.clone()
                if (index_active and self.protect < 0.5 and pitch_t is not None and pitchf_t is not None)
                else None
            )

            if index_active:
                npy = feats[0].detach().cpu().numpy().astype(np.float32, copy=False)
                score, ix = self.index.search(npy, k=8)
                weight = np.square(1.0 / np.maximum(score, 1e-12))
                weight /= np.maximum(weight.sum(axis=1, keepdims=True), 1e-12)
                npy_blend = np.sum(
                    self.big_npy[ix] * np.expand_dims(weight, axis=2), axis=1
                )
                npy_t = torch.from_numpy(npy_blend).unsqueeze(0).to(self.device)
                if self.is_half:
                    npy_t = npy_t.half()
                feats = npy_t * self.index_rate + (1.0 - self.index_rate) * feats

            feats = F.interpolate(feats.permute(0, 2, 1), scale_factor=2).permute(
                0, 2, 1
            )
            if feats0 is not None:
                feats0 = F.interpolate(
                    feats0.permute(0, 2, 1), scale_factor=2
                ).permute(0, 2, 1)

            if feats.shape[1] < p_len:
                p_len = feats.shape[1]
                if pitch_t is not None and pitchf_t is not None:
                    pitch_t = pitch_t[:, :p_len]
                    pitchf_t = pitchf_t[:, :p_len]

            if feats0 is not None and pitchf_t is not None:
                pitchff = pitchf_t.clone()
                pitchff[pitchf_t > 0] = 1.0
                pitchff[pitchf_t < 1] = self.protect
                pitchff = pitchff.unsqueeze(-1)
                feats = feats * pitchff + feats0 * (1.0 - pitchff)
                feats = feats.to(feats0.dtype)

            p_len_t = self._plen_cache.get(p_len)
            if p_len_t is None:
                if len(self._plen_cache) >= 32:
                    self._plen_cache.clear()
                p_len_t = torch.tensor([p_len], device=self.device, dtype=torch.long)
                self._plen_cache[p_len] = p_len_t
            if pitch_t is not None and pitchf_t is not None:
                audio_out = self.net_g.infer(feats, p_len_t, pitch_t, pitchf_t, self._sid_t)[
                    0
                ][0, 0]
            else:
                audio_out = self.net_g.infer(feats, p_len_t, self._sid_t)[0][0, 0]

            return audio_out.detach().cpu().float().numpy()

    def _convert_single_chunk(self, mono_in: np.ndarray, sample_rate: int) -> np.ndarray:
        """Convert one chunk using configurable rolling left-context and SOLA overlap crossfade."""
        n_in = len(mono_in)
        if n_in == 0:
            return np.zeros(0, dtype=np.float32)

        # Reset raw margin if sample rate changed
        if self._in_history_raw_sr != sample_rate:
            self._in_history_raw = np.zeros(0, dtype=np.float32)
            self._in_history_raw_sr = sample_rate

        # Convert input chunk to 16 kHz using a continuous tail margin to avoid FIR startup dips
        if sample_rate != 16000:
            resample_q = "LQ" if self.low_latency else "MQ"
            raw_margin_len = min(len(self._in_history_raw), 240 if sample_rate % 100 == 0 else 0)
            if raw_margin_len > 0:
                res_in = np.concatenate([self._in_history_raw[-raw_margin_len:], mono_in])
                res_16k = soxr.resample(res_in, sample_rate, 16000, quality=resample_q).astype(
                    np.float32, copy=False
                )
                skip_16k = int(round(raw_margin_len * 16000.0 / float(sample_rate)))
                x_new_16k = res_16k[skip_16k:]
            else:
                x_new_16k = soxr.resample(
                    mono_in, sample_rate, 16000, quality=resample_q
                ).astype(np.float32, copy=False)
        else:
            x_new_16k = mono_in.astype(np.float32, copy=False)

        self._in_history_raw = (
            np.concatenate([self._in_history_raw, mono_in])[-480:].copy()
        )

        # Continuous stateful high-pass filter at 48 Hz (zero chunk-boundary transients)
        if len(x_new_16k) > 0:
            x_new_filt, self._hpf_zi = scipy_signal.lfilter(
                _HPF_B, _HPF_A, x_new_16k, zi=self._hpf_zi
            )
            x_new_16k = x_new_filt.astype(np.float32, copy=False)

        fade_len = int(round(self.crossfade_ms * sample_rate / 1000.0)) if self.crossfade_ms > 0 else 0
        sola_search = int(round(0.010 * sample_rate)) if fade_len > 0 else 0
        # Ensure rolling 16 kHz context covers configured context_sec AND at least overlap + search window
        min_ctx_sec = max(self.context_sec, (self.crossfade_ms / 1000.0) + 0.05)
        ctx_16k_target = max(1600, int(round((min_ctx_sec * 16000.0) / 160.0)) * 160)

        if len(self._in_history_16k) < ctx_16k_target:
            pad_needed = ctx_16k_target - len(self._in_history_16k)
            hist_16k = np.concatenate(
                [np.zeros(pad_needed, dtype=np.float32), self._in_history_16k]
            )
        else:
            hist_16k = self._in_history_16k[-ctx_16k_target:]

        # Small 20 ms right-side reflect pad only to stabilize end STFT/F0 frame (not sliced as output)
        right_pad_16k = 320
        combined_16k = np.concatenate([hist_16k, x_new_16k])
        pad_tail = (
            x_new_16k[-min(len(x_new_16k), right_pad_16k) :][::-1]
            if len(x_new_16k) > 0
            else np.zeros(0, dtype=np.float32)
        )
        if len(pad_tail) < right_pad_16k:
            pad_tail = np.pad(pad_tail, (0, right_pad_16k - len(pad_tail)), mode="constant")
        padded_16k = np.concatenate([combined_16k, pad_tail])

        # Align total length to 160-sample frames
        rem = len(padded_16k) % 160
        if rem != 0:
            padded_16k = np.pad(padded_16k, (0, 160 - rem), mode="constant")

        # Update rolling 16 kHz history for next chunk
        self._in_history_16k = combined_16k[-ctx_16k_target:].copy()

        # Run RVC (with automatic FP32 fallback if FP16 fails or outputs NaN)
        try:
            out_tgt = self._infer_16k(padded_16k, use_index=not self.low_latency)
            if out_tgt.size == 0 or not np.isfinite(out_tgt).all():
                raise RuntimeError("Non-finite output during convert")
        except Exception as exc:
            if self.is_half:
                self._fallback_to_fp32(str(exc))
                out_tgt = self._infer_16k(padded_16k, use_index=not self.low_latency)
            else:
                raise

        frames_hist = len(hist_16k) // 160
        tgt_per_frame = self.tgt_sr // 100
        start_tgt = frames_hist * tgt_per_frame
        expected_new_tgt = int(round(n_in * self.tgt_sr / float(sample_rate)))
        end_tgt = min(len(out_tgt), start_tgt + expected_new_tgt)

        has_sola_prev = (
            fade_len > 0
            and len(self._sola_buf) == fade_len
            and self._sola_sr == sample_rate
        )
        fade_tgt = int(round(fade_len * self.tgt_sr / float(sample_rate))) if has_sola_prev else 0
        search_tgt = int(round(sola_search * self.tgt_sr / float(sample_rate))) if has_sola_prev else 0

        slice_start_tgt = max(0, start_tgt - fade_tgt - search_tgt)
        # Extra left margin for soxr FIR warm-up so chunk head has no edge dip
        resamp_margin_tgt = min(slice_start_tgt, 4 * tgt_per_frame)
        seg_tgt = out_tgt[slice_start_tgt - resamp_margin_tgt : end_tgt]

        if self.tgt_sr != sample_rate and len(seg_tgt) > 0:
            resample_q = "LQ" if self.low_latency else "MQ"
            seg_all = soxr.resample(
                seg_tgt, self.tgt_sr, sample_rate, quality=resample_q
            ).astype(np.float32, copy=False)
            margin_out = int(round(resamp_margin_tgt * float(sample_rate) / float(self.tgt_sr)))
            seg_out = seg_all[margin_out:]
        else:
            seg_out = seg_tgt[resamp_margin_tgt:].astype(np.float32, copy=False)

        if fade_len == 0:
            if len(seg_out) < n_in:
                seg_out = np.pad(seg_out, (0, n_in - len(seg_out)), mode="constant")
            out_chunk = seg_out[:n_in].copy()
            self._sola_buf = np.zeros(0, dtype=np.float32)
            self._sola_sr = sample_rate
        elif has_sola_prev:
            # seg_out covers [start - fade - search_avail .. start + n_in]
            min_needed = fade_len + n_in
            if len(seg_out) < min_needed:
                seg_out = np.pad(seg_out, (0, min_needed - len(seg_out)), mode="constant")
            search_avail = min(sola_search, max(0, len(seg_out) - min_needed))

            # SOLA phase alignment: find best cross-correlation offset inside [0..search_avail]
            if search_avail > 0 and float(np.max(np.abs(self._sola_buf))) > 1e-5:
                cand = seg_out[: fade_len + search_avail]
                cor_num = np.correlate(cand, self._sola_buf, mode="valid")
                win_sq = np.convolve(
                    cand * cand, np.ones(fade_len, dtype=np.float32), mode="valid"
                )
                scores = cor_num / np.sqrt(np.maximum(win_sq, 1e-12))
                offset = int(np.argmax(scores))
            else:
                offset = search_avail

            # Cosine-squared crossfade between previous tail and aligned current head
            t = np.linspace(0.0, np.pi * 0.5, fade_len, dtype=np.float32)
            fade_in = np.sin(t) ** 2
            fade_out = np.cos(t) ** 2
            blended_head = self._sola_buf * fade_out + seg_out[offset : offset + fade_len] * fade_in

            body = np.concatenate([blended_head, seg_out[offset + fade_len :]])
            if len(body) < n_in + fade_len:
                body = np.pad(body, (0, n_in + fade_len - len(body)), mode="constant")
            out_chunk = body[:n_in].copy()
            self._sola_buf = body[n_in : n_in + fade_len].copy()
            self._sola_sr = sample_rate
        else:
            # Priming initial SOLA delay buffer (hold trailing fade_len samples for chunk 1)
            if len(seg_out) < n_in:
                seg_out = np.pad(seg_out, (0, n_in - len(seg_out)), mode="constant")
            seg_new = seg_out[:n_in]
            if self._sola_sr != sample_rate:
                self._sola_buf = np.zeros(0, dtype=np.float32)
                self._sola_sr = sample_rate
            if len(self._sola_buf) + len(seg_new) >= fade_len:
                combined_init = np.concatenate([self._sola_buf, seg_new])
                emit_len = len(combined_init) - fade_len
                pad_front = max(0, n_in - emit_len)
                out_chunk = np.concatenate(
                    [np.zeros(pad_front, dtype=np.float32), combined_init[:emit_len]]
                )[:n_in].copy()
                self._sola_buf = combined_init[-fade_len:].copy()
            else:
                self._sola_buf = np.concatenate([self._sola_buf, seg_new]).copy()
                out_chunk = np.zeros(n_in, dtype=np.float32)

        # Soft clip safety
        peak = float(np.abs(out_chunk).max()) if out_chunk.size > 0 else 0.0
        if peak > 0.99:
            out_chunk = np.tanh(out_chunk).astype(np.float32)

        return out_chunk

    def convert(
        self, audio_bytes: bytes, sample_rate: int, channels: int = 1, reset_context: bool = False
    ) -> Tuple[np.ndarray, float]:
        """Convert raw float32 PCM audio bytes and return (mono_float32_out, latency_ms)."""
        with self.lock:
            if self.net_g is None or self.current_voice is None:
                raise RuntimeError("No voice loaded")
            if reset_context:
                self._reset_stream_state()

            t0 = time.perf_counter()
            self._ensure_index_loaded()

            arr = np.frombuffer(audio_bytes, dtype="<f4")
            if channels == 2 and len(arr) >= 2:
                arr = arr.reshape(-1, 2).mean(axis=1)
            mono = np.ascontiguousarray(arr, dtype=np.float32)

            if len(mono) == 0:
                return np.zeros(0, dtype=np.float32), 0.0

            # If caller sends a long buffer (e.g. full test clip), stream through chunk_size slices
            if len(mono) > self.chunk_size * 2:
                pieces = []
                step = self.chunk_size
                for start in range(0, len(mono), step):
                    pieces.append(
                        self._convert_single_chunk(mono[start : start + step], sample_rate)
                    )
                out_audio = np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32)
            else:
                out_audio = self._convert_single_chunk(mono, sample_rate)

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self.last_latency_ms = latency_ms
            self.total_latency_ms += latency_ms
            self.chunks_processed += 1
            return out_audio, latency_ms

    def set_pitch(self, semitones: int) -> Dict[str, Any]:
        with self.lock:
            self.f0_up_key = max(-24, min(24, int(semitones)))
            self.logger.info("Set pitch semitones=%d", self.f0_up_key)
            return {"status": "ok", "semitones": self.f0_up_key}

    def set_index_rate(self, value: float) -> Dict[str, Any]:
        with self.lock:
            self.index_rate = max(0.0, min(1.0, float(value)))
            self.logger.info("Set index_rate=%.2f", self.index_rate)
            return {"status": "ok", "index_rate": self.index_rate}

    def set_low_latency(self, enabled: bool) -> Dict[str, Any]:
        with self.lock:
            enabled_b = bool(enabled)
            if enabled_b and not self.low_latency:
                self._normal_f0_method = self.f0_method
                self._normal_chunk_size = self.chunk_size
                self.low_latency = True
                self.chunk_size = LOW_LATENCY_CHUNK_SIZE
                self.f0_method = "pm"
            elif not enabled_b and self.low_latency:
                self.low_latency = False
                self.chunk_size = self._normal_chunk_size
                self.f0_method = self._normal_f0_method
            self.logger.info(
                "Set low_latency=%s (chunk_size=%d, f0_method=%s, skip_index=%s)",
                self.low_latency,
                self.chunk_size,
                self.f0_method,
                self.low_latency,
            )
            return {
                "status": "ok",
                "low_latency": self.low_latency,
                "chunk_size": self.chunk_size,
                "f0_method": self.f0_method,
            }

    def set_f0_method(self, method: str) -> Dict[str, Any]:
        method_l = str(method).strip().lower()
        if method_l not in VALID_F0_METHODS:
            return {
                "status": "error",
                "message": f"Unsupported f0_method '{method}'. Valid: {VALID_F0_METHODS}",
            }
        with self.lock:
            self.f0_method = method_l
            if not self.low_latency:
                self._normal_f0_method = method_l
            self.logger.info("Set f0_method=%s", self.f0_method)
            return {"status": "ok", "f0_method": self.f0_method}

    def set_chunk_size(self, chunk_size: int) -> Dict[str, Any]:
        with self.lock:
            clamped = max(512, min(32768, int(chunk_size)))
            self.chunk_size = clamped
            if not self.low_latency:
                self._normal_chunk_size = clamped
            self.logger.info("Set chunk_size=%d", self.chunk_size)
            return {"status": "ok", "chunk_size": self.chunk_size}

    def set_context_sec(self, seconds: float) -> Dict[str, Any]:
        with self.lock:
            self.context_sec = max(0.05, min(2.0, float(seconds)))
            self.logger.info("Set context_sec=%.3f", self.context_sec)
            return {"status": "ok", "context_sec": self.context_sec}

    def set_crossfade_ms(self, ms: float) -> Dict[str, Any]:
        with self.lock:
            self.crossfade_ms = max(0.0, min(100.0, float(ms)))
            self._sola_buf = np.zeros(0, dtype=np.float32)
            self._sola_sr = 0
            self.logger.info("Set crossfade_ms=%.1f", self.crossfade_ms)
            return {"status": "ok", "crossfade_ms": self.crossfade_ms}

    def get_status(self) -> Dict[str, Any]:
        with self.lock:
            vram = get_vram_stats_mb(self.device)
            avg_ms = (
                round(self.total_latency_ms / self.chunks_processed, 2)
                if self.chunks_processed > 0
                else 0.0
            )
            return {
                "status": "ok",
                "voice": self.current_voice,
                "device": self.device,
                "gpu_name": self.gpu_name,
                "fp16": self.is_half,
                "vram_mb": vram["vram_mb"],
                "vram_reserved_mb": vram["vram_reserved_mb"],
                "vram_total_mb": vram["vram_total_mb"],
                "ram_free_mb": get_free_ram_mb(),
                "pitch": self.f0_up_key,
                "index_rate": self.index_rate,
                "f0_method": self.f0_method,
                "low_latency": self.low_latency,
                "chunk_size": self.chunk_size,
                "context_sec": self.context_sec,
                "crossfade_ms": self.crossfade_ms,
                "index_loaded": self.index_loaded,
                "last_latency_ms": self.last_latency_ms,
                "avg_latency_ms": avg_ms,
                "chunks_processed": self.chunks_processed,
            }


class VoiceServer:
    """Multi-client TCP server dispatching protocol commands to VoiceEngine."""

    def __init__(
        self,
        host: str,
        port: int,
        engine: VoiceEngine,
        logger: logging.Logger,
    ) -> None:
        self.host = host
        self.port = port
        self.engine = engine
        self.logger = logger
        self.stop_event = threading.Event()
        self.server_sock: Optional[socket.socket] = None

    def _handle_client(self, conn: socket.socket, addr: Tuple[str, int]) -> None:
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(30.0)
        except OSError:
            pass

        self.logger.debug("Client connected from %s:%s", addr[0], addr[1])
        try:
            while not self.stop_event.is_set():
                try:
                    raw = recv_frame(conn, allow_idle_timeout=True)
                except _IdleTimeout:
                    continue
                except (ConnectionError, ValueError):
                    break

                try:
                    req = json.loads(raw.decode("utf-8"))
                except Exception as exc:
                    send_json(conn, {"status": "error", "message": f"Invalid JSON: {exc}"})
                    continue

                cmd = str(req.get("cmd", "")).strip()
                if cmd == "convert":
                    try:
                        audio_bytes = recv_frame(conn)
                    except (ConnectionError, ValueError):
                        break
                    sr = int(req.get("sample_rate", 48000))
                    channels = int(req.get("channels", 1))
                    reset_ctx = bool(req.get("reset_context", False))
                    try:
                        out_audio, lat_ms = self.engine.convert(
                            audio_bytes, sample_rate=sr, channels=channels, reset_context=reset_ctx
                        )
                        out_bytes = np.ascontiguousarray(out_audio, dtype="<f4").tobytes()
                        send_json(
                            conn,
                            {
                                "status": "ok",
                                "sample_rate": sr,
                                "samples": int(len(out_audio)),
                                "latency_ms": lat_ms,
                            },
                        )
                        send_frame(conn, out_bytes)
                    except Exception as exc:
                        self.logger.warning("convert failed: %s", exc)
                        send_json(conn, {"status": "error", "message": str(exc)})
                elif cmd == "load_voice":
                    name = str(req.get("name", "")).strip()
                    vdir = req.get("voices_dir")
                    if not name:
                        send_json(
                            conn, {"status": "error", "message": "Missing voice name"}
                        )
                        continue
                    try:
                        resp = self.engine.load_voice(name, voices_dir=vdir)
                        send_json(conn, resp)
                    except Exception as exc:
                        self.logger.exception("load_voice('%s') failed", name)
                        send_json(conn, {"status": "error", "message": str(exc)})
                elif cmd == "set_pitch":
                    send_json(
                        conn, self.engine.set_pitch(int(req.get("semitones", 0)))
                    )
                elif cmd == "set_index_rate":
                    send_json(
                        conn, self.engine.set_index_rate(float(req.get("value", DEFAULT_INDEX_RATE)))
                    )
                elif cmd == "set_low_latency":
                    send_json(
                        conn,
                        self.engine.set_low_latency(bool(req.get("enabled", False))),
                    )
                elif cmd == "set_f0_method":
                    send_json(
                        conn,
                        self.engine.set_f0_method(str(req.get("method", "rmvpe"))),
                    )
                elif cmd == "set_chunk_size":
                    send_json(
                        conn,
                        self.engine.set_chunk_size(
                            int(req.get("chunk_size", DEFAULT_CHUNK_SIZE))
                        ),
                    )
                elif cmd == "set_context_sec":
                    send_json(
                        conn,
                        self.engine.set_context_sec(
                            float(req.get("seconds", DEFAULT_CONTEXT_SEC))
                        ),
                    )
                elif cmd == "set_crossfade_ms":
                    send_json(
                        conn,
                        self.engine.set_crossfade_ms(
                            float(req.get("ms", DEFAULT_CROSSFADE_MS))
                        ),
                    )
                elif cmd == "get_status":
                    send_json(conn, self.engine.get_status())
                elif cmd == "stop":
                    self.logger.info("Received 'stop' command; shutting down")
                    self.engine.unload_all()
                    send_json(conn, {"status": "ok"})
                    self.shutdown()
                    break
                else:
                    send_json(
                        conn,
                        {"status": "error", "message": f"Unknown command: '{cmd}'"},
                    )
        except Exception as exc:
            self.logger.warning("Client handler error (%s:%s): %s", addr[0], addr[1], exc)
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def shutdown(self) -> None:
        self.stop_event.set()
        if self.server_sock is not None:
            try:
                self.server_sock.close()
            except OSError:
                pass

    def serve_forever(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.port))
        sock.listen(16)
        sock.settimeout(0.5)
        self.server_sock = sock

        self.logger.info("Voice engine listening on %s:%d", self.host, self.port)
        try:
            while not self.stop_event.is_set():
                try:
                    conn, addr = sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                t = threading.Thread(
                    target=self._handle_client, args=(conn, addr), daemon=True
                )
                t.start()
        finally:
            self.engine.unload_all()
            try:
                sock.close()
            except OSError:
                pass
            self.logger.info("Voice engine server exited")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MikuBoard RVC Voice Engine Server")
    parser.add_argument(
        "--host",
        default=os.environ.get("VOICE_ENGINE_HOST", DEFAULT_HOST),
        help="TCP bind host (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("VOICE_ENGINE_PORT", DEFAULT_PORT)),
        help="TCP bind port (default: 50505)",
    )
    parser.add_argument(
        "--voices-dir",
        default=os.environ.get("VOICE_ENGINE_VOICES_DIR", DEFAULT_VOICES_DIR),
        help="Default voices directory (default: D:\\voices)",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE,
        help="Default chunk size in samples (default: 4096)",
    )
    parser.add_argument(
        "--context-sec",
        type=float,
        default=DEFAULT_CONTEXT_SEC,
        help="Rolling left-context duration in seconds (default: 0.5)",
    )
    parser.add_argument(
        "--crossfade-ms",
        type=float,
        default=DEFAULT_CROSSFADE_MS,
        help="Overlap crossfade length in milliseconds (default: 30.0)",
    )
    parser.add_argument(
        "--log-file",
        default=str(DEFAULT_LOG_FILE),
        help="Log file path (default: E:\\new\\voice_engine\\engine.log)",
    )
    parser.add_argument(
        "--fp32",
        action="store_true",
        help="Force FP32 precision instead of probing FP16 first",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logger = setup_logging(Path(args.log_file))

    engine = VoiceEngine(
        voices_dir=args.voices_dir,
        chunk_size=args.chunk_size,
        force_fp32=args.fp32,
        logger=logger,
        context_sec=args.context_sec,
        crossfade_ms=args.crossfade_ms,
    )
    server = VoiceServer(args.host, args.port, engine, logger)

    def _handle_sig(_signum: int, _frame: Any) -> None:
        logger.info("Signal received; stopping voice engine")
        server.shutdown()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
