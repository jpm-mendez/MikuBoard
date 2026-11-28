<a href="https://github.com/jpm-mendez/MikuBoard">
  <img src="assets/header.svg" width="100%" alt="MikuBoard — real-time Hatsune Miku voice changer and virtual mic soundboard for Windows." />
</a>

<div align="center">

**Real-time RVC v2 voice conversion, hotkey soundboard, and virtual mic routing — all in one desktop app**

[Setup](#setup) · [Highlights](#highlights) · [Architecture](#architecture) · [Run](#run) · [System Requirements](#system-requirements)

</div>

MikuBoard is a Windows desktop application that turns your microphone into Hatsune Miku and mixes it with soundboard clips into a virtual microphone for Discord, Roblox Voice Chat, VRChat, OBS, and PC games. The app runs the CUDA inference server in a fully isolated process so the UI and audio callbacks never freeze.

The project separates concerns clearly: the voice engine runs its own Python environment and communicates over a local socket, the soundboard manages profiles and hotkeys independently, and audio routing is configured without touching Windows mixer settings manually.

<img src="docs/readme/voice-changer.gif" width="100%" alt="Voice Changer tab — real-time RVC v2 pitch shifting, model selector, noise gate, and live mic level meter." />

[Voice Changer tab](#-voice-changer) — real-time RVC v2 inference, model selection, pitch shift, noise gate, and fast / quality presets.

## Highlights

- **RVC v2 inference server** — CUDA voice conversion runs in a dedicated `voice_engine/server.py` process over a local socket; the UI thread never blocks on GPU work.
- **Fast and Quality presets** — Fast uses `pm` F0 at 4096-sample chunks (~69–83 ms per chunk); Quality uses `rmvpe` at 12 288-sample chunks with a 600 ms jitter prebuffer and 50 ms crossfade for smooth, dropout-free output.
- **Noise gate + RNNoise** — RMS gate with attack/hold/release skips GPU conversion during silence; optional `pyrnnoise` suppresses background noise before the gate decision.
- **Monitor converted voice only** — headphone mix carries only the converted signal when Voice Changer is active, eliminating the double-voice delay present in naive loopback setups.
- **Hotkey soundboard** — global hotkeys work inside fullscreen games; clips are organized by Profile → Folder → Section; Quick clips (<20 s) and Long clips (≥20 s) have separate queue behavior.
- **Virtual mic routing** — VB-Audio Virtual Cable is bundled; `install_vbcable.bat` configures the driver so Discord and Roblox see a clean combined output with no manual Windows mixer steps.
- **Buildable exe** — `build_exe.bat` produces a self-contained `MikuBoard.exe` for distribution; the Soundboard tab works standalone without the voice engine environment.

| Voice Changer tab | Audio Routing tab |
| --- | --- |
| ![](docs/readme/voice-changer.gif) | ![](docs/readme/audio-routing.gif) |

| Soundboard dashboard | Settings & Guide tab |
| --- | --- |
| ![](docs/readme/dashboard.png) | ![](docs/readme/settings-guide.png) |

## Architecture

| Area | Source | Responsibility |
| --- | --- | --- |
| Application entry | [`main.py`](main.py) | Process coordinator, launches voice engine server, opens main window |
| Main window | [`soundboard/ui/main_window.py`](soundboard/ui/main_window.py) | Tab layout (Soundboard · Voice Changer · Audio Routing · Settings) |
| Soundboard tab | [`soundboard/ui/`](soundboard/ui/) | Profile tabs, folder/section grid, sound cards, seek bars, per-clip volume |
| Audio engine | [`soundboard/audio_engine.py`](soundboard/audio_engine.py) | WASAPI playback, virtual cable mixing, ducking |
| Hotkey manager | [`soundboard/hotkey_manager.py`](soundboard/hotkey_manager.py) | Global `pynput` listener, fullscreen-safe hotkey dispatch |
| Voice engine server | [`voice_engine/server.py`](voice_engine/server.py) | RVC v2 inference loop, socket IPC, model loading |
| Voice changer client | [`soundboard/voice_changer.py`](soundboard/voice_changer.py) | Mic capture, noise gate, RNNoise, socket send, monitor mix |
| Config | [`soundboard/config_manager.py`](soundboard/config_manager.py) | JSON schema, profile CRUD, path resolution |
| VB-Audio installer | [`vbcable/`](vbcable/) | Bundled VBCABLE_Setup_x64.exe and install_vbcable.bat |

State is local to each subsystem. The voice engine owns its CUDA context; the soundboard owns the WASAPI streams; the main window holds no audio state directly.

## 🎧 Audio Routing

<img src="docs/readme/audio-routing.gif" width="100%" alt="Audio Routing tab — physical microphone, virtual cable output, and headphone monitor selectors with live VU meter." />

The Audio Routing tab selects the three audio endpoints the app needs:

| Slot | What to pick | Why |
| --- | --- | --- |
| **Physical Microphone** | Your USB or headset mic | Source for voice conversion and gate |
| **Virtual Output (To Discord)** | `CABLE Input (VB-Audio Virtual Cable)` | Combined mic + soundboard sink |
| **Earphones / Headphones** | Your headphones | Converted-voice-only monitor |

In Discord or Roblox, set the **Input Device** to `CABLE Output (VB-Audio Virtual Cable)` and disable Krisp / noise suppression so soundboard clips and converted vocals are not chopped.

## 🎮 Soundboard Dashboard

<img src="docs/readme/dashboard.png" width="100%" alt="Soundboard tab — profile tabs bar, folder/section grid, sound cards with live seek bars, per-clip volume sliders, and global hotkey indicators." />

Clips are organized as **Profile → Folder → Section**. Each sound card shows a live seek bar, per-clip volume, and the assigned global hotkey. Quick clips (<20 s) stop on the second press; Long clips (≥20 s) have an independent play/stop queue so music keeps looping while you trigger short effects.

## ⚙️ Settings & Guide

<img src="docs/readme/settings-guide.png" width="100%" alt="Settings & Guide tab — GPU preset selector, pitch shift, noise gate threshold, chunk size, context window, index rate, and VB-Audio install button." />

The Settings & Guide tab exposes every performance knob with inline explanations so the right preset for your GPU tier is discoverable without reading external documentation.

## System Requirements

### Minimum — Soundboard + Fast Voice Changer

- **OS**: Windows 10 / 11, 64-bit (WASAPI)
- **Python**: 3.11 (64-bit) — required by `fairseq`, `numpy==1.23.5`, `faiss-cpu==1.7.3`
- **GPU**: NVIDIA 4 GB VRAM (GTX 1650 or newer, CUDA 11.8)
- **RAM**: 12 GB system RAM (8 GB if `index_rate = 0.0`)
- **Audio driver**: VB-Audio Virtual Cable — installer included in `vbcable/`

### Recommended — Quality Mode or FAISS Index

- **GPU**: RTX 2060 / 3060+ (6–8+ GB VRAM)
- **RAM**: 16 GB+ (`miku_power` FAISS index needs ~1.4 GB free RAM)
- **Storage**: ~5 GB for envs, `hubert_base.pt`, `rmvpe.pt`, and voice models

| GPU tier | Preset | F0 | Chunk | Context | Index rate | Latency |
| --- | --- | --- | ---: | ---: | ---: | --- |
| GTX 1650 — low latency | Fast | `pm` | 4096 | 0.25 s | 0.0 | ~69–83 ms chunk / ~200 ms total |
| GTX 1650 — smooth | Quality | `rmvpe` | 12288 | 0.50 s | 0.0 | ~125 ms chunk / ~1.0 s total |
| GTX 1660 / RTX 2060 | Quality | `rmvpe` | 8192 | 0.50 s | 0.0–0.3 | RTF < 0.5 / ~850 ms total |
| RTX 3060 / 4060+ | Fast or Quality | `rmvpe` | 4096–8192 | 0.50 s | 0.3–0.5 | Near real-time |
| Integrated / CPU-only | Soundboard only | `pm` | 12288–16384 | 0.15 s | 0.0 | Soundboard <20 ms; RVC RTF > 1.0 |

**Voice tips**
- Male → Miku pitch: `+12 st` (`+10` to `+14` depending on natural pitch)
- Female → Miku pitch: `0` to `+4 st`
- Keep `index_rate = 0.0` on 12 GB / GTX 1650 — the `miku_power` FAISS index stays unloaded and saves ~1.4 GB RAM

## Setup

### Option A — Prebuilt `.exe`

Download `MikuBoard.exe` from the **Releases** page, place it next to `voice_engine/`, `assets/`, and `soundboard_config.json`, and double-click it. The Soundboard tab works immediately; Voice Changer requires the `voice_engine` environment below.

### Option B — Clone and run from source

```bash
git clone https://github.com/jpm-mendez/MikuBoard.git
cd MikuBoard
```

```bat
rem 1. Install VB-Audio Virtual Cable (reboot if prompted)
install_vbcable.bat

rem 2. App / UI environment (Python 3.11)
py -3.11 -m venv venv_rvc
.\venv_rvc\Scripts\pip install -r requirements.txt

rem 3. Voice engine environment (PyTorch 2.1.2 + CUDA 11.8, fairseq, faiss-cpu, rvc-python)
voice_engine\setup_env.bat
```

Place RVC voice models under `D:\voices\` (or set `voices_dir` in `soundboard_config.json`):

```
D:\voices\
├── miku_default\
│   ├── miku_default_rvc.pth
│   └── added_..._miku_default_rvc_v2.index   (optional)
├── miku_mellow\
│   └── miku_mellow_rvc.pth
└── miku_power\
    └── miku_power_rvc.pth
```

### Option C — Build a distributable exe

```bat
build_exe.bat
```

Outputs `MikuBoard.exe` in the project root.

## Run

```powershell
# From terminal — instant launch, no unpack delay
.\venv_rvc\Scripts\python.exe main.py
```

Or double-click `run_soundboard.bat`, or use the prebuilt `MikuBoard.exe` (allow ~5–9 s for one-file unpack on first launch).

### Live mic benchmark (optional)

```powershell
# Fast mode — 30 s live mic test
.\venv_rvc\Scripts\python.exe voice_engine\live_mic_test.py --input-device 2 --output-device 4 --pitch 12

# Quality mode
.\venv_rvc\Scripts\python.exe voice_engine\live_mic_test.py --mode quality --input-device 2 --output-device 4 --pitch 12

# Chunk size sweep (8192, 12288, 16384 — 20 s each)
.\venv_rvc\Scripts\python.exe voice_engine\live_mic_test.py --sweep-quality --input-device 2 --output-device 4 --pitch 12
```

## Repository layout

```
soundboard/          UI, audio engine, hotkey manager, voice changer client
voice_engine/        RVC v2 inference server and isolated venv
assets/              header SVG and app icons
docs/readme/         curated README media (GIFs and screenshots)
vbcable/             VB-Audio Virtual Cable installer
scripts/             build and media processing utilities
main.py              application entry point
build_exe.bat        PyInstaller one-file build
run_soundboard.bat   quick-launch wrapper
```

## Credits

- **Hatsune Miku character and voice concept** — © Crypton Future Media, Inc.
- **RVC v2 voice models** (`miku_default_rvc`, `miku_mellow_rvc`, `miku_power_rvc`) — credits to the RVC community trainers who created and shared these checkpoints. Model `.pth` and `.index` files are **not** included; obtain them from their original creators and respect their terms.
- **RVC / Applio / `rvc-python`** — Retrieval-based Voice Conversion framework
- **HuBERT (`fairseq`)** — content feature extraction by Meta AI
- **RMVPE** — Robust Model for Vocal Pitch Estimation
- **RNNoise / `pyrnnoise`** — Xiph.Org real-time recurrent noise suppression
- **VB-Audio Software** — [VB-Audio Virtual Cable](https://vb-audio.com/Cable/)
- **CustomTkinter, `sounddevice`, `soundfile`, `soxr`, `SciPy`, `NumPy`, `pynput`** — UI and audio pipeline libraries
