import threading
import time
import numpy as np
import sounddevice as sd
from typing import List, Dict, Optional, Tuple

class SmoothAudioRingBuffer:
    """
    Jitter-resilient circular ring buffer for real-time microphone pass-through.
    Maintains a smooth pre-buffered cushion to eliminate audio dropouts and micro-stuttering.
    Never resets to silence when minor buffer jitter occurs.
    """
    def __init__(self, size: int = 131072, channels: int = 2, target_buffer: int = 2048, max_buffer: int = 16384):
        self.size = size
        self.channels = channels
        self.buffer = np.zeros((size, channels), dtype=np.float32)
        self.write_pos = 0
        self.read_pos = 0
        self.target_buffer = target_buffer
        self.max_buffer = max_buffer
        self.has_started = False

    def write(self, data: np.ndarray):
        n = len(data)
        if n >= self.size:
            data = data[-self.size:]
            n = self.size

        end = self.write_pos + n
        if end <= self.size:
            self.buffer[self.write_pos:end] = data
        else:
            first = self.size - self.write_pos
            self.buffer[self.write_pos:] = data[:first]
            self.buffer[:end - self.size] = data[first:]
        self.write_pos = end % self.size

        avail = (self.write_pos - self.read_pos) % self.size
        if not self.has_started and avail >= self.target_buffer:
            self.has_started = True

    def read(self, n: int) -> np.ndarray:
        if not self.has_started:
            return np.zeros((n, self.channels), dtype=np.float32)

        avail = (self.write_pos - self.read_pos) % self.size
        if avail == 0:
            return np.zeros((n, self.channels), dtype=np.float32)

        # Cap clock drift smoothly without sudden skipping chunks
        if avail > self.max_buffer:
            skip = min(avail - self.target_buffer, n)
            self.read_pos = (self.read_pos + skip) % self.size
            avail = (self.write_pos - self.read_pos) % self.size

        take = min(n, avail)
        out = np.zeros((n, self.channels), dtype=np.float32)

        end = self.read_pos + take
        if end <= self.size:
            out[:take] = self.buffer[self.read_pos:end]
        else:
            first = self.size - self.read_pos
            out[:first] = self.buffer[self.read_pos:]
            out[first:take] = self.buffer[:end - self.size]
        self.read_pos = end % self.size
        return out

    def clear(self):
        self.buffer.fill(0)
        self.write_pos = 0
        self.read_pos = 0
        self.has_started = False


class ActiveSoundInstance:
    """Tracks playback position of a currently playing sound clip with live seeking."""
    def __init__(self, sound_id: str, audio_data: np.ndarray, volume: float = 1.0, loop: bool = False, initial_pos: int = 0):
        self.sound_id = sound_id
        self.audio_data = audio_data # Shape: (samples, 2), float32
        self.volume = volume
        self.loop = loop
        self.length = len(audio_data)
        self.pos_hp = max(0, min(self.length, initial_pos))
        self.pos_vm = max(0, min(self.length, initial_pos))

    def seek(self, target_sample: int):
        target = max(0, min(self.length, target_sample))
        self.pos_hp = target
        self.pos_vm = target

    def is_finished(self, vm_active: bool = True, hp_active: bool = True) -> bool:
        if self.loop:
            return False
        if not vm_active and not hp_active:
            return (self.pos_hp >= self.length) and (self.pos_vm >= self.length)
        hp_done = (self.pos_hp >= self.length) if hp_active else True
        vm_done = (self.pos_vm >= self.length) if vm_active else True
        return hp_done and vm_done


class SoundboardEngine:
    """
    Real-time audio engine with resilient independent stream management:
    - Native WASAPI driver support for zero-jitter, glitch-free audio on Windows 11.
    - Earphones stream always plays sounds reliably even if virtual mic changes.
    - Virtual output streams mic + soundboard to Discord/Roblox/Meet.
    - Jitter-free ring buffer for smooth speech pass-through.
    """
    def __init__(self, mic_device: Optional[int] = None,
                 virtual_out_device: Optional[int] = None,
                 headphone_device: Optional[int] = None,
                 samplerate: int = 48000,
                 blocksize: int = 1024):
        self.samplerate = samplerate
        self.blocksize = blocksize

        self.mic_device = mic_device
        self.virtual_out = virtual_out_device
        self.headphone_out = headphone_device

        # Volumes
        self.mic_volume = 1.0
        self.sb_mic_volume = 1.0
        self.sb_hp_volume = 1.0
        self.sidetone_volume = 1.0

        # Mutes & Toggles
        self.mic_muted = False
        self.sb_muted = False
        self.sidetone_enabled = False

        # State
        self.lock = threading.RLock()
        self.active_sounds: List[ActiveSoundInstance] = []
        self.mic_buffer = SmoothAudioRingBuffer(size=131072, channels=2, target_buffer=2048, max_buffer=16384)
        self.sidetone_buffer = SmoothAudioRingBuffer(size=131072, channels=2, target_buffer=1024, max_buffer=8192)

        # Real-time peak levels
        self.peak_mic_in = 0.0
        self.peak_virtual_out = 0.0
        self.peak_hp_out = 0.0

        # Stream references
        self.is_running = False
        self.stream_mic: Optional[sd.InputStream] = None
        self.stream_hp: Optional[sd.OutputStream] = None
        self.stream_vm: Optional[sd.OutputStream] = None
        self.status_description = "Ready"

        # Voice changer (optional, set by MainWindow)
        self.voice_changer: Optional['VoiceChangerClient'] = None
        self.vc_fallback: str = 'dry'  # 'dry' = use original mic, 'silence' = mute if not ready
        # [VC-SIDETONE] When True and VC is ON+ready, suppress dry mic from sidetone_buffer
        # and feed VC-converted audio to it instead, so headphones hear only converted voice.
        self.monitor_converted_only: bool = True

    @staticmethod
    def get_devices() -> Dict[str, List[Dict]]:
        all_devs = sd.query_devices()
        hostapis = sd.query_hostapis()

        inputs = []
        outputs = []
        for i, d in enumerate(all_devs):
            api_name = hostapis[d['hostapi']]['name'] if d['hostapi'] < len(hostapis) else "Unknown"
            is_wasapi = "wasapi" in api_name.lower()
            tag = " [Recommended]" if is_wasapi else ""
            info = {
                'index': i,
                'name': d['name'],
                'channels_in': d['max_input_channels'],
                'channels_out': d['max_output_channels'],
                'hostapi': api_name,
                'is_wasapi': is_wasapi,
                'display': f"{d['name']} ({api_name}){tag}"
            }
            if d['max_input_channels'] > 0:
                inputs.append(info)
            if d['max_output_channels'] > 0:
                outputs.append(info)

        # Prioritize WASAPI devices at the top of selection dropdowns
        inputs.sort(key=lambda x: (not x['is_wasapi'], x['index']))
        outputs.sort(key=lambda x: (not x['is_wasapi'], x['index']))
        return {'inputs': inputs, 'outputs': outputs}

    @staticmethod
    def resolve_valid_device(device_idx: Optional[int], device_name: str, is_input: bool) -> Optional[int]:
        """Validates that a device index is active and matches requested input/output direction, preferring WASAPI."""
        all_devs = sd.query_devices()
        hostapis = sd.query_hostapis()
        wasapi_api_idx = next((i for i, h in enumerate(hostapis) if 'wasapi' in h['name'].lower()), None)

        # 1. Check if cached index is valid and has correct direction
        if device_idx is not None and 0 <= device_idx < len(all_devs):
            d = all_devs[device_idx]
            ch = d['max_input_channels'] if is_input else d['max_output_channels']
            if ch > 0:
                if not device_name or device_name.lower() in d['name'].lower():
                    return device_idx

        # 2. Prefer WASAPI device by name
        if device_name and wasapi_api_idx is not None:
            for i, d in enumerate(all_devs):
                if d['hostapi'] == wasapi_api_idx:
                    ch = d['max_input_channels'] if is_input else d['max_output_channels']
                    if ch > 0 and device_name.lower() in d['name'].lower():
                        return i

        # 3. Fallback search across all host APIs
        if device_name:
            for i, d in enumerate(all_devs):
                ch = d['max_input_channels'] if is_input else d['max_output_channels']
                if ch > 0 and device_name.lower() in d['name'].lower():
                    return i

        return None

    @staticmethod
    def detect_default_devices() -> Tuple[Optional[int], Optional[int], Optional[int]]:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        wasapi_api_idx = next((i for i, h in enumerate(hostapis) if 'wasapi' in h['name'].lower()), None)

        mic_idx = None
        virtual_out_idx = None
        hp_idx = None

        # Priority 1: WASAPI Devices (Low latency, zero jitter, native Windows 11 engine)
        if wasapi_api_idx is not None:
            for i, d in enumerate(devices):
                if d['hostapi'] == wasapi_api_idx and d['max_output_channels'] > 0:
                    nl = d['name'].lower()
                    if 'cable input' in nl or 'vb-audio' in nl:
                        virtual_out_idx = i
                        break

            for i, d in enumerate(devices):
                if d['hostapi'] == wasapi_api_idx and d['max_output_channels'] > 0:
                    nl = d['name'].lower()
                    if 'voicemod' in nl or 'cable' in nl or 'virtual' in nl:
                        continue
                    if 'ab13x' in nl or 'headphones' in nl or 'headset' in nl:
                        hp_idx = i
                        break

            for i, d in enumerate(devices):
                if d['hostapi'] == wasapi_api_idx and d['max_input_channels'] > 0:
                    nl = d['name'].lower()
                    if 'voicemod' in nl or 'cable' in nl or 'virtual' in nl or 'stereo mix' in nl:
                        continue
                    if 'ab13x' in nl or 'microphone' in nl or 'headset' in nl:
                        mic_idx = i
                        break

        # Priority 2: Fallback across all APIs if any endpoint not found on WASAPI
        if virtual_out_idx is None:
            for i, d in enumerate(devices):
                if d['max_output_channels'] > 0:
                    nl = d['name'].lower()
                    if 'cable input' in nl or 'vb-audio' in nl or 'dummy output' in nl:
                        virtual_out_idx = i
                        break

        if hp_idx is None:
            for i, d in enumerate(devices):
                if d['max_output_channels'] > 0:
                    nl = d['name'].lower()
                    if 'voicemod' in nl or 'cable' in nl or 'virtual' in nl:
                        continue
                    if 'ab13x' in nl or 'headphones' in nl or 'headset' in nl or 'speakers' in nl:
                        hp_idx = i
                        break

        if mic_idx is None:
            for i, d in enumerate(devices):
                if d['max_input_channels'] > 0:
                    nl = d['name'].lower()
                    if 'voicemod' in nl or 'cable' in nl or 'virtual' in nl:
                        continue
                    if 'ab13x' in nl or 'microphone' in nl or 'headset' in nl:
                        mic_idx = i
                        break

        return mic_idx, virtual_out_idx, hp_idx

    def play_sound(self, sound_id: str, audio_data: np.ndarray, volume: float = 1.0,
                   mode: str = "restart", loop: bool = False, start_seconds: float = 0.0):
        with self.lock:
            existing = [s for s in self.active_sounds if s.sound_id == sound_id]
            if mode == "toggle" and existing:
                self.stop_sound(sound_id)
                return False
            elif mode == "restart" and existing:
                self.active_sounds = [s for s in self.active_sounds if s.sound_id != sound_id]

            initial_pos = int(round(start_seconds * self.samplerate))
            instance = ActiveSoundInstance(
                sound_id=sound_id,
                audio_data=audio_data,
                volume=volume,
                loop=loop,
                initial_pos=initial_pos
            )
            self.active_sounds.append(instance)
            return True

    def seek_sound(self, sound_id: str, target_seconds: float):
        target_sample = int(round(target_seconds * self.samplerate))
        with self.lock:
            for s in self.active_sounds:
                if s.sound_id == sound_id:
                    s.seek(target_sample)

    def get_sound_progress(self, sound_id: str) -> Optional[Tuple[float, float, float]]:
        with self.lock:
            vm_up = self.stream_vm is not None
            hp_up = self.stream_hp is not None
            for s in self.active_sounds:
                if s.sound_id == sound_id and not s.is_finished(vm_up, hp_up):
                    pos = s.pos_hp if hp_up else s.pos_vm
                    cur_sec = pos / self.samplerate
                    tot_sec = s.length / self.samplerate
                    rem_sec = max(0.0, tot_sec - cur_sec)
                    return cur_sec, tot_sec, rem_sec
        return None

    def update_sound_volume(self, sound_id: str, volume: float) -> None:
        """Update the volume of a currently-playing sound instance in real time.

        Called from the UI thread on slider drag.  Python float assignment is
        atomic so we do NOT need to hold the lock — the callbacks only ever
        read s.volume, they never replace it.
        """
        for s in self.active_sounds:
            if s.sound_id == sound_id:
                s.volume = float(volume)

    def stop_sound(self, sound_id: str):
        with self.lock:
            self.active_sounds = [s for s in self.active_sounds if s.sound_id != sound_id]

    def is_sound_playing(self, sound_id: str) -> bool:
        with self.lock:
            vm_up = self.stream_vm is not None
            hp_up = self.stream_hp is not None
            return any(s.sound_id == sound_id and not s.is_finished(vm_up, hp_up) for s in self.active_sounds)

    def stop_all(self):
        with self.lock:
            self.active_sounds.clear()

    # --- Audio Callbacks ---
    # All callbacks are real-time and must NEVER block.
    # active_sounds is a list that is only *replaced* (never mutated in place) so
    # iteration is safe without a lock.  Position fields (pos_hp, pos_vm) are
    # only written by one callback each, so no lock needed there either.
    # We only take the lock briefly to swap in a new list during cleanup.

    def _mic_callback(self, indata, frames, time_info, status):
        peak = float(np.max(np.abs(indata))) if len(indata) > 0 else 0.0
        self.peak_mic_in = peak

        if self.mic_muted:
            return  # discard; ring buffer stays at zero

        if indata.shape[1] == 1:
            clean = np.column_stack((indata[:, 0], indata[:, 0]))
        else:
            clean = indata[:, :2].copy()

        # No lock — SmoothAudioRingBuffer is only written here and read in _vm_callback
        self.mic_buffer.write(clean)
        # [VC-SIDETONE] Suppress dry sidetone when VC is active and monitor_converted_only is on.
        # Converted audio is fed to sidetone_buffer in _vm_callback instead.
        _vc_active = (
            self.monitor_converted_only
            and self.voice_changer is not None
            and self.voice_changer.is_enabled
            and self.voice_changer.is_ready
        )
        if self.sidetone_enabled and self.sidetone_volume > 0.0 and not _vc_active:
            self.sidetone_buffer.write(clean)

    def _vm_callback(self, outdata, frames, time_info, status):
        outdata.fill(0.0)
        mixed = np.zeros((frames, 2), dtype=np.float32)

        # Mic pass-through — lock-free ring buffer read
        if not self.mic_muted:
            mic_samples = self.mic_buffer.read(frames)
            # --- VOICE CHANGER HOOK ---
            if self.voice_changer and self.voice_changer.is_enabled and not self.mic_muted:
                converted = self.voice_changer.convert_chunk(mic_samples, self.samplerate)
                if converted is not None:
                    mic_samples = converted
                    # [VC-SIDETONE] Route converted audio to headphone sidetone_buffer
                    if self.monitor_converted_only and self.sidetone_enabled and self.sidetone_volume > 0.0:
                        self.sidetone_buffer.write(mic_samples)
                elif self.vc_fallback == 'silence':
                    mic_samples = np.zeros_like(mic_samples)
                # else: use dry mic_samples as-is
            # --- END VOICE CHANGER HOOK ---
            mixed += mic_samples * self.mic_volume

        # Soundboard audio — iterate a snapshot; pos_vm is ONLY written here
        sounds = self.active_sounds  # atomic reference read
        for s in sounds:
            vol = s.volume * self.sb_mic_volume
            avail = s.length - s.pos_vm
            if avail > 0:
                take = min(frames, avail)
                mixed[:take] += s.audio_data[s.pos_vm:s.pos_vm + take] * vol
                s.pos_vm += take
            elif s.loop:
                s.pos_vm = 0
                take = min(frames, s.length)
                mixed[:take] += s.audio_data[:take] * vol
                s.pos_vm = take

        # Soft saturation limiter — smooth analog curve without block discontinuities
        peak = float(np.max(np.abs(mixed))) if mixed.size > 0 else 0.0
        if peak > 0.98:
            mixed = np.tanh(mixed)
        outdata[:] = mixed
        self.peak_virtual_out = min(1.0, peak)

    def _hp_callback(self, outdata, frames, time_info, status):
        outdata.fill(0.0)
        mixed = np.zeros((frames, 2), dtype=np.float32)

        # Sidetone: Hear my own voice in earphones/headphones
        if self.sidetone_enabled and not self.mic_muted and self.sidetone_volume > 0.0:
            st_samples = self.sidetone_buffer.read(frames)
            mixed += st_samples * self.sidetone_volume

        # Soundboard audio — iterate snapshot; pos_hp is ONLY written here
        sounds = self.active_sounds  # atomic reference read
        for s in sounds:
            vol = s.volume * self.sb_hp_volume
            avail = s.length - s.pos_hp
            if avail > 0:
                take = min(frames, avail)
                mixed[:take] += s.audio_data[s.pos_hp:s.pos_hp + take] * vol
                s.pos_hp += take
            elif s.loop:
                s.pos_hp = 0
                take = min(frames, s.length)
                mixed[:take] += s.audio_data[:take] * vol
                s.pos_hp = take

        # Garbage-collect sounds finished on BOTH outputs; brief lock to swap list
        vm_up = self.stream_vm is not None
        hp_up = self.stream_hp is not None
        finished = [s for s in sounds if s.is_finished(vm_up, hp_up)]
        if finished:
            with self.lock:
                self.active_sounds = [s for s in self.active_sounds
                                      if not s.is_finished(vm_up, hp_up)]

        # Soft saturation limiter — smooth analog curve without block discontinuities
        peak = float(np.max(np.abs(mixed))) if mixed.size > 0 else 0.0
        if peak > 0.98:
            mixed = np.tanh(mixed)
        outdata[:] = mixed
        self.peak_hp_out = min(1.0, peak)

    def start(self) -> bool:
        """Starts audio streams independently so headphones NEVER fail to play.
        Auto-negotiates sample rate per device to avoid resampling artifacts."""
        self.stop()
        self.status_description = ""

        def _open_output(device_idx: int, label: str, callback):
            """Try opening at engine SR, then at device default SR."""
            for sr in [self.samplerate, int(sd.query_devices(device_idx)['default_samplerate'])]:
                try:
                    s = sd.OutputStream(device=device_idx, channels=2, samplerate=sr,
                                        blocksize=self.blocksize, callback=callback)
                    s.start()
                    if sr != self.samplerate:
                        print(f"Note: {label} opened at {sr}Hz (device default)")
                    return s
                except Exception as e:
                    print(f"Warning: {label} @ {sr}Hz failed: {e}")
            return None

        def _open_input(device_idx: int, label: str, callback):
            """Try opening mic at engine SR with 1 or 2 channels."""
            dev_info = sd.query_devices(device_idx)
            max_ch = dev_info['max_input_channels']
            for ch in [min(2, max_ch), 1]:
                for sr in [self.samplerate, int(dev_info['default_samplerate'])]:
                    try:
                        s = sd.InputStream(device=device_idx, channels=ch, samplerate=sr,
                                           blocksize=self.blocksize, callback=callback)
                        s.start()
                        return s
                    except Exception as e:
                        print(f"Warning: {label} @ {sr}Hz/{ch}ch failed: {e}")
            return None

        # 1. HEADPHONES — user always hears sounds locally
        if self.headphone_out is not None:
            self.stream_hp = _open_output(self.headphone_out, "Headphones", self._hp_callback)

        # 2. VIRTUAL OUTPUT — sends soundboard + mic to Roblox/Meet/Discord
        if self.virtual_out is not None:
            self.stream_vm = _open_output(self.virtual_out, "Virtual Mic Output", self._vm_callback)

        # 3. PHYSICAL MICROPHONE — user's voice captured and routed through
        if self.mic_device is not None:
            self.stream_mic = _open_input(self.mic_device, "Microphone", self._mic_callback)

        self.is_running = (self.stream_hp is not None or self.stream_vm is not None)

        if self.stream_hp is not None and self.stream_vm is not None:
            self.status_description = "● LIVE MIXER RUNNING (Discord + Earphones)"
        elif self.stream_hp is not None:
            self.status_description = "● EARPHONES ACTIVE (Virtual Mic Offline)"
        elif self.stream_vm is not None:
            self.status_description = "● VIRTUAL MIC ACTIVE (Earphones Offline)"
        else:
            self.status_description = "● AUDIO ERROR - Check Devices"

        return self.is_running

    def stop(self):
        self.is_running = False
        with self.lock:
            self.active_sounds.clear()
            self.mic_buffer.clear()

        for stream in (self.stream_mic, self.stream_vm, self.stream_hp):
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
        self.stream_mic = None
        self.stream_vm = None
        self.stream_hp = None

    def play_test_tone(self, target: str = "headphones"):
        t = np.linspace(0, 0.4, int(self.samplerate * 0.4), endpoint=False)
        env = np.exp(-5.0 * t)
        tone = (0.3 * np.sin(2 * np.pi * 587.33 * t) + 0.3 * np.sin(2 * np.pi * 880.0 * t)) * env
        stereo_tone = np.column_stack((tone, tone)).astype(np.float32)

        if target == "headphones" and self.headphone_out is not None:
            sd.play(stereo_tone, samplerate=self.samplerate, device=self.headphone_out)
        elif target == "virtual" and self.virtual_out is not None:
            sd.play(stereo_tone, samplerate=self.samplerate, device=self.virtual_out)
