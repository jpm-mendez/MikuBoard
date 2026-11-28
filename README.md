<a href="https://github.com/jpm-mendez/MikuBoard">
  <img src="assets/header.svg" width="100%" alt="MikuBoard — real-time Hatsune Miku voice changer and virtual mic soundboard for Windows." />
</a>

<div align="center">

**Real-time RVC v2 voice conversion, hotkey soundboard, and virtual mic routing — all in one desktop app**

[Setup](#setup) · [Highlights](#highlights) · [Architecture](#architecture) · [Run](#run) · [System Requirements](#system-requirements)

</div>

MikuBoard is a Windows desktop application that turns your microphone into Hatsune Miku and mixes it with soundboard clips into a virtual microphone for Discord, Roblox Voice Chat, VRChat, OBS, and PC games. The voice engine runs in a fully isolated CUDA process so the UI and audio callbacks never freeze.

## Highlights

- **RVC v2 inference server** — CUDA voice conversion runs in a dedicated `voice_engine/server.py` process over a local socket; the UI thread never blocks on GPU work.
- **Fast and Quality presets** — Fast uses `pm` F0 at 4096-sample chunks (~69–83 ms per chunk); Quality uses `rmvpe` at 12 288-sample chunks with a 600 ms jitter prebuffer and 50 ms crossfade for smooth, dropout-free output.
- **Noise gate + RNNoise** — RMS gate with attack/hold/release skips GPU conversion during silence; optional `pyrnnoise` suppresses background noise before the gate decision.
- **Monitor converted voice only** — headphones carry only the converted signal when Voice Changer is active, eliminating the double-voice delay present in naive loopback setups.
- **Hotkey soundboard** — global hotkeys work inside fullscreen games; clips are organized by Profile → Folder → Section with Quick (<20 s) and Long (≥20 s) queue behavior.
- **Virtual mic routing** — VB-Audio Virtual Cable is bundled; `install_vbcable.bat` configures the driver so Discord and Roblox see a clean combined output with no manual Windows mixer steps.

| Voice Changer | Audio Routing |
| --- | --- |
| ![Voice Changer tab — RVC v2 model selector, pitch shift, noise gate, and live mic level meter.](docs/readme/voice-changer.gif) | ![Audio Routing tab — physical mic, virtual cable output, and headphone monitor selectors with live VU meter.](docs/readme/audio-routing.gif) |

| Soundboard | Settings & Guide |
| --- | --- |
| ![Soundboard tab — profile tabs bar, folder/section grid, sound cards with seek bars, per-clip volume, and hotkey indicators.](docs/readme/dashboard.png) | ![Settings & Guide tab — GPU preset selector, pitch shift, noise gate threshold, chunk size, context window, and index rate controls.](docs/readme/settings-guide.png) |

## Architecture

| Area | Source | Responsibility |
| --- | --- | --- |
| Application entry | [`main.py`](main.py) | Process coordinator, launches voice engine server, opens main window |
| Main window | [`soundboard/ui/main_window.py`](soundboard/ui/main_window.py) | Tab layout (Soundboard, Voice Changer, Audio Routing, Settings & Guide) |
| Soundboard tab | [`soundboard/ui/`](soundboard/ui/) | Profile tabs, folder/section grid, sound cards, seek bars, per-clip volume |
| Audio engine | [`soundboard/audio_engine.py`](soundboard/audio_engine.py) | WASAPI playback, virtual cable mixing, ducking |
| Hotkey manager | [`soundboard/hotkey_manager.py`](soundboard/hotkey_manager.py) | Global `pynput` listener, fullscreen-safe hotkey dispatch |
| Voice engine server | [`voice_engine/server.py`](voice_engine/server.py) | RVC v2 inference loop, socket IPC, model loading |
| Voice changer client | [`soundboard/voice_changer.py`](soundboard/voice_changer.py) | Mic capture, noise gate, RNNoise, socket send, monitor mix |
| Config | [`soundboard/config_manager.py`](soundboard/config_manager.py) | JSON schema, profile CRUD, path resolution |
| VB-Audio installer | [`vbcable/`](vbcable/) | Bundled VBCABLE_Setup_x64.exe and install_vbcable.bat |

State is local to each subsystem. The voice engine owns its CUDA context; the soundboard owns the WASAPI streams; the main window holds no audio state directly.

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
- Male to Miku pitch: `+12 st` (`+10` to `+14` depending on natural pitch)
- Female to Miku pitch: `0` to `+4 st`
- Keep `index_rate = 0.0` on 12 GB / GTX 1650 — the `miku_power` FAISS index stays unloaded and saves ~1.4 GB RAM
- Set the noise gate just above your quiet room level shown on the live mic level bar to prevent background noise from triggering RVC chirps

## Setup

### Option A — Prebuilt `.exe`

<a href="https://drive.google.com/file/d/1OxlVas88pPxL8e4p7QDZ31SRbCrp-sCv/view?usp=sharing">
  <img src="https://img.shields.io/badge/Download%20MikuBoard.exe-39C5BB?style=for-the-badge&logoColor=0F111A&logo=windows" alt="Download MikuBoard.exe" />
</a>

Place `MikuBoard.exe` next to `voice_engine/`, `assets/`, and `soundboard_config.json`, then double-click it. The Soundboard tab works immediately; Voice Changer requires the `voice_engine` environment below.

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
# Instant launch from terminal
.\venv_rvc\Scripts\python.exe main.py
```

Or double-click `run_soundboard.bat`, or use the prebuilt `MikuBoard.exe` (allow ~5–9 s for one-file unpack on first launch).

### Discord / Roblox routing

1. In the **Audio Routing** tab: set Physical Microphone to your USB/headset mic, Virtual Output to `CABLE Input (VB-Audio Virtual Cable)`, and Earphones to your headphones.
2. In Discord or Roblox, set Input Device to `CABLE Output (VB-Audio Virtual Cable)`.
3. Disable Krisp / noise suppression in Discord so soundboard clips and converted vocals are not chopped.

### Live mic benchmark

```powershell
# Fast mode — 30 s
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
docs/readme/         curated README media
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
