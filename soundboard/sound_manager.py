import os
import math
import uuid
import numpy as np
import soundfile as sf
from typing import Dict, List, Optional, Any, Tuple

try:
    from scipy.signal import resample_poly as _scipy_resample
    _HAS_SCIPY = True
except ImportError:
    _HAS_SCIPY = False


def _high_quality_resample(data: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
    """
    Resample audio using polyphase filtering (scipy) if available,
    otherwise fall back to linear interpolation.
    Polyphase resampling preserves high frequencies correctly and
    avoids aliasing that makes sounds inaudible on the other side.
    """
    if orig_sr == target_sr:
        return data
    g = math.gcd(orig_sr, target_sr)
    up = target_sr // g
    down = orig_sr // g
    if _HAS_SCIPY:
        ch0 = _scipy_resample(data[:, 0].astype(np.float64), up, down).astype(np.float32)
        ch1 = _scipy_resample(data[:, 1].astype(np.float64), up, down).astype(np.float32)
        return np.column_stack((ch0, ch1))
    else:
        old_len = len(data)
        new_len = int(round(old_len * target_sr / orig_sr))
        old_idx = np.linspace(0, old_len - 1, old_len)
        new_idx = np.linspace(0, old_len - 1, new_len)
        resampled = np.empty((new_len, 2), dtype=np.float32)
        resampled[:, 0] = np.interp(new_idx, old_idx, data[:, 0])
        resampled[:, 1] = np.interp(new_idx, old_idx, data[:, 1])
        return resampled


class SoundItem:
    """Represents a soundboard button item with configuration, cached audio data, and live seek position."""
    def __init__(self, sound_id: str, name: str, file_path: str,
                 hotkey: str = "", volume: float = 1.0,
                 color: str = "#3B82F6", mode: str = "toggle", loop: bool = False,
                 tab: str = "General", folder: str = "Main", section: str = "Main"):
        self.id = sound_id
        self.name = name
        self.file_path = file_path
        self.hotkey = hotkey.upper().strip()
        self.volume = volume
        self.color = color
        self.mode = mode
        self.loop = loop
        self.tab = tab or "General"
        self.folder = folder or "Main"
        self.section = section or "Main"

        self.audio_data: Optional[np.ndarray] = None
        self.duration_seconds: float = 0.0
        self.current_position: float = 0.0 # live seek position
        self.load_error: Optional[str] = None

    @property
    def is_quick(self) -> bool:
        """Returns True if the sound length is below 20 seconds, False if 20s or longer."""
        return self.duration_seconds < 20.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "file_path": self.file_path,
            "hotkey": self.hotkey,
            "volume": self.volume,
            "color": self.color,
            "mode": self.mode,
            "loop": self.loop,
            "tab": self.tab,
            "folder": self.folder,
            "section": self.section
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SoundItem":
        tab = data.get("tab", "General")
        if "folder" in data:
            folder = data.get("folder") or "Main"
            section = data.get("section") or data.get("sub_section") or "Main"
        else:
            # Backwards compatibility: earlier config used 'section' as folder boundary
            folder = data.get("section") or "Main"
            section = data.get("sub_section") or "Main"

        return cls(
            sound_id=data.get("id", str(uuid.uuid4())[:8]),
            name=data.get("name", "Unnamed Sound"),
            file_path=data.get("file_path", ""),
            hotkey=data.get("hotkey", ""),
            volume=float(data.get("volume", 1.0)),
            color=data.get("color", "#3B82F6"),
            mode=data.get("mode", "toggle"),
            loop=bool(data.get("loop", False)),
            tab=tab,
            folder=folder,
            section=section
        )


class SoundManager:
    """Manages audio file loading, memory caching, and format conversion."""
    def __init__(self, target_samplerate: int = 44100):
        self.target_sr = target_samplerate
        self.sounds: Dict[str, SoundItem] = {}

    def load_audio_file(self, file_path: str) -> Tuple[np.ndarray, float]:
        """Loads an audio file, converts mono->stereo, and resamples to target_sr using high-quality polyphase filtering."""
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Audio file not found: {file_path}")

        data, original_sr = sf.read(file_path, dtype='float32')

        # Convert mono to stereo
        if data.ndim == 1:
            data = np.column_stack((data, data))
        elif data.shape[1] > 2:
            data = data[:, :2]

        # High-quality resample if sample rate doesn't match target
        data = _high_quality_resample(data, original_sr, self.target_sr)

        # Smart peak normalization (0.92 ceiling) so all sounds punch through VOIP noise gates reliably
        peak = float(np.max(np.abs(data)))
        if peak > 1e-4:
            data = data * (0.92 / peak)

        duration = len(data) / self.target_sr
        return data, duration

    def add_sound(self, name: str, file_path: str, hotkey: str = "",
                  volume: float = 1.0, color: str = "#3B82F6",
                  mode: str = "toggle", loop: bool = False,
                  sound_id: Optional[str] = None,
                  tab: str = "General", folder: str = "Main", section: str = "Main") -> SoundItem:
        sid = sound_id or str(uuid.uuid4())[:8]
        item = SoundItem(
            sound_id=sid,
            name=name,
            file_path=file_path,
            hotkey=hotkey,
            volume=volume,
            color=color,
            mode=mode,
            loop=loop,
            tab=tab,
            folder=folder,
            section=section
        )
        self.reload_sound_data(item)
        self.sounds[sid] = item
        return item

    def reload_sound_data(self, item: SoundItem):
        """Loads audio array into memory."""
        try:
            data, duration = self.load_audio_file(item.file_path)
            item.audio_data = data
            item.duration_seconds = duration
            item.current_position = 0.0
            item.load_error = None
        except Exception as e:
            item.audio_data = None
            item.duration_seconds = 0.0
            item.load_error = str(e)

    def remove_sound(self, sound_id: str) -> bool:
        if sound_id in self.sounds:
            del self.sounds[sound_id]
            return True
        return False

    def get_sound(self, sound_id: str) -> Optional[SoundItem]:
        return self.sounds.get(sound_id)

    def get_all_sounds(self) -> List[SoundItem]:
        return list(self.sounds.values())

    def get_quick_sounds(self) -> List[SoundItem]:
        """Returns all sounds with duration below 20 seconds."""
        return [s for s in self.sounds.values() if s.is_quick]

    def get_long_sounds(self) -> List[SoundItem]:
        """Returns all sounds with duration 20 seconds or longer."""
        return [s for s in self.sounds.values() if not s.is_quick]

    def find_by_hotkey(self, hotkey_str: str) -> Optional[SoundItem]:
        hk_norm = hotkey_str.upper().strip()
        if not hk_norm:
            return None
        for item in self.sounds.values():
            if item.hotkey == hk_norm:
                return item
        return None
