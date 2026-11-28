<p align="center">
  <img src="assets/header.svg" alt="MikuBoard" width="100%">
</p>

# MikuBoard — Real-Time Hatsune Miku Voice Changer & Virtual Mic Soundboard

**MikuBoard** is a Windows desktop application that combines an ultra-low latency **Soundboard** with an optional real-time **Hatsune Miku RVC Voice Changer** in two clean, separated studio tabs. It mixes your converted (or raw) microphone audio together with soundboard clips and music into a virtual microphone (**VB-Audio Virtual Cable**) for **Discord, Roblox Voice Chat, VRChat, OBS, and PC games**, while giving you clean headphone monitoring.

---

## What It Is For

- **Real-Time Voice Conversion (RVC v2)**: Transform your microphone into Hatsune Miku voices (`miku_default`, `miku_mellow`, `miku_power`, or any RVC v2 `.pth` model) via a separate CUDA inference server process (`voice_engine/server.py`) so the UI and audio callbacks never freeze.
- **Dedicated Soundboard Studio**: Organize clips and full songs by Profile/Tab, Folder, Quick (`<20s`) vs. Long (`>=20s`), and global hotkeys (works inside fullscreen games), with live seekbars and per-clip volume.
- **Zero Dry-Mic Echo / Noise Protection**:
  - **Monitor Converted Voice Only**: Hear only your converted voice in headphones when VC is active (no double-voice delay).
  - **Noise Gate + RNNoise**: RMS gate with attack/hold/release + optional `pyrnnoise` noise suppression skips GPU conversion during silence and prevents background-noise chirps.
  - **Fast & Quality Presets**:
    - **Fast Mode**: Low-latency `pm` F0 pitch extraction (`~69–83 ms` per 4096 chunk) for snappy conversation.
    - **Quality Mode**: Smooth `rmvpe` extraction (`chunk=12288`, `context=0.5s`, `crossfade=50ms`) with a no-dropout jitter prebuffer (`600 ms` default) and smooth underrun fades instead of harsh dropouts.

---

## System Requirements

### Minimum (Soundboard + Fast Voice Changer)
- **OS**: Windows 10 / Windows 11 (64-bit, WASAPI support)
- **Python**: Python **3.11 (64-bit)** *(required by `fairseq`, `numpy==1.23.5`, and `faiss-cpu==1.7.3` in `voice_engine`)*
- **GPU**: NVIDIA GPU with **4 GB VRAM** (e.g., GTX 1650 or newer, CUDA 11.8)
- **RAM**: **12 GB** system RAM (8 GB minimum if `index_rate = 0.0`)
- **Audio Driver**: [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) (installer included in `vbcable/`)

### Recommended (Quality Mode / Using `.index` Files)
- **GPU**: NVIDIA RTX 2060 / 3060+ (**6–8+ GB VRAM**)
- **RAM**: **16 GB+** system RAM (large `.index` files like `miku_power` require ~1.4 GB free RAM)
- **Storage**: ~5 GB free for Python virtual environments, base models (`hubert_base.pt`, `rmvpe.pt`), and voice models

---

## Recommended Settings by GPU / System

| System / GPU Tier | Mode Preset | F0 Method | Chunk Size | Context | Index Rate | Noise Suppress | Expected Per-Chunk / Delay |
|---|---|---|---:|---:|---:|---|---|
| **GTX 1650 (4 GB VRAM, 12 GB RAM)** — *Low Latency* | **Fast** | `pm` | `4096` | `0.25 s` | `0.0` | ON | `~69–83 ms` (~200 ms total) |
| **GTX 1650 (4 GB VRAM, 12 GB RAM)** — *Smooth Clean* | **Quality** | `rmvpe` | `12288` | `0.50 s` | `0.0` | OFF *(Gate ON)* | `~125 ms` (RTF `0.49`, ~1.0 s total w/ 600 ms prebuf) |
| **GTX 1660 / RTX 2060 (6 GB VRAM, 16 GB RAM)** | **Quality** | `rmvpe` | `8192` | `0.50 s` | `0.0–0.3` | Optional | RTF `< 0.5`, ~850 ms total |
| **RTX 3060 / 4060+ (8+ GB VRAM, 16+ GB RAM)** | **Fast** or **Quality** | `rmvpe` | `4096`–`8192` | `0.50 s` | `0.3–0.5` | Optional | Near real-time even with `rmvpe` + FAISS index |
| **Weak GPU / Integrated Graphics (CPU-only RVC)** | *Soundboard Only* | `pm` | `12288`–`16384` | `0.15 s` | `0.0` | ON | Soundboard runs at <20 ms; RVC on CPU is slow (`RTF > 1.0`) |

### Voice Tips
- **Male → Hatsune Miku pitch**: Set **Pitch Shift** to **`+12 st`** (`+10` to `+14 st` depending on your natural pitch).
- **Female → Hatsune Miku pitch**: Set **Pitch Shift** to **`0 st`** to **`+4 st`**.
- **Keep `index_rate = 0.0` on 12 GB RAM / GTX 1650**: Large FAISS `.index` files (e.g., `miku_power` at ~1.4 GB) stay unloaded when `index_rate` is `0.0`, saving RAM and avoiding search latency spikes.
- **Noise Gate**: Set the **Gate** slider (default `-45 dB`) just above your quiet room level shown on the **Live Mic Level** bar so breathing and fan hum do not trigger RVC chirps.

---

## How to Download or Clone

### Option A: Download Prebuilt `.exe` (Windows)
1. Go to the **Releases** page on GitHub and download `MikuBoard.exe` *(if published)*.
2. Place `MikuBoard.exe` inside your `MikuBoard` folder (alongside `voice_engine\`, `assets\`, and `soundboard_config.json`) and **double-click `MikuBoard.exe`**.
   *(You will still need the `voice_engine` environment set up below if you want AI Voice Changer enabled; Soundboard works standalone.)*

### Option B: Clone from GitHub & Build from Source
1. **Clone the repository**:
   ```bash
   git clone https://github.com/jmmendez-ops/MikuBoard.git
   cd MikuBoard
   ```
   *(Or click **Code → Download ZIP** on GitHub and extract to `E:\MikuBoard`.)*

2. **Install VB-Audio Virtual Cable**:
   - Run `install_vbcable.bat` as Administrator (or run `vbcable\VBCABLE_Setup_x64.exe`), then reboot if prompted.

3. **Create the App / UI Environment (`venv_rvc`)** using **Python 3.11**:
   ```powershell
   py -3.11 -m venv venv_rvc
   .\venv_rvc\Scripts\pip install -r requirements.txt
   ```

4. **Create the Isolated Voice Engine Environment (`voice_engine\venv`)**:
   ```bat
   voice_engine\setup_env.bat
   ```
   This installs PyTorch 2.1.2 (CUDA 11.8), `fairseq`, `faiss-cpu`, `parselmouth`, `soxr`, and `rvc-python` inside `voice_engine\venv\`, keeping UI dependencies separate. Base models (`hubert_base.pt`, `rmvpe.pt`) download automatically on first launch.

5. **Add Your RVC Voice Models** (not included in repo):
   Place your voice model folders in `D:\voices\` (or configure `voices_dir` in `soundboard_config.json`):
   ```text
   D:\voices\
   ├── miku_default\
   │   ├── miku_default_rvc.pth
   │   └── added_..._miku_default_rvc_v2.index   (optional)
   ├── miku_mellow\
   │   └── miku_mellow_rvc.pth
   └── miku_power\
       └── miku_power_rvc.pth
   ```

6. **(Optional) Build Double-Clickable `MikuBoard.exe`**:
   ```bat
   build_exe.bat
   ```
   Outputs `MikuBoard.exe` right in the project root folder.

---

## How to Run

- **Double-click `MikuBoard.exe`** (wait ~5–9s for initial one-file unpack), **or**
- **Double-click `run_soundboard.bat`**, **or**
- **From terminal (instant launch)**:
  ```powershell
  .\venv_rvc\Scripts\python.exe main.py
  ```

### Discord / Roblox Routing Setup
1. Open the **`Audio Routing`** tab in MikuBoard:
   - **Physical Microphone**: Your USB/headset mic
   - **Virtual Output (To Discord)**: `CABLE Input (VB-Audio Virtual Cable)`
   - **Earphones / Headphones**: Your headphones
2. In **Discord / Roblox**, set your **Input Device** to `CABLE Output (VB-Audio Virtual Cable)`.
3. In Discord Voice Settings, set **Noise Suppression** to `None` or `Standard` (disable Krisp so soundboard clips and converted vocals aren't chopped).

### Live Mic Benchmark CLI (Optional)
```powershell
# Fast mode live mic test (30s)
.\venv_rvc\Scripts\python.exe voice_engine\live_mic_test.py --input-device 2 --output-device 4 --pitch 12

# Quality mode live mic test (30s)
.\venv_rvc\Scripts\python.exe voice_engine\live_mic_test.py --mode quality --input-device 2 --output-device 4 --pitch 12

# Quality chunk sweep (20s each for 8192, 12288, 16384)
.\venv_rvc\Scripts\python.exe voice_engine\live_mic_test.py --sweep-quality --input-device 2 --output-device 4 --pitch 12
```

---

## Credits

- **Hatsune Miku Character & Original Voice Concept**: © **Crypton Future Media, Inc.**
- **RVC v2 Voice Models (`miku_default_rvc`, `miku_mellow_rvc`, `miku_power_rvc`)**: Credits to the respective **RVC community model creators / trainers** who trained and shared these Hatsune Miku RVC v2 checkpoints and FAISS indices. *(Model `.pth` and `.index` weights are NOT included in this repository—please obtain them from their original creators and respect their terms of use.)*
- **Voice Conversion & Audio Open-Source Projects**:
  - **RVC / Applio / `rvc-python`** — Retrieval-based Voice Conversion framework
  - **HuBERT (`fairseq`)** — Content feature extraction by Meta AI
  - **RMVPE** — Robust Model for Vocal Pitch Estimation
  - **RNNoise / `pyrnnoise`** — Xiph.Org real-time recurrent noise suppression
  - **VB-Audio Software** — [VB-Audio Virtual Cable](https://vb-audio.com/Cable/)
  - **CustomTkinter, `sounddevice`, `soundfile`, `soxr`, `SciPy`, `NumPy`, `pynput`** — UI and audio pipeline libraries
