"""Live microphone pipeline test matching MikuBoard's audio path.

Opens the default microphone and default output (or specified --input-device /
--output-device) via sounddevice, passes mic audio through SmoothAudioRingBuffer
+ VoiceChangerClient (same non-blocking pipeline as MikuBoard's audio_engine.py),
and prints dropout counts plus measured end-to-end latency (mic in -> audio out).

Run using MikuBoard's environment (which has sounddevice):
    E:\\new\\venv_rvc\\Scripts\\python.exe E:\\new\\voice_engine\\live_mic_test.py --input-device 2
    E:\\new\\venv_rvc\\Scripts\\python.exe E:\\new\\voice_engine\\live_mic_test.py --input-device 2 --chunk-size 2048 --f0-method rmvpe
    E:\\new\\venv_rvc\\Scripts\\python.exe E:\\new\\voice_engine\\live_mic_test.py --sweep --input-device 2 --output-device 4 --pitch 12
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import sounddevice as sd

# Allow importing MikuBoard's soundboard package from E:\new
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from soundboard.audio_engine import SmoothAudioRingBuffer
from soundboard.voice_changer import VoiceChangerClient


def _open_streams(samplerate: int, blocksize: int, mic_cb, out_cb, in_dev=None, out_dev=None):
    """Open input & output sounddevice streams, negotiating sample rate."""
    in_info = sd.query_devices(in_dev, "input")
    out_info = sd.query_devices(out_dev, "output")

    in_sr_candidates = [samplerate, int(in_info["default_samplerate"])]
    out_sr_candidates = [samplerate, int(out_info["default_samplerate"])]

    sr_used = samplerate
    stream_in = None
    stream_out = None

    max_in_ch = max(1, int(in_info["max_input_channels"]))
    in_ch = min(2, max_in_ch)

    for sr in out_sr_candidates:
        try:
            stream_out = sd.OutputStream(
                device=out_dev,
                channels=2,
                samplerate=sr,
                blocksize=blocksize,
                dtype="float32",
                callback=out_cb,
            )
            sr_used = sr
            break
        except Exception:
            stream_out = None
    if stream_out is None:
        raise RuntimeError(f"Could not open output device: {out_info['name']}")

    for sr in ([sr_used] + [s for s in in_sr_candidates if s != sr_used]):
        for ch in (in_ch, 1):
            try:
                stream_in = sd.InputStream(
                    device=in_dev,
                    channels=ch,
                    samplerate=sr,
                    blocksize=blocksize,
                    dtype="float32",
                    callback=mic_cb,
                )
                break
            except Exception:
                stream_in = None
        if stream_in is not None:
            break

    if stream_in is None:
        stream_out.close()
        raise RuntimeError(f"Could not open input device: {in_info['name']}")

    return stream_in, stream_out, in_info, out_info, int(stream_in.samplerate), int(stream_out.samplerate)


def run_pass(
    vc: VoiceChangerClient,
    voice: str,
    f0_method: str,
    chunk_size: int,
    context_sec: float,
    crossfade_ms: float,
    index_rate: float,
    pitch: int,
    low_latency: bool,
    duration_s: float,
    fallback: str,
    input_device: int | None,
    output_device: int | None,
    quiet: bool = False,
    quality_mode: bool = False,
    prebuffer_ms: float = 0.0,
    noise_suppression: bool = True,
) -> Dict[str, Any]:
    """Run one live mic -> RVC -> output pass and return metrics."""
    blocksize = 1024
    target_sr = 48000

    vc.reset_diagnostics()
    vc.set_prebuffer_ms(prebuffer_ms if quality_mode else 0.0)
    vc.set_quality_mode(quality_mode)
    vc.set_noise_suppression(noise_suppression)
    vc.set_chunk_size(chunk_size)
    vc.set_context_sec(context_sec)
    vc.set_crossfade_ms(crossfade_ms)
    vc.set_index_rate(index_rate)
    vc.set_pitch(pitch)
    vc.set_low_latency(low_latency)
    vc.set_f0_method(f0_method)

    mic_buffer = SmoothAudioRingBuffer(size=131072, channels=2, target_buffer=2048, max_buffer=16384)
    stats = {
        "sd_in_flags": 0,
        "sd_out_flags": 0,
        "callbacks_out": 0,
        "converted_hits": 0,
    }

    def mic_callback(indata, frames, time_info, cb_status):
        if cb_status:
            stats["sd_in_flags"] += 1
        if indata.shape[1] == 1:
            clean = np.column_stack((indata[:, 0], indata[:, 0]))
        else:
            clean = indata[:, :2].copy()
        mic_buffer.write(clean)

    stream_sr_out = [target_sr]

    def out_callback(outdata, frames, time_info, cb_status):
        if cb_status:
            stats["sd_out_flags"] += 1
        stats["callbacks_out"] += 1
        mic_samples = mic_buffer.read(frames)
        if vc.is_enabled:
            converted = vc.convert_chunk(mic_samples, stream_sr_out[0])
            if converted is not None:
                mic_samples = converted
                stats["converted_hits"] += 1
            elif fallback == "silence":
                mic_samples = np.zeros_like(mic_samples)
        outdata[:] = np.tanh(mic_samples) if (len(mic_samples) > 0 and np.max(np.abs(mic_samples)) > 0.98) else mic_samples

    stream_in, stream_out, in_info, out_info, in_sr, out_sr = _open_streams(
        target_sr, blocksize, mic_callback, out_callback, input_device, output_device
    )
    stream_sr_out[0] = out_sr

    in_lat_ms = float(stream_in.latency) * 1000.0
    out_lat_ms = float(stream_out.latency) * 1000.0
    ring_lat_ms = (mic_buffer.target_buffer / float(out_sr)) * 1000.0
    eff_chunk = VoiceChangerClient.LOW_LATENCY_BATCH_SAMPLES if low_latency else int(chunk_size)
    batch_wait_ms = (eff_chunk / float(out_sr)) * 1000.0
    crossfade_delay_ms = float(crossfade_ms)
    prebuf_delay_ms = float(vc.eff_prebuffer_ms) if quality_mode else 0.0

    if not quiet:
        print(f"\nInput device : {in_info['name']} ({in_sr} Hz, PortAudio latency={in_lat_ms:.1f} ms)")
        print(f"Output device: {out_info['name']} ({out_sr} Hz, PortAudio latency={out_lat_ms:.1f} ms)")
        print(f"Running live voice changer test for {duration_s:.0f}s (speak into your mic)...")
        print("(Press Ctrl+C to stop early)\n")

    vc.is_enabled = True
    stream_out.start()
    stream_in.start()

    t_start = time.monotonic()
    last_print = t_start
    try:
        while (time.monotonic() - t_start) < duration_s:
            time.sleep(0.25)
            now = time.monotonic()
            if not quiet and (now - last_print) >= 5.0:
                last_print = now
                diag = vc.get_diagnostics()
                cur_prebuf = float(diag.get("eff_prebuffer_ms", 0.0)) if quality_mode else 0.0
                est_e2e = in_lat_ms + ring_lat_ms + batch_wait_ms + diag["avg_latency_ms"] + crossfade_delay_ms + cur_prebuf + out_lat_ms
                elapsed = now - t_start
                print(
                    f"[{elapsed:4.1f}s] converted={diag['chunks_converted']} "
                    f"underruns={diag['underruns']} dropped={diag['chunks_dropped']} "
                    f"rvc_avg={diag['avg_latency_ms']:.1f}ms est_e2e={est_e2e:.1f}ms "
                    f"q=({diag['in_queue_depth']},{diag['out_queue_depth']}) "
                    f"ram_free={diag['ram_free_mb']:.0f}MB"
                )
    finally:
        vc.is_enabled = False
        stream_in.stop()
        stream_out.stop()
        stream_in.close()
        stream_out.close()

    diag = vc.get_diagnostics()
    avg_rvc_ms = float(diag["avg_latency_ms"])
    end_prebuf_ms = float(diag.get("eff_prebuffer_ms", prebuf_delay_ms)) if quality_mode else 0.0
    e2e_ms = in_lat_ms + ring_lat_ms + batch_wait_ms + avg_rvc_ms + crossfade_delay_ms + end_prebuf_ms + out_lat_ms
    startup_cbs = 0 if quality_mode else max(1, (eff_chunk // blocksize) + 2)
    steady_underruns = max(0, diag["underruns"] - startup_cbs)
    total_dropouts = stats["sd_in_flags"] + stats["sd_out_flags"] + diag["chunks_dropped"] + steady_underruns
    rtf = round(avg_rvc_ms / max(1.0, batch_wait_ms), 3)

    if not quiet:
        print("\n=== Live Mic Test Summary ===")
        print(f"Voice / Mode     : {voice} | mode={'quality' if quality_mode else 'fast'} | f0={f0_method} | index_rate={index_rate} | chunk={eff_chunk} | ctx={context_sec}s | prebuf={end_prebuf_ms:.0f}ms")
        print(f"Callbacks / Chunks: out_callbacks={stats['callbacks_out']} | converted_hits={stats['callbacks_out'] if quality_mode else stats['converted_hits']} | server_chunks={diag['chunks_converted']}")
        print(f"Dropout count    : {total_dropouts} (portaudio_xruns={stats['sd_in_flags'] + stats['sd_out_flags']}, queue_dropped={diag['chunks_dropped']}, steady_underruns={steady_underruns}, raw_fallback_dry={diag['fallback_to_dry']})")
        print(
            f"End-to-end latency: {e2e_ms:.1f} ms total (RTF={rtf:.3f}) "
            f"[mic_io={in_lat_ms:.1f} + ring={ring_lat_ms:.1f} + batch={batch_wait_ms:.1f} + "
            f"rvc_avg={avg_rvc_ms:.1f} + crossfade={crossfade_delay_ms:.1f} + prebuf={end_prebuf_ms:.0f} + out_io={out_lat_ms:.1f}]"
        )

    return {
        "f0": f0_method,
        "chunk": eff_chunk,
        "context_sec": context_sec,
        "rvc_avg_ms": round(avg_rvc_ms, 1),
        "rtf": rtf,
        "prebuf_ms": round(end_prebuf_ms, 0),
        "dropouts": total_dropouts,
        "queue_dropped": diag["chunks_dropped"],
        "steady_underruns": steady_underruns,
        "converted": diag["chunks_converted"],
        "e2e_ms": round(e2e_ms, 1),
        "in_name": in_info["name"],
        "out_name": out_info["name"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Live mic-to-output RVC test (MikuBoard pipeline)")
    parser.add_argument("--voice", default="miku_default", help="Voice folder name (default: miku_default)")
    parser.add_argument("--voices-dir", default=r"D:\voices", help="Voices directory (default: D:\\voices)")
    parser.add_argument("--chunk-size", type=int, default=None, help="Chunk size in samples (default: 4096 fast / 12288 quality)")
    parser.add_argument("--index-rate", type=float, default=0.0, help="FAISS index rate 0.0-1.0 (default: 0.0)")
    parser.add_argument("--f0-method", choices=["rmvpe", "pm"], default=None, help="Pitch extractor (default: pm fast / rmvpe quality)")
    parser.add_argument("--pitch", type=int, default=12, help="Pitch shift in semitones -24..+24 (default: 12)")
    parser.add_argument("--low-latency", action="store_true", help="Enable low_latency mode (2048 chunk, skip index, pm)")
    parser.add_argument("--mode", choices=["fast", "quality"], default="fast", help="Preset mode: fast or quality (default: fast)")
    parser.add_argument("--prebuffer-ms", type=float, default=None, help="Quality jitter prebuffer ms (default: 600 in quality mode)")
    parser.add_argument("--context-sec", type=float, default=None, help="Left context seconds (default: 0.25 fast / 0.5 quality)")
    parser.add_argument("--crossfade-ms", type=float, default=None, help="SOLA crossfade ms (default: 30 fast / 50 quality)")
    parser.add_argument("--duration", type=float, default=30.0, help="Test duration in seconds (default: 30; 10 in --sweep; 20 in --sweep-quality)")
    parser.add_argument("--sweep", action="store_true", help="Run 10s sweep across (rmvpe/pm x chunk 4096/6144/8192 x context 0.25/0.5)")
    parser.add_argument("--sweep-quality", action="store_true", help="Run 20s Quality sweep for rmvpe at chunks 8192, 12288, 16384")
    parser.add_argument("--fallback", choices=["dry", "silence"], default="dry", help="Fallback when chunk not ready")
    parser.add_argument("--input-device", type=int, default=None, help="Optional input device index (e.g. 2 for AB13X USB Mic)")
    parser.add_argument("--output-device", type=int, default=None, help="Optional output device index (e.g. 4 for AB13X Headphones)")
    args = parser.parse_args()

    vc = VoiceChangerClient()
    if not vc.is_installed():
        print("[ERROR] Voice engine venv not found at E:\\new\\voice_engine\\venv\\. Run setup_env.bat first.")
        return 1

    is_quality = (args.mode == "quality") or args.sweep_quality
    f0_selected = args.f0_method if args.f0_method is not None else ("rmvpe" if is_quality else "pm")
    chunk_selected = int(args.chunk_size) if args.chunk_size is not None else (12288 if is_quality else 4096)
    ctx_selected = float(args.context_sec) if args.context_sec is not None else (0.5 if is_quality else 0.25)
    xfade_selected = float(args.crossfade_ms) if args.crossfade_ms is not None else (50.0 if is_quality else 30.0)
    prebuf_selected = float(args.prebuffer_ms) if args.prebuffer_ms is not None else (600.0 if is_quality else 0.0)
    ns_selected = False if is_quality else True
    pitch_clamped = max(-24, min(24, int(args.pitch)))

    print("Starting voice engine server...")
    if not vc.start_engine():
        print(f"[ERROR] Failed to start voice engine: {vc.last_error}")
        return 1

    try:
        print(f"Loading voice '{args.voice}' from '{args.voices_dir}'...")
        resp = vc.load_voice(args.voice, args.voices_dir)
        if resp.get("status") != "ok":
            print(f"[ERROR] load_voice failed: {resp}")
            return 1

        if args.sweep_quality:
            q_dur = 20.0 if args.duration == 30.0 else args.duration
            q_chunks = (8192, 12288, 16384)
            print(
                f"\nStarting Quality-mode sweep ({q_dur:.0f}s each, f0=rmvpe, ctx={ctx_selected}s, "
                f"xfade={xfade_selected:.0f}ms, prebuf={prebuf_selected:.0f}ms, pitch={pitch_clamped:+d})...\n"
            )
            q_results: List[Dict[str, Any]] = []
            try:
                for idx, chunk in enumerate(q_chunks, start=1):
                    print(f"[{idx}/{len(q_chunks)}] Quality test rmvpe chunk={chunk} ctx={ctx_selected}s ...", flush=True)
                    res = run_pass(
                        vc=vc,
                        voice=args.voice,
                        f0_method="rmvpe",
                        chunk_size=chunk,
                        context_sec=ctx_selected,
                        crossfade_ms=xfade_selected,
                        index_rate=args.index_rate,
                        pitch=pitch_clamped,
                        low_latency=False,
                        duration_s=q_dur,
                        fallback=args.fallback,
                        input_device=args.input_device,
                        output_device=args.output_device,
                        quiet=True,
                        quality_mode=True,
                        prebuffer_ms=prebuf_selected,
                        noise_suppression=False,
                    )
                    q_results.append(res)
                    print(
                        f"    -> rvc_avg={res['rvc_avg_ms']:5.1f} ms (RTF={res['rtf']:.3f}) | "
                        f"dropouts={res['dropouts']:3d} | prebuf_end={res['prebuf_ms']:.0f}ms | est_e2e={res['e2e_ms']:6.1f} ms"
                    )
            except KeyboardInterrupt:
                print("\nQuality sweep interrupted early by user.")

            if q_results:
                print("\n=== Quality Mode Sweep Comparison Table ===")
                print(f"Devices: in='{q_results[0]['in_name']}' -> out='{q_results[0]['out_name']}' | f0=rmvpe | ctx={ctx_selected}s")
                print(f"{'Chunk':>6} {'RVC Avg':>10} {'RTF':>7} {'Dropouts':>10} {'Prebuf':>8} {'Est E2E':>10}")
                print("-" * 58)
                for r in q_results:
                    print(
                        f"{r['chunk']:>6d} {r['rvc_avg_ms']:>8.1f}ms {r['rtf']:>7.3f} "
                        f"{r['dropouts']:>10d} {r['prebuf_ms']:>6.0f}ms {r['e2e_ms']:>8.1f}ms"
                    )
            return 0

        if args.sweep:
            sweep_dur = 10.0 if args.duration == 30.0 else args.duration
            combos = [
                (f0, chunk, ctx)
                for f0 in ("rmvpe", "pm")
                for chunk in (4096, 6144, 8192)
                for ctx in (0.25, 0.5)
            ]
            print(
                f"\nStarting {len(combos)}-combo sweep ({sweep_dur:.0f}s each, "
                f"pitch={pitch_clamped:+d}, index_rate={args.index_rate:.1f})...\n"
            )
            results: List[Dict[str, Any]] = []
            try:
                for idx, (f0, chunk, ctx) in enumerate(combos, start=1):
                    print(f"[{idx}/{len(combos)}] Testing f0={f0:5s} chunk={chunk} context={ctx}s ...", flush=True)
                    res = run_pass(
                        vc=vc,
                        voice=args.voice,
                        f0_method=f0,
                        chunk_size=chunk,
                        context_sec=ctx,
                        crossfade_ms=xfade_selected,
                        index_rate=args.index_rate,
                        pitch=pitch_clamped,
                        low_latency=False,
                        duration_s=sweep_dur,
                        fallback=args.fallback,
                        input_device=args.input_device,
                        output_device=args.output_device,
                        quiet=True,
                    )
                    results.append(res)
                    print(
                        f"    -> rvc_avg={res['rvc_avg_ms']:5.1f} ms | "
                        f"dropouts={res['dropouts']:3d} | est_e2e={res['e2e_ms']:5.1f} ms"
                    )
            except KeyboardInterrupt:
                print("\nSweep interrupted early by user.")

            if results:
                print("\n=== Live Mic Sweep Comparison Table ===")
                print(f"Devices: in='{results[0]['in_name']}' -> out='{results[0]['out_name']}' | pitch={pitch_clamped:+d}")
                print(f"{'F0':<6} {'Chunk':>6} {'Context':>8} {'RVC Avg':>10} {'Dropouts':>10} {'Est E2E':>10}")
                print("-" * 56)
                for r in results:
                    print(
                        f"{r['f0']:<6} {r['chunk']:>6d} {r['context_sec']:>7.2f}s "
                        f"{r['rvc_avg_ms']:>8.1f}ms {r['dropouts']:>10d} {r['e2e_ms']:>8.1f}ms"
                    )

                # Recommend lowest-latency combo with near-zero dropouts (<= 5 in 10s), fallback to fewest dropouts
                smooth = [r for r in results if r["dropouts"] <= 5]
                best = min(smooth, key=lambda r: r["e2e_ms"]) if smooth else min(results, key=lambda r: (r["dropouts"], r["e2e_ms"]))
                print(
                    f"\nRECOMMENDED: f0={best['f0']}, chunk_size={best['chunk']}, context_sec={best['context_sec']} "
                    f"(dropouts={best['dropouts']}, rvc_avg={best['rvc_avg_ms']}ms, est_e2e={best['e2e_ms']}ms)"
                )
            return 0

        try:
            run_pass(
                vc=vc,
                voice=args.voice,
                f0_method=f0_selected,
                chunk_size=chunk_selected,
                context_sec=ctx_selected,
                crossfade_ms=xfade_selected,
                index_rate=args.index_rate,
                pitch=pitch_clamped,
                low_latency=False if is_quality else args.low_latency,
                duration_s=args.duration,
                fallback=args.fallback,
                input_device=args.input_device,
                output_device=args.output_device,
                quiet=False,
                quality_mode=is_quality,
                prebuffer_ms=prebuf_selected,
                noise_suppression=ns_selected,
            )
        except KeyboardInterrupt:
            print("\nStopped early by user.")
        return 0
    finally:
        vc.stop_engine()


if __name__ == "__main__":
    raise SystemExit(main())
