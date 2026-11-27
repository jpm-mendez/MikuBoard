import json
import os
import sys
from typing import Dict, Any, List


def get_app_root() -> str:
    """Resolve project/app root whether running from source or PyInstaller .exe."""
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        for candidate in (exe_dir, os.path.dirname(exe_dir)):
            if (
                os.path.exists(os.path.join(candidate, "soundboard_config.json"))
                or os.path.isdir(os.path.join(candidate, "voice_engine"))
            ):
                return candidate
        return exe_dir
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


DEFAULT_CONFIG_PATH = os.path.join(get_app_root(), "soundboard_config.json")

class ConfigManager:
    """Handles persistent storage of soundboard profile, hotkeys, and audio device mappings."""
    def __init__(self, config_path: str = DEFAULT_CONFIG_PATH):
        self.config_path = config_path

    def load(self) -> Dict[str, Any]:
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8-sig") as f:
                    return json.load(f)
            except Exception as e:
                print(f"Warning: Could not read config file ({e}), using defaults.")

        return self.get_default_config()

    def save(self, config_data: Dict[str, Any]):
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(config_data, f, indent=2)
        except Exception as e:
            print(f"Error saving config: {e}")

    @staticmethod
    def get_default_config() -> Dict[str, Any]:
        return {
            "devices": {
                "mic_index": None,
                "virtual_out_index": None,
                "headphone_index": None,
                "mic_name": "",
                "virtual_out_name": "",
                "headphone_name": ""
            },
            "volumes": {
                "mic_volume": 1.0,
                "sb_mic_volume": 1.0,
                "sb_hp_volume": 0.8,
                "sidetone_volume": 0.0
            },
            "toggles": {
                "mic_muted": False,
                "sb_muted": False,
                "sidetone_enabled": False
            },
            "stop_all_hotkey": "F12",
            "voice_changer": {
                "enabled": False,
                "current_voice": "miku_default",
                "voices_dir": "D:\\voices",
                "pitch_semitones": 12,
                "index_rate": 0.0,
                "f0_method": "pm",
                "chunk_size": 4096,
                "context_sec": 0.25,
                "crossfade_ms": 30.0,
                "low_latency": False,
                "auto_tune": True,
                "fallback": "dry",
                "monitor_converted_only": True,
                "gate_threshold_db": -45.0,
                "noise_suppression": True,
                "quality_mode": "Fast",
                "quality_prebuffer_ms": 600.0
            },
            "tabs": {
                "General": ["Main"],
                "Donald Trump": ["Greetings", "Speech", "Curses"],
                "Hatsune Miku": ["Greetings", "Singing", "Phrases"],
                "Female": ["Greetings", "Reactions"],
                "Male": ["Greetings", "Reactions"]
            },
            "sounds": []
        }
