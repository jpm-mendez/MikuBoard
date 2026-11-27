"""Standalone end-to-end test script for MikuBoard Voice Engine.

Starts server.py, loads each voice sequentially (miku_default, miku_mellow,
miku_power), streams a 3-second test WAV in chunks, saves converted outputs to
E:\\new\\voice_engine\\test_output\\{voice_name}_out.wav, prints per-chunk latency
and VRAM usage, and cleanly stops the server.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import soundfile as sf

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SERVER = BASE_DIR / "server.py"
DEFAULT_TEST_WAV = BASE_DIR / "test.wav"
DEFAULT_OUT_DIR = BASE_DIR / "test_output"
DEFAULT_VOICES_DIR = r"D:\voices"
VOICES_TO_TEST = ["miku_default", "miku_mellow", "miku_power"]


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray(n)
    view = memoryview(buf)
    got = 0
    while got < n:
        chunk = sock.recv_into(view[got:], n - got)
        if chunk == 0:
            raise ConnectionError("Server closed connection")
        got += chunk
    return bytes(buf)


def send_frame(sock: socket.socket, payload: bytes) -> None:
    sock.sendall(struct.pack(">I", len(payload)) + payload)


def recv_frame(sock: socket.socket) -> bytes:
    (length,) = struct.unpack(">I", _recv_exact(sock, 4))
    return _recv_exact(sock, length) if length > 0 else b""


def send_cmd(sock: socket.socket, cmd_dict: Dict[str, Any]) -> Dict[str, Any]:
    send_frame(sock, json.dumps(cmd_dict).encode("utf-8"))
    return json.loads(recv_frame(sock).decode("utf-8"))


def convert_chunk(
    sock: socket.socket, chunk: np.ndarray, sample_rate: int
) -> Tuple[np.ndarray, float]:
    header = {
        "cmd": "convert",
        "sample_rate": int(sample_rate),
        "channels": 1,
        "samples": int(len(chunk)),
    }
    send_frame(sock, json.dumps(header).encode("utf-8"))
    send_frame(sock, np.ascontiguousarray(chunk, dtype="<f4").tobytes())

    resp = json.loads(recv_frame(sock).decode("utf-8"))
    if resp.get("status") != "ok":
        raise RuntimeError(f"convert error: {resp}")
    pcm = recv_frame(sock)
    out = np.frombuffer(pcm, dtype="<f4").copy()
    return out, float(resp.get("latency_ms", 0.0))


def ensure_test_wav(path: Path, sample_rate: int = 48000, duration_s: float = 3.0) -> Tuple[np.ndarray, int]:
    """Load test.wav if present, otherwise generate a 3-second sine tone WAV."""
    if path.is_file():
        audio, sr = sf.read(str(path), dtype="float32", always_2d=False)
        if audio.ndim == 2:
            audio = audio.mean(axis=1)
        return np.ascontiguousarray(audio, dtype=np.float32), int(sr)

    t = np.linspace(0.0, duration_s, int(sample_rate * duration_s), endpoint=False, dtype=np.float32)
    # 220 Hz sine tone with gentle fade-in/out
    audio = 0.25 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)
    fade = min(480, len(audio) // 10)
    audio[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
    audio[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
    sf.write(str(path), audio, sample_rate, subtype="FLOAT")
    print(f"Generated 3s 220 Hz sine test WAV at {path} ({sample_rate} Hz)")
    return audio, sample_rate


def wait_for_server(host: str, port: int, timeout_s: float = 30.0) -> socket.socket:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        try:
            sock = socket.create_connection((host, port), timeout=5.0)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(120.0)
            status = send_cmd(sock, {"cmd": "get_status"})
            if status.get("status") == "ok":
                return sock
            sock.close()
        except OSError:
            time.sleep(0.25)
    raise TimeoutError(f"Voice engine server did not become ready on {host}:{port} within {timeout_s}s")


def _run_voice_pass(
    sock: socket.socket,
    audio: np.ndarray,
    sr: int,
    chunk_size: int,
    voice_name: str,
    voices_dir: str,
    index_rate: float,
    out_path: Path,
    load_model: bool = True,
) -> Dict[str, Any]:
    if load_model:
        load_resp = send_cmd(
            sock,
            {
                "cmd": "load_voice",
                "name": voice_name,
                "voices_dir": voices_dir,
            },
        )
        if load_resp.get("status") != "ok":
            raise RuntimeError(f"Failed to load {voice_name}: {load_resp}")
        if load_resp.get("warning"):
            print(f"  [WARN] {load_resp['warning']}")

        assert send_cmd(sock, {"cmd": "set_pitch", "semitones": 0})["status"] == "ok"
        assert send_cmd(sock, {"cmd": "set_f0_method", "method": "rmvpe"})["status"] == "ok"
        assert send_cmd(sock, {"cmd": "set_low_latency", "enabled": False})["status"] == "ok"
    else:
        # Reset stream context/SOLA state cleanly between passes by re-applying crossfade_ms
        st = send_cmd(sock, {"cmd": "get_status"})
        send_cmd(sock, {"cmd": "set_crossfade_ms", "ms": float(st.get("crossfade_ms", 30.0))})

    assert send_cmd(sock, {"cmd": "set_index_rate", "value": float(index_rate)})["status"] == "ok"

    out_chunks: List[np.ndarray] = []
    chunk_latencies_ms: List[float] = []
    rtt_latencies_ms: List[float] = []

    for start in range(0, len(audio), chunk_size):
        chunk = audio[start : start + chunk_size]
        t0 = time.perf_counter()
        out_c, srv_ms = convert_chunk(sock, chunk, sr)
        rtt_ms = (time.perf_counter() - t0) * 1000.0
        out_chunks.append(out_c)
        chunk_latencies_ms.append(srv_ms)
        rtt_latencies_ms.append(rtt_ms)

    full_out = np.concatenate(out_chunks) if out_chunks else np.zeros(0, dtype=np.float32)
    assert np.isfinite(full_out).all(), f"Non-finite audio for {voice_name}"
    sf.write(str(out_path), full_out, sr, subtype="FLOAT")

    status = send_cmd(sock, {"cmd": "get_status"})
    first_ms = chunk_latencies_ms[0]
    steady = chunk_latencies_ms[1:] if len(chunk_latencies_ms) > 1 else chunk_latencies_ms
    avg_steady = sum(steady) / len(steady)
    avg_rtt = sum(rtt_latencies_ms[1:] or rtt_latencies_ms) / len(rtt_latencies_ms[1:] or rtt_latencies_ms)

    print(f"  Saved output : {out_path} ({len(full_out)} samples @ {sr} Hz)")
    print(
        f"  Precision    : {'FP16' if status.get('fp16') else 'FP32'} | "
        f"Index rate: {status.get('index_rate'):.1f} (loaded={status.get('index_loaded')}) | "
        f"Context: {status.get('context_sec')}s | Crossfade: {status.get('crossfade_ms')}ms"
    )
    print(
        f"  VRAM usage   : {status.get('vram_mb')} MB allocated / "
        f"{status.get('vram_reserved_mb')} MB reserved | "
        f"Free RAM: {status.get('ram_free_mb')} MB"
    )
    print(
        f"  Chunk latency: 1st (lazy index+warmup)={first_ms:.1f} ms | "
        f"steady avg={avg_steady:.1f} ms (min={min(steady):.1f}, max={max(steady):.1f}) | "
        f"TCP RTT avg={avg_rtt:.1f} ms"
    )
    return {
        "avg_steady_ms": avg_steady,
        "first_ms": first_ms,
        "vram_mb": status.get("vram_mb"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Test MikuBoard RVC Voice Engine")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=50505)
    parser.add_argument("--voices-dir", default=DEFAULT_VOICES_DIR)
    parser.add_argument("--chunk-size", type=int, default=4096)
    parser.add_argument("--context-sec", type=float, default=0.5)
    parser.add_argument("--crossfade-ms", type=float, default=30.0)
    parser.add_argument("--test-wav", default=str(DEFAULT_TEST_WAV))
    parser.add_argument(
        "--compare-rates",
        action="store_true",
        help="Run miku_default at index_rate 0.0, 0.3, and 0.7 and save each output with the rate in the filename",
    )
    args = parser.parse_args()

    venv_py = BASE_DIR / "venv" / "Scripts" / "python.exe"
    python_exe = str(venv_py) if venv_py.is_file() else sys.executable

    DEFAULT_OUT_DIR.mkdir(parents=True, exist_ok=True)
    audio, sr = ensure_test_wav(Path(args.test_wav))

    cmd = [
        python_exe,
        str(DEFAULT_SERVER),
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--voices-dir",
        args.voices_dir,
        "--chunk-size",
        str(args.chunk_size),
        "--context-sec",
        str(args.context_sec),
        "--crossfade-ms",
        str(args.crossfade_ms),
    ]
    print(f"Starting server: {' '.join(cmd)}")
    proc = subprocess.Popen(cmd, cwd=str(BASE_DIR))
    sock = None

    try:
        sock = wait_for_server(args.host, args.port, timeout_s=45.0)
        init_status = send_cmd(sock, {"cmd": "get_status"})
        print(
            f"Server ready | device={init_status.get('device')} "
            f"gpu={init_status.get('gpu_name')} ram_free={init_status.get('ram_free_mb')} MB | "
            f"context={init_status.get('context_sec')}s crossfade={init_status.get('crossfade_ms')}ms"
        )

        if args.compare_rates:
            voice_name = "miku_default"
            for idx_i, rate in enumerate([0.0, 0.3, 0.7]):
                print(f"\n--- Testing {voice_name} @ index_rate={rate:.1f} ---")
                out_path = DEFAULT_OUT_DIR / f"{voice_name}_rate_{rate:.1f}_out.wav"
                _run_voice_pass(
                    sock,
                    audio,
                    sr,
                    args.chunk_size,
                    voice_name,
                    args.voices_dir,
                    index_rate=rate,
                    out_path=out_path,
                    load_model=(idx_i == 0),
                )
        else:
            for voice_name in VOICES_TO_TEST:
                voice_dir = Path(args.voices_dir) / voice_name
                if not voice_dir.is_dir():
                    print(f"[SKIP] Voice folder missing: {voice_dir}")
                    continue

                print(f"\n--- Testing voice: {voice_name} ---")
                out_path = DEFAULT_OUT_DIR / f"{voice_name}_out.wav"
                _run_voice_pass(
                    sock,
                    audio,
                    sr,
                    args.chunk_size,
                    voice_name,
                    args.voices_dir,
                    index_rate=0.7,
                    out_path=out_path,
                    load_model=True,
                )

            # Quick smoke test of low-latency mode on last loaded voice
            print("\n--- Testing low_latency=True (2048 chunk, pm, no index) ---")
            ll_resp = send_cmd(sock, {"cmd": "set_low_latency", "enabled": True})
            assert ll_resp.get("status") == "ok" and ll_resp.get("f0_method") == "pm"
            ll_times = []
            for start in range(0, min(len(audio), 2048 * 6), 2048):
                out_c, srv_ms = convert_chunk(sock, audio[start : start + 2048], sr)
                assert np.isfinite(out_c).all()
                ll_times.append(srv_ms)
            print(
                f"  Low-latency 2048-chunk: avg={sum(ll_times)/len(ll_times):.1f} ms "
                f"(min={min(ll_times):.1f}, max={max(ll_times):.1f})"
            )

        print("\nStopping server...")
        stop_resp = send_cmd(sock, {"cmd": "stop"})
        print(f"Stop response: {stop_resp}")
        sock.close()
        sock = None

        rc = proc.wait(timeout=15)
        print(f"Server exited cleanly with code {rc}")
        return 0
    finally:
        if sock is not None:
            try:
                send_cmd(sock, {"cmd": "stop"})
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
