import os
import sys
import time
import threading
import ctypes
import ctypes.wintypes
import tkinter as tk
import customtkinter as ctk
from tkinter import filedialog, messagebox
from typing import Dict, Optional, List

from soundboard.audio_engine import SoundboardEngine
from soundboard.sound_manager import SoundManager, SoundItem
from soundboard.hotkey_manager import HotkeyManager
from soundboard.config_manager import ConfigManager, get_app_root
from soundboard.ui.vu_meter import VUMeter
from soundboard.ui.sound_card import SoundCard
from soundboard.ui.move_dialog import MoveSoundDialog
from soundboard.ui.duplicate_dialog import DuplicateSoundDialog

try:
    from soundboard.voice_changer import VoiceChangerClient
    _HAS_VOICE_CHANGER = True
except Exception:
    VoiceChangerClient = None  # type: ignore
    _HAS_VOICE_CHANGER = False

# Appearance
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

PALETTE_COLORS = [
    "#39C5BB", "#3B82F6", "#10B981", "#8B5CF6",
    "#F59E0B", "#EC4899", "#06B6D4", "#F97316"
]

class MainWindow(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("MikuBoard - Voice Changer & Soundboard")
        self.configure(fg_color="#0F111A")
        self.minsize(780, 520)
        self.resizable(True, True)

        # Base directories (handles both source and frozen .exe)
        self.root_dir = get_app_root()
        self.sounds_dir = os.path.join(self.root_dir, "sounds")

        # Set window icon if available
        ico_candidates = [
            os.path.join(self.root_dir, "assets", "mikuboard.ico"),
            os.path.join(getattr(sys, "_MEIPASS", self.root_dir), "assets", "mikuboard.ico"),
        ]
        for ico_path in ico_candidates:
            if os.path.isfile(ico_path):
                try:
                    self.iconbitmap(ico_path)
                    break
                except Exception:
                    pass

        # Core managers
        self.config_mgr = ConfigManager()
        self.config_data = self.config_mgr.load()

        self.engine = SoundboardEngine()
        self.sound_mgr = SoundManager(target_samplerate=self.engine.samplerate)
        self.hotkey_mgr = HotkeyManager()

        # Voice changer configuration and client (OFF by default on startup)
        vc_defaults = {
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
            "quality_prebuffer_ms": 600.0,
        }
        vc_cfg = self.config_data.setdefault("voice_changer", {})
        for k, v in vc_defaults.items():
            vc_cfg.setdefault(k, v)
        vc_cfg["enabled"] = False
        self.vc_config = vc_cfg

        self.voice_changer = VoiceChangerClient() if _HAS_VOICE_CHANGER else None
        if self.voice_changer is not None:
            self.voice_changer.is_enabled = False
            self.voice_changer.set_chunk_size(int(self.vc_config.get("chunk_size", 4096)))
            self.voice_changer.set_context_sec(float(self.vc_config.get("context_sec", 0.25)))
            self.voice_changer.set_crossfade_ms(float(self.vc_config.get("crossfade_ms", 30.0)))
            self.voice_changer.set_pitch(int(self.vc_config.get("pitch_semitones", 12)))
            self.voice_changer.set_index_rate(float(self.vc_config.get("index_rate", 0.0)))
            self.voice_changer.set_low_latency(bool(self.vc_config.get("low_latency", False)))
            self.voice_changer.set_f0_method(str(self.vc_config.get("f0_method", "pm")))
            self.voice_changer.set_gate_threshold(float(self.vc_config.get("gate_threshold_db", -45.0)))
            self.voice_changer.set_noise_suppression(bool(self.vc_config.get("noise_suppression", True)))
            self.voice_changer.set_prebuffer_ms(float(self.vc_config.get("quality_prebuffer_ms", 600.0)))
            self.voice_changer.set_quality_mode(str(self.vc_config.get("quality_mode", "Fast")).lower() == "quality")
        self.engine.voice_changer = self.voice_changer
        self.engine.vc_fallback = str(self.vc_config.get("fallback", "dry"))
        # [VC-SIDETONE] propagate persisted setting into engine on startup
        self.engine.monitor_converted_only = bool(self.vc_config.get("monitor_converted_only", True))

        self._vc_desired_enabled = False
        self._vc_req_id = 0
        self._vc_busy_status: Optional[str] = None
        self._vc_last_sent_pitch = int(self.vc_config.get("pitch_semitones", 12))
        self._vc_pitch_save_job: Optional[str] = None
        self._vc_last_sent_index = round(float(self.vc_config.get("index_rate", 0.0)), 1)
        self._vc_index_save_job: Optional[str] = None
        self._vc_gate_save_job: Optional[str] = None
        self._vc_at_window_start: float = 0.0
        self._vc_at_prev_losses: int = 0
        self._vc_at_prev_conv: int = 0
        self._vc_at_bad_streak: int = 0
        self._vc_at_cooldown_until: float = 0.0
        self._vc_at_notice_text: Optional[str] = None
        self._vc_at_notice_until: float = 0.0

        # Class / Character Tabs & Folder / Section Boundaries configuration:
        # Structure: Dict[str, Dict[str, List[str]]] -> {tab: {folder: [section, ...]}}
        raw_tabs = self.config_data.get("tabs", {
            "General": {"Miku Song": ["Main"], "Miku Sound": ["Main"]},
            "Donald Trump": {"Greetings": ["Main"], "Speech": ["Main"], "Curses": ["Main"]},
            "Hatsune Miku": {"Greetings": ["Main"], "Singing": ["Main"], "Phrases": ["Main"]},
            "Female": {"Greetings": ["Main"], "Reactions": ["Main"]},
            "Male": {"Greetings": ["Main"], "Reactions": ["Main"]}
        })
        self.tabs_config: Dict[str, Dict[str, List[str]]] = {}
        for tab_name, val in raw_tabs.items():
            self.tabs_config[tab_name] = {}
            if isinstance(val, dict):
                for f_name, s_list in val.items():
                    if isinstance(s_list, list) and s_list:
                        self.tabs_config[tab_name][str(f_name)] = [str(s) for s in s_list]
                    else:
                        self.tabs_config[tab_name][str(f_name)] = ["Main"]
            elif isinstance(val, list):
                for f_name in val:
                    self.tabs_config[tab_name][str(f_name)] = ["Main"]
            else:
                self.tabs_config[tab_name]["Main"] = ["Main"]

        if not self.tabs_config:
            self.tabs_config = {"General": {"Main": ["Main"]}}

        self.current_tab: str = next(iter(self.tabs_config.keys())) if self.tabs_config else "General"
        self.collapsed_folders: set = set()
        self.collapsed_sections: set = set()
        self.simplicity_mode: bool = bool(self.config_data.get("toggles", {}).get("simplicity_mode", False))

        self.cards: Dict[str, SoundCard] = {}
        self.device_inputs: List[Dict] = []
        self.device_outputs: List[Dict] = []
        self.category_filter = "All"

        # Build UI layout (Header + Slim Mixer + Separate Soundboard / Voice Changer tabs)
        self._build_header()
        self._build_master_controls()
        self._build_tabview()

        # Load user sounds and configure devices
        self._init_sounds_and_devices()

        # Start background listeners
        self.hotkey_mgr.start()
        self._rebind_all_hotkeys()

        # UI update timer for VU meters & active sound status
        self._start_update_loop()

        # Handle close event cleanly
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Restore saved window geometry (size + position)
        saved_geom = self.config_data.get("window_geometry", "1080x780")
        try:
            self.geometry(saved_geom)
        except Exception:
            self.geometry("1080x780")

        # Always-on-top (persisted toggle, default ON)
        self.always_on_top: bool = bool(
            self.config_data.get("toggles", {}).get("always_on_top", True)
        )
        self.wm_attributes("-topmost", self.always_on_top)
        if self.always_on_top:
            self._enforce_always_on_top()

    def _build_header(self):
        header_wrap = ctk.CTkFrame(self, fg_color="#141724", corner_radius=0)
        header_wrap.pack(fill="x")

        header = ctk.CTkFrame(header_wrap, fg_color="transparent", height=58)
        header.pack(fill="x", padx=16, pady=(8, 6))

        title_box = ctk.CTkFrame(header, fg_color="transparent")
        title_box.pack(side="left")

        title_lbl = ctk.CTkLabel(
            title_box,
            text="🎵 MikuBoard",
            font=ctk.CTkFont(size=21, weight="bold"),
            text_color="#39C5BB"
        )
        title_lbl.pack(anchor="w")

        sub_lbl = ctk.CTkLabel(
            title_box,
            text="Voice Changer & Soundboard Studio",
            font=ctk.CTkFont(size=11),
            text_color="#94A3B8"
        )
        sub_lbl.pack(anchor="w")

        # Right Action Buttons
        btn_box = ctk.CTkFrame(header, fg_color="transparent")
        btn_box.pack(side="right")

        # Engine Status Pill
        self.status_pill = ctk.CTkLabel(
            btn_box,
            text="● ENGINE STOPPED",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#F38BA8",
            fg_color="#1E2235",
            corner_radius=12,
            padx=10,
            pady=4
        )
        self.status_pill.pack(side="left", padx=(0, 8))

        # Quick VC Toggle Pill (synced with Voice Changer tab)
        self.header_vc_btn = ctk.CTkButton(
            btn_box,
            text="🎭 VC: OFF",
            width=88,
            height=30,
            fg_color="#252A40",
            hover_color="#313754",
            text_color="#A6ADC8",
            font=ctk.CTkFont(size=11, weight="bold"),
            corner_radius=8,
            command=self._toggle_voice_changer
        )
        self.header_vc_btn.pack(side="left", padx=(0, 6))

        # Mic Mute Toggle
        self.mic_mute_btn = ctk.CTkButton(
            btn_box,
            text="🎤 MIC ON",
            width=84,
            height=30,
            fg_color="#252A40",
            hover_color="#313754",
            text_color="#A6E3A1",
            font=ctk.CTkFont(size=11, weight="bold"),
            corner_radius=8,
            command=self._toggle_mic_mute
        )
        self.mic_mute_btn.pack(side="left", padx=(0, 6))

        # Soundboard Mute Toggle
        self.sb_mute_btn = ctk.CTkButton(
            btn_box,
            text="🔊 SB ON",
            width=78,
            height=30,
            fg_color="#252A40",
            hover_color="#313754",
            text_color="#A6E3A1",
            font=ctk.CTkFont(size=11, weight="bold"),
            corner_radius=8,
            command=self._toggle_sb_mute
        )
        self.sb_mute_btn.pack(side="left", padx=(0, 6))

        # Hear My Own Voice (Sidetone) Toggle
        is_st = self.config_data.get("toggles", {}).get("sidetone_enabled", False)
        self.engine.sidetone_enabled = is_st
        st_text = "🎧 HEAR SELF: ON" if is_st else "🎧 HEAR SELF: OFF"
        st_fg = "#39C5BB" if is_st else "#252A40"
        st_tc = "#0F111A" if is_st else "#A6ADC8"
        self.sidetone_btn = ctk.CTkButton(
            btn_box,
            text=st_text,
            width=126,
            height=30,
            fg_color=st_fg,
            hover_color="#313754",
            text_color=st_tc,
            font=ctk.CTkFont(size=11, weight="bold"),
            corner_radius=8,
            command=self._toggle_sidetone
        )
        self.sidetone_btn.pack(side="left", padx=(0, 6))

        # Always-On-Top Toggle
        aot_on = self.config_data.get("toggles", {}).get("always_on_top", True)
        aot_text = "📌 ON TOP: ON" if aot_on else "📌 ON TOP: OFF"
        aot_fg = "#CBA6F7" if aot_on else "#252A40"
        aot_tc = "#0F111A" if aot_on else "#A6ADC8"
        self.aot_btn = ctk.CTkButton(
            btn_box,
            text=aot_text,
            width=106,
            height=30,
            fg_color=aot_fg,
            hover_color="#313754",
            text_color=aot_tc,
            font=ctk.CTkFont(size=11, weight="bold"),
            corner_radius=8,
            command=self._toggle_always_on_top
        )
        self.aot_btn.pack(side="left", padx=(0, 6))

        # Stop All Sounds (Emergency stop)
        stop_hk = self.config_data.get("stop_all_hotkey", "F12")
        self.stop_all_btn = ctk.CTkButton(
            btn_box,
            text=f"⏹ STOP ({stop_hk})",
            width=102,
            height=30,
            fg_color="#F38BA8",
            hover_color="#EB6F92",
            text_color="#0F111A",
            font=ctk.CTkFont(size=11, weight="bold"),
            corner_radius=8,
            command=self._stop_all_sounds
        )
        self.stop_all_btn.pack(side="left")

        # Subtle Miku-teal accent rule
        ctk.CTkFrame(header_wrap, fg_color="#39C5BB", height=2, corner_radius=0).pack(fill="x")

    def _build_master_controls(self):
        ctrl_frame = ctk.CTkFrame(
            self, fg_color="#161926", corner_radius=10, border_width=1, border_color="#252A40"
        )
        ctrl_frame.pack(fill="x", padx=16, pady=(8, 4))
        ctrl_frame.grid_columnconfigure((0, 1, 2), weight=1, uniform="mix_col")

        # Column 1: Physical Mic
        c1 = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        c1.grid(row=0, column=0, sticky="ew", padx=(12, 8), pady=6)
        self.meter_mic = VUMeter(c1, label="Mic In", width=155, height=13, fg_color="transparent")
        self.meter_mic.pack(anchor="w")
        r1 = ctk.CTkFrame(c1, fg_color="transparent")
        r1.pack(fill="x", pady=(2, 0))
        ctk.CTkLabel(r1, text="Mic Gain", font=ctk.CTkFont(size=11), text_color="#94A3B8").pack(side="left", padx=(4, 6))
        self.slider_mic = ctk.CTkSlider(
            r1, from_=0.0, to=2.0, number_of_steps=40, height=13,
            progress_color="#39C5BB", button_color="#39C5BB", button_hover_color="#74C7EC",
            command=self._on_mic_gain_change
        )
        self.slider_mic.set(self.config_data.get("volumes", {}).get("mic_volume", 1.0))
        self.slider_mic.pack(side="left", fill="x", expand=True)
        self.lbl_mic_val = ctk.CTkLabel(r1, text=f"{int(self.slider_mic.get()*100)}%", font=ctk.CTkFont(size=11, weight="bold"), text_color="#CDD6F4", width=38)
        self.lbl_mic_val.pack(side="left", padx=(4, 0))

        # Column 2: Soundboard -> Voice Chat
        c2 = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        c2.grid(row=0, column=1, sticky="ew", padx=8, pady=6)
        self.meter_vm = VUMeter(c2, label="To Chat", width=155, height=13, fg_color="transparent")
        self.meter_vm.pack(anchor="w")
        r2 = ctk.CTkFrame(c2, fg_color="transparent")
        r2.pack(fill="x", pady=(2, 0))
        ctk.CTkLabel(r2, text="SB → Mic", font=ctk.CTkFont(size=11), text_color="#94A3B8").pack(side="left", padx=(4, 6))
        self.slider_sb_mic = ctk.CTkSlider(
            r2, from_=0.0, to=2.0, number_of_steps=40, height=13,
            progress_color="#89B4FA", button_color="#89B4FA", button_hover_color="#74C7EC",
            command=self._on_sb_mic_vol_change
        )
        self.slider_sb_mic.set(self.config_data.get("volumes", {}).get("sb_mic_volume", 1.0))
        self.slider_sb_mic.pack(side="left", fill="x", expand=True)
        self.lbl_sb_mic_val = ctk.CTkLabel(r2, text=f"{int(self.slider_sb_mic.get()*100)}%", font=ctk.CTkFont(size=11, weight="bold"), text_color="#CDD6F4", width=38)
        self.lbl_sb_mic_val.pack(side="left", padx=(4, 0))

        # Column 3: Soundboard -> Headphones
        c3 = ctk.CTkFrame(ctrl_frame, fg_color="transparent")
        c3.grid(row=0, column=2, sticky="ew", padx=(8, 12), pady=6)
        self.meter_hp = VUMeter(c3, label="In Ears", width=155, height=13, fg_color="transparent")
        self.meter_hp.pack(anchor="w")
        r3 = ctk.CTkFrame(c3, fg_color="transparent")
        r3.pack(fill="x", pady=(2, 0))
        ctk.CTkLabel(r3, text="SB → Ears", font=ctk.CTkFont(size=11), text_color="#94A3B8").pack(side="left", padx=(4, 6))
        self.slider_sb_hp = ctk.CTkSlider(
            r3, from_=0.0, to=2.0, number_of_steps=40, height=13,
            progress_color="#CBA6F7", button_color="#CBA6F7", button_hover_color="#B4BEFE",
            command=self._on_sb_hp_vol_change
        )
        self.slider_sb_hp.set(self.config_data.get("volumes", {}).get("sb_hp_volume", 0.8))
        self.slider_sb_hp.pack(side="left", fill="x", expand=True)
        self.lbl_sb_hp_val = ctk.CTkLabel(r3, text=f"{int(self.slider_sb_hp.get()*100)}%", font=ctk.CTkFont(size=11, weight="bold"), text_color="#CDD6F4", width=38)
        self.lbl_sb_hp_val.pack(side="left", padx=(4, 0))

    def _scan_vc_voices(self) -> List[str]:
        voices_dir = str(self.vc_config.get("voices_dir", "D:\\voices"))
        if os.path.isdir(voices_dir):
            try:
                folders = sorted(
                    entry.name for entry in os.scandir(voices_dir)
                    if entry.is_dir()
                )
                if folders:
                    return folders
            except Exception:
                pass
        return ["(No voices)"]

    @staticmethod
    def _format_vc_pitch(semitones: int) -> str:
        return f"{semitones:+d} st" if semitones != 0 else "0 st"

    def _build_voice_changer_controls(self, parent=None):
        host = parent if parent is not None else self
        scroll = ctk.CTkScrollableFrame(host, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=10, pady=8)

        # --- Hero Card: Power, Voice, Mode Preset & Status ---
        hero = ctk.CTkFrame(
            scroll, fg_color="#1A1E2E", corner_radius=12, border_width=1, border_color="#2A324B"
        )
        hero.pack(fill="x", padx=4, pady=(0, 12))

        hero_inner = ctk.CTkFrame(hero, fg_color="transparent")
        hero_inner.pack(fill="x", padx=16, pady=12)

        self.vc_toggle_btn = ctk.CTkButton(
            hero_inner,
            text="🎭 VC: OFF",
            width=128,
            height=38,
            fg_color="#252A40",
            hover_color="#313754",
            text_color="#A6ADC8",
            font=ctk.CTkFont(size=13, weight="bold"),
            corner_radius=10,
            command=self._toggle_voice_changer
        )
        self.vc_toggle_btn.pack(side="left", padx=(0, 14))

        # Voice Model selector
        v_box = ctk.CTkFrame(hero_inner, fg_color="transparent")
        v_box.pack(side="left", padx=(0, 14))
        ctk.CTkLabel(v_box, text="Voice Model", font=ctk.CTkFont(size=10, weight="bold"), text_color="#94A3B8").pack(anchor="w")
        voices = self._scan_vc_voices()
        saved_voice = str(self.vc_config.get("current_voice", "miku_default"))
        if saved_voice not in voices:
            saved_voice = voices[0]
            if saved_voice != "(No voices)":
                self.vc_config["current_voice"] = saved_voice
        self.vc_voice_combo = ctk.CTkComboBox(
            v_box,
            values=voices,
            width=160,
            height=30,
            state="readonly",
            fg_color="#141724",
            border_color="#2E3650",
            button_color="#39C5BB",
            button_hover_color="#74C7EC",
            command=self._on_vc_voice_changed
        )
        self.vc_voice_combo.set(saved_voice)
        self.vc_voice_combo.pack(pady=(2, 0))

        # Preset Mode selector (Fast vs Quality)
        m_box = ctk.CTkFrame(hero_inner, fg_color="transparent")
        m_box.pack(side="left", padx=(0, 14))
        ctk.CTkLabel(m_box, text="Mode Preset", font=ctk.CTkFont(size=10, weight="bold"), text_color="#94A3B8").pack(anchor="w")
        saved_mode = str(self.vc_config.get("quality_mode", "Fast"))
        if saved_mode not in ("Fast", "Quality"):
            saved_mode = "Fast"
        self.vc_mode_combo = ctk.CTkComboBox(
            m_box,
            values=["Fast", "Quality"],
            width=110,
            height=30,
            state="readonly",
            fg_color="#141724",
            border_color="#2E3650",
            button_color="#39C5BB",
            button_hover_color="#74C7EC",
            command=self._on_vc_mode_changed
        )
        self.vc_mode_combo.set(saved_mode)
        self.vc_mode_combo.pack(pady=(2, 0))

        # Status badge
        status_wrap = ctk.CTkFrame(hero_inner, fg_color="#141724", corner_radius=10, border_width=1, border_color="#252A40")
        status_wrap.pack(side="right", padx=(8, 0), pady=2)
        self.vc_status_lbl = ctk.CTkLabel(
            status_wrap,
            text="VC Off",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#A6ADC8",
            padx=14,
            pady=8
        )
        self.vc_status_lbl.pack()

        # --- Two-Column Studio Grid ---
        cols = ctk.CTkFrame(scroll, fg_color="transparent")
        cols.pack(fill="both", expand=True, padx=4)
        cols.grid_columnconfigure((0, 1), weight=1, uniform="vc_studio_col")

        # LEFT CARD: Voice & Model Tuning
        left_card = ctk.CTkFrame(
            cols, fg_color="#1A1E2E", corner_radius=12, border_width=1, border_color="#252A40"
        )
        left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8), pady=(0, 8))

        ctk.CTkLabel(
            left_card,
            text="Voice & Model Tuning",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color="#39C5BB"
        ).pack(anchor="w", padx=18, pady=(14, 10))

        # Pitch Shift Row
        p_hdr = ctk.CTkFrame(left_card, fg_color="transparent")
        p_hdr.pack(fill="x", padx=18, pady=(4, 2))
        ctk.CTkLabel(p_hdr, text="Pitch Shift", font=ctk.CTkFont(size=12, weight="bold"), text_color="#CDD6F4").pack(side="left")
        init_pitch = max(-24, min(24, int(self.vc_config.get("pitch_semitones", 12))))
        self.vc_pitch_val_lbl = ctk.CTkLabel(
            p_hdr,
            text=self._format_vc_pitch(init_pitch),
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#39C5BB"
        )
        self.vc_pitch_val_lbl.pack(side="right")

        p_ctrl = ctk.CTkFrame(left_card, fg_color="transparent")
        p_ctrl.pack(fill="x", padx=18, pady=(2, 12))
        self.vc_pitch_slider = ctk.CTkSlider(
            p_ctrl,
            from_=-24,
            to=24,
            number_of_steps=48,
            height=16,
            progress_color="#39C5BB",
            button_color="#39C5BB",
            button_hover_color="#74C7EC",
            command=self._on_vc_pitch_changed
        )
        self.vc_pitch_slider.set(init_pitch)
        self.vc_pitch_slider.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkButton(
            p_ctrl, text="0 st", width=44, height=24, fg_color="#252A40", hover_color="#313754",
            font=ctk.CTkFont(size=10, weight="bold"), command=lambda: self._set_vc_pitch_preset(0)
        ).pack(side="left", padx=(0, 4))
        ctk.CTkButton(
            p_ctrl, text="+12 st", width=50, height=24, fg_color="#252A40", hover_color="#313754",
            font=ctk.CTkFont(size=10, weight="bold"), command=lambda: self._set_vc_pitch_preset(12)
        ).pack(side="left")

        # Index Rate Row
        i_hdr = ctk.CTkFrame(left_card, fg_color="transparent")
        i_hdr.pack(fill="x", padx=18, pady=(4, 2))
        ctk.CTkLabel(i_hdr, text="Voice Accent / Index Rate", font=ctk.CTkFont(size=12, weight="bold"), text_color="#CDD6F4").pack(side="left")
        init_index = max(0.0, min(1.0, round(float(self.vc_config.get("index_rate", 0.0)), 1)))
        self.vc_index_val_lbl = ctk.CTkLabel(
            i_hdr,
            text=f"{init_index:.1f}",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#89B4FA"
        )
        self.vc_index_val_lbl.pack(side="right")

        self.vc_index_slider = ctk.CTkSlider(
            left_card,
            from_=0.0,
            to=1.0,
            number_of_steps=10,
            height=16,
            progress_color="#89B4FA",
            button_color="#89B4FA",
            button_hover_color="#74C7EC",
            command=self._on_vc_index_changed
        )
        self.vc_index_slider.set(init_index)
        self.vc_index_slider.pack(fill="x", padx=18, pady=(2, 14))

        # F0 & Chunk Grid
        fc_row = ctk.CTkFrame(left_card, fg_color="transparent")
        fc_row.pack(fill="x", padx=18, pady=(4, 16))
        fc_row.grid_columnconfigure((0, 1), weight=1)

        f0_box = ctk.CTkFrame(fc_row, fg_color="transparent")
        f0_box.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkLabel(f0_box, text="Pitch Extractor (F0)", font=ctk.CTkFont(size=11, weight="bold"), text_color="#94A3B8").pack(anchor="w")
        saved_f0 = str(self.vc_config.get("f0_method", "pm")).lower()
        if saved_f0 not in ("rmvpe", "pm"):
            saved_f0 = "pm"
        self.vc_f0_combo = ctk.CTkComboBox(
            f0_box,
            values=["rmvpe", "pm"],
            height=30,
            state="readonly",
            fg_color="#141724",
            border_color="#2E3650",
            command=self._on_vc_f0_changed
        )
        self.vc_f0_combo.set(saved_f0)
        self.vc_f0_combo.pack(fill="x", pady=(4, 0))

        ch_box = ctk.CTkFrame(fc_row, fg_color="transparent")
        ch_box.grid(row=0, column=1, sticky="ew", padx=(8, 0))
        ctk.CTkLabel(ch_box, text="Chunk Size (samples)", font=ctk.CTkFont(size=11, weight="bold"), text_color="#94A3B8").pack(anchor="w")
        chunk_choices = ["4096", "8192", "12288", "16384"]
        saved_chunk = str(int(self.vc_config.get("chunk_size", 4096)))
        if saved_chunk not in chunk_choices:
            chunk_choices.append(saved_chunk)
        self.vc_chunk_combo = ctk.CTkComboBox(
            ch_box,
            values=chunk_choices,
            height=30,
            state="readonly",
            fg_color="#141724",
            border_color="#2E3650",
            command=self._on_vc_chunk_changed
        )
        self.vc_chunk_combo.set(saved_chunk)
        self.vc_chunk_combo.pack(fill="x", pady=(4, 0))

        # RIGHT CARD: Noise Gate, Denoise & Monitoring
        right_card = ctk.CTkFrame(
            cols, fg_color="#1A1E2E", corner_radius=12, border_width=1, border_color="#252A40"
        )
        right_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0), pady=(0, 8))

        ctk.CTkLabel(
            right_card,
            text="Noise Gate, Cleanup & Monitoring",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color="#CBA6F7"
        ).pack(anchor="w", padx=18, pady=(14, 10))

        # Noise Gate Header + Value
        g_hdr = ctk.CTkFrame(right_card, fg_color="transparent")
        g_hdr.pack(fill="x", padx=18, pady=(4, 2))
        ctk.CTkLabel(g_hdr, text="Noise Gate Threshold", font=ctk.CTkFont(size=12, weight="bold"), text_color="#CDD6F4").pack(side="left")
        init_gate = float(self.vc_config.get("gate_threshold_db", -45.0))
        init_gate = max(-70.0, min(-15.0, init_gate))
        self.vc_gate_val_lbl = ctk.CTkLabel(
            g_hdr,
            text=f"{int(round(init_gate))} dB",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#A6E3A1"
        )
        self.vc_gate_val_lbl.pack(side="right")

        self.vc_gate_slider = ctk.CTkSlider(
            right_card,
            from_=-70,
            to=-15,
            number_of_steps=55,
            height=16,
            progress_color="#A6E3A1",
            button_color="#A6E3A1",
            button_hover_color="#94E2D5",
            command=self._on_vc_gate_changed
        )
        self.vc_gate_slider.set(init_gate)
        self.vc_gate_slider.pack(fill="x", padx=18, pady=(2, 6))

        # Live Input Level Indicator
        gm_row = ctk.CTkFrame(right_card, fg_color="transparent")
        gm_row.pack(fill="x", padx=18, pady=(0, 12))
        ctk.CTkLabel(gm_row, text="Live Mic Level", font=ctk.CTkFont(size=10), text_color="#94A3B8").pack(side="left", padx=(0, 8))
        self.vc_gate_meter = ctk.CTkProgressBar(
            gm_row,
            height=9,
            progress_color="#585B70",
            fg_color="#141724"
        )
        self.vc_gate_meter.set(0.0)
        self.vc_gate_meter.pack(side="left", fill="x", expand=True)

        # Clean Spaced Toggles
        toggles_wrap = ctk.CTkFrame(right_card, fg_color="#141724", corner_radius=10)
        toggles_wrap.pack(fill="x", padx=18, pady=(2, 16))

        self.vc_monitor_conv_var = ctk.BooleanVar(value=bool(self.vc_config.get("monitor_converted_only", True)))
        self.vc_monitor_conv_chk = ctk.CTkCheckBox(
            toggles_wrap,
            text="Monitor converted voice only (no dry mic echo)",
            variable=self.vc_monitor_conv_var,
            font=ctk.CTkFont(size=12),
            text_color="#CDD6F4",
            fg_color="#39C5BB",
            hover_color="#74C7EC",
            checkmark_color="#0F111A",
            checkbox_width=18,
            checkbox_height=18,
            border_width=2,
            command=self._on_vc_monitor_conv_toggled
        )
        self.vc_monitor_conv_chk.pack(anchor="w", padx=14, pady=(10, 6))

        self.vc_ns_var = ctk.BooleanVar(value=bool(self.vc_config.get("noise_suppression", True)))
        self.vc_ns_chk = ctk.CTkCheckBox(
            toggles_wrap,
            text="Noise Suppression (RNNoise pre-gate cleanup)",
            variable=self.vc_ns_var,
            font=ctk.CTkFont(size=12),
            text_color="#CDD6F4",
            fg_color="#39C5BB",
            hover_color="#74C7EC",
            checkmark_color="#0F111A",
            checkbox_width=18,
            checkbox_height=18,
            border_width=2,
            command=self._on_vc_noise_suppress_toggled
        )
        self.vc_ns_chk.pack(anchor="w", padx=14, pady=6)

        self.vc_low_latency_var = ctk.BooleanVar(value=bool(self.vc_config.get("low_latency", False)))
        self.vc_low_latency_chk = ctk.CTkCheckBox(
            toggles_wrap,
            text="Low Latency Mode (2048 chunk, pm, skip index)",
            variable=self.vc_low_latency_var,
            font=ctk.CTkFont(size=12),
            text_color="#CDD6F4",
            fg_color="#89B4FA",
            hover_color="#74C7EC",
            checkmark_color="#0F111A",
            checkbox_width=18,
            checkbox_height=18,
            border_width=2,
            command=self._on_vc_low_latency_toggled
        )
        self.vc_low_latency_chk.pack(anchor="w", padx=14, pady=6)

        self.vc_auto_tune_var = ctk.BooleanVar(value=bool(self.vc_config.get("auto_tune", True)))
        self.vc_auto_tune_chk = ctk.CTkCheckBox(
            toggles_wrap,
            text="Auto-tune performance on underruns",
            variable=self.vc_auto_tune_var,
            font=ctk.CTkFont(size=12),
            text_color="#CDD6F4",
            fg_color="#A6E3A1",
            hover_color="#94E2D5",
            checkmark_color="#0F111A",
            checkbox_width=18,
            checkbox_height=18,
            border_width=2,
            command=self._on_vc_auto_tune_toggled
        )
        self.vc_auto_tune_chk.pack(anchor="w", padx=14, pady=(6, 12))

    def _build_tabview(self):
        self.tabs = ctk.CTkTabview(
            self,
            fg_color="#141724",
            segmented_button_fg_color="#1A1E2E",
            segmented_button_selected_color="#39C5BB",
            segmented_button_selected_hover_color="#2FB0A7",
            segmented_button_unselected_color="#1A1E2E",
            segmented_button_unselected_hover_color="#252A40",
            text_color="#0F111A",
            text_color_disabled="#94A3B8",
            border_width=1,
            border_color="#252A40",
            corner_radius=12
        )
        self.tabs.pack(fill="both", expand=True, padx=16, pady=(6, 14))

        self.tab_soundboard = self.tabs.add("🎮 Soundboard")
        self.tab_vc = self.tabs.add("🎭 Voice Changer")
        self.tab_routing = self.tabs.add("🎧 Audio Routing")
        self.tab_settings = self.tabs.add("⚙ Settings & Guide")

        self._build_soundboard_tab()
        self._build_voice_changer_controls(parent=self.tab_vc)
        self._build_routing_tab()
        self._build_settings_tab()

    def _build_soundboard_tab(self):
        # 1. Top Bar: Profiles / Classes Tabs Bar (e.g. Donald Trump, Hatsune Miku, Female, Male)
        tabs_header_frame = ctk.CTkFrame(self.tab_soundboard, fg_color="#1E1E2E", corner_radius=8)
        tabs_header_frame.pack(fill="x", padx=10, pady=(6, 4))

        th_lbl = ctk.CTkLabel(
            tabs_header_frame,
            text="PROFILES / CLASSES:",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color="#89B4FA"
        )
        th_lbl.pack(side="left", padx=(12, 8), pady=6)

        # Horizontal scrollable frame for profile tabs
        self.tabs_scroll = ctk.CTkScrollableFrame(tabs_header_frame, orientation="horizontal", height=38, fg_color="transparent")
        self.tabs_scroll.pack(side="left", fill="x", expand=True, padx=4, pady=2)

        # 2. Sub Action Bar: Current Profile Info, Rename, Delete, Search, Add Section, Add Sound
        action_bar = ctk.CTkFrame(self.tab_soundboard, fg_color="transparent")
        action_bar.pack(fill="x", padx=10, pady=(2, 6))

        # Current profile indicator & management
        self.tab_info_lbl = ctk.CTkLabel(
            action_bar,
            text=f"📂 {self.current_tab}",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#CDD6F4"
        )
        self.tab_info_lbl.pack(side="left", padx=(4, 6))

        self.rename_tab_btn = ctk.CTkButton(
            action_bar,
            text="✏ Rename Tab",
            width=84,
            height=28,
            fg_color="#313244",
            hover_color="#45475A",
            text_color="#CDD6F4",
            font=ctk.CTkFont(size=11),
            corner_radius=6,
            command=self._prompt_rename_tab
        )
        self.rename_tab_btn.pack(side="left", padx=(0, 6))

        self.del_tab_btn = ctk.CTkButton(
            action_bar,
            text="🗑 Delete Tab",
            width=80,
            height=28,
            fg_color="#313244",
            hover_color="#ED8796",
            text_color="#CDD6F4",
            font=ctk.CTkFont(size=11),
            corner_radius=6,
            command=self._prompt_delete_tab
        )
        self.del_tab_btn.pack(side="left", padx=(0, 10))

        # Search box
        self.search_var = ctk.StringVar()
        self.search_var.trace_add("write", lambda *args: self._filter_sounds())
        search_entry = ctk.CTkEntry(
            action_bar,
            placeholder_text="🔍 Filter sounds...",
            textvariable=self.search_var,
            width=160,
            height=28,
            corner_radius=6
        )
        search_entry.pack(side="left", padx=(0, 8))

        # Category Filter Segmented Button (Quick vs Long separation)
        self.cat_filter_btn = ctk.CTkSegmentedButton(
            action_bar,
            values=["All Sounds", "⚡ Quick (<20s)", "🎵 Long (≥20s)"],
            command=self._on_category_filter_changed,
            selected_color="#89B4FA",
            selected_hover_color="#74C7EC",
            unselected_color="#313244",
            unselected_hover_color="#45475A",
            text_color="#11111B",
            height=28
        )
        self.cat_filter_btn.set("All Sounds")
        self.cat_filter_btn.pack(side="left", padx=(0, 8))

        # Simplicity Filter / Compact View Checkbox
        self.simplicity_var = ctk.BooleanVar(value=self.simplicity_mode)
        self.simplicity_check = ctk.CTkCheckBox(
            action_bar,
            text="⚡ Simplicity",
            variable=self.simplicity_var,
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#A6E3A1",
            fg_color="#A6E3A1",
            hover_color="#94E2D5",
            checkmark_color="#11111B",
            checkbox_width=18,
            checkbox_height=18,
            border_width=2,
            command=self._on_simplicity_toggled
        )
        self.simplicity_check.pack(side="left", padx=(0, 10))

        # + Add Folder Boundary Button (Level 2)
        add_fld_btn = ctk.CTkButton(
            action_bar,
            text="+ Add Folder",
            fg_color="#313244",
            hover_color="#45475A",
            text_color="#89B4FA",
            font=ctk.CTkFont(size=11, weight="bold"),
            height=28,
            corner_radius=6,
            command=self._prompt_add_folder
        )
        add_fld_btn.pack(side="left", padx=(0, 8))

        # + Add Sound Button
        add_btn = ctk.CTkButton(
            action_bar,
            text="+ Add Sound File",
            fg_color="#89B4FA",
            hover_color="#74C7EC",
            text_color="#11111B",
            font=ctk.CTkFont(size=11, weight="bold"),
            height=28,
            corner_radius=6,
            command=self._prompt_add_sound
        )
        add_btn.pack(side="left", padx=(0, 8))

        # Sounds count badge
        self.count_lbl = ctk.CTkLabel(
            action_bar,
            text="0 sounds",
            font=ctk.CTkFont(size=11),
            text_color="#A6ADC8"
        )
        self.count_lbl.pack(side="right", padx=4)

        # Scrollable Sound Cards Container
        self.sound_scroll = ctk.CTkScrollableFrame(self.tab_soundboard, fg_color="transparent")
        self.sound_scroll.pack(fill="both", expand=True, padx=4, pady=(2, 6))

        self.sound_scroll.grid_columnconfigure((0, 1, 2), weight=1, uniform="col")

    def _build_routing_tab(self):
        container = ctk.CTkScrollableFrame(self.tab_routing, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=12, pady=12)

        # Diagram header
        diag_frame = ctk.CTkFrame(container, fg_color="#1E1E2E", corner_radius=10)
        diag_frame.pack(fill="x", pady=(0, 16), padx=6, ipady=10)

        diag_title = ctk.CTkLabel(
            diag_frame,
            text="Audio Path Routing Diagram",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color="#89B4FA"
        )
        diag_title.pack(anchor="w", padx=16, pady=(6, 4))

        diagram_text = (
            "🎤 Physical Mic (Your Voice) ─────┐\n"
            "                                ├──► [MikuBoard Mixer] ──► 🎙️ Virtual Mic Output (Discord / Games)\n"
            "🔊 Soundboard Clips (Effects) ───┤\n"
            "                                └──────────────────────► 🎧 Your Earphones (Monitor cleanly!)"
        )
        diag_code = ctk.CTkLabel(
            diag_frame,
            text=diagram_text,
            font=ctk.CTkFont(family="Consolas", size=12),
            text_color="#A6E3A1",
            justify="left"
        )
        diag_code.pack(anchor="w", padx=16, pady=4)

        # Device Selection Group
        dev_frame = ctk.CTkFrame(container, fg_color="#1E1E2E", corner_radius=10)
        dev_frame.pack(fill="x", pady=(0, 16), padx=6, ipady=12)

        dev_title = ctk.CTkLabel(
            dev_frame,
            text="Device Configuration",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color="#CDD6F4"
        )
        dev_title.pack(anchor="w", padx=16, pady=(6, 12))

        # 1. Microphone Input Dropdown
        m_row = ctk.CTkFrame(dev_frame, fg_color="transparent")
        m_row.pack(fill="x", padx=16, pady=6)
        m_lbl = ctk.CTkLabel(m_row, text="1. Physical Microphone (Input):", font=ctk.CTkFont(size=12, weight="bold"), width=230, anchor="w")
        m_lbl.pack(side="left")
        self.combo_mic = ctk.CTkComboBox(m_row, width=440, command=self._on_device_selection_changed)
        self.combo_mic.pack(side="left", padx=10)

        # 2. Virtual Output Dropdown (to Discord)
        v_row = ctk.CTkFrame(dev_frame, fg_color="transparent")
        v_row.pack(fill="x", padx=16, pady=6)
        v_lbl = ctk.CTkLabel(v_row, text="2. Virtual Output (To Discord):", font=ctk.CTkFont(size=12, weight="bold"), width=230, anchor="w")
        v_lbl.pack(side="left")
        self.combo_vm = ctk.CTkComboBox(v_row, width=440, command=self._on_device_selection_changed)
        self.combo_vm.pack(side="left", padx=10)

        # 3. Headphones Dropdown (Your ears)
        h_row = ctk.CTkFrame(dev_frame, fg_color="transparent")
        h_row.pack(fill="x", padx=16, pady=6)
        h_lbl = ctk.CTkLabel(h_row, text="3. Earphones / Headphones (Monitor):", font=ctk.CTkFont(size=12, weight="bold"), width=230, anchor="w")
        h_lbl.pack(side="left")
        self.combo_hp = ctk.CTkComboBox(h_row, width=440, command=self._on_device_selection_changed)
        self.combo_hp.pack(side="left", padx=10)

        # Action buttons for devices
        dev_act = ctk.CTkFrame(dev_frame, fg_color="transparent")
        dev_act.pack(fill="x", padx=16, pady=(12, 6))

        restart_btn = ctk.CTkButton(
            dev_act,
            text="🔄 Restart Audio Engine",
            fg_color="#89B4FA",
            hover_color="#74C7EC",
            text_color="#11111B",
            font=ctk.CTkFont(weight="bold"),
            command=self._restart_engine
        )
        restart_btn.pack(side="left", padx=(0, 10))

        refresh_btn = ctk.CTkButton(
            dev_act,
            text="🔍 Refresh Audio Devices",
            fg_color="#313244",
            hover_color="#45475A",
            command=self._refresh_device_dropdowns
        )
        refresh_btn.pack(side="left", padx=(0, 10))

        test_hp_btn = ctk.CTkButton(
            dev_act,
            text="🔔 Test Chime in Earphones",
            fg_color="#313244",
            hover_color="#45475A",
            command=lambda: self.engine.play_test_tone("headphones")
        )
        test_hp_btn.pack(side="left", padx=(0, 10))

        # Instructions / Discord Setup Guide
        guide_frame = ctk.CTkFrame(container, fg_color="#1E1E2E", corner_radius=10)
        guide_frame.pack(fill="x", padx=6, ipady=12)

        guide_title = ctk.CTkLabel(
            guide_frame,
            text="Discord & Voice Chat Setup (Fix Choppy / Cut-off Audio)",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color="#FAB387"
        )
        guide_title.pack(anchor="w", padx=16, pady=(6, 8))

        guide_steps = (
            "1. Discord Devices:\n"
            "   • Set INPUT DEVICE to 'Microphone (Voicemod)'\n"
            "   • Set OUTPUT DEVICE to 'Headphones (AB13X USB Audio)'\n\n"
            "2. Stop Discord from chopping up your music & soundboard:\n"
            "   • NOISE SUPPRESSION: Change from 'Krisp' to 'None' or 'Standard'.\n"
            "     (Krisp's AI thinks music/memes are background noise and chops it up!)\n"
            "   • ECHO CANCELLATION: Turn OFF.\n"
            "   • INPUT SENSITIVITY: Turn OFF 'Automatically determine input sensitivity'.\n"
            "     Slide the threshold to the left (-60dB) so Discord doesn't gate the sounds.\n"
            "   • ADVANCED VOICE ACTIVITY: Turn OFF if sounds cut in and out."
        )
        guide_lbl = ctk.CTkLabel(
            guide_frame,
            text=guide_steps,
            font=ctk.CTkFont(size=12),
            text_color="#CDD6F4",
            justify="left"
        )
        guide_lbl.pack(anchor="w", padx=16, pady=4)

    def _build_settings_tab(self):
        container = ctk.CTkScrollableFrame(self.tab_settings, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=12, pady=12)

        # Hotkey Settings
        hk_box = ctk.CTkFrame(container, fg_color="#1E1E2E", corner_radius=10)
        hk_box.pack(fill="x", pady=(0, 16), padx=6, ipady=10)

        hk_title = ctk.CTkLabel(hk_box, text="Emergency Stop Hotkey", font=ctk.CTkFont(size=14, weight="bold"), text_color="#CDD6F4")
        hk_title.pack(anchor="w", padx=16, pady=(6, 4))

        hk_desc = ctk.CTkLabel(
            hk_box,
            text="Pressing this key globally silences all active soundboard sounds immediately.",
            font=ctk.CTkFont(size=11),
            text_color="#A6ADC8"
        )
        hk_desc.pack(anchor="w", padx=16, pady=(0, 8))

        hk_row = ctk.CTkFrame(hk_box, fg_color="transparent")
        hk_row.pack(fill="x", padx=16, pady=4)

        current_stop = self.config_data.get("stop_all_hotkey", "F12")
        self.stop_hk_btn = ctk.CTkButton(
            hk_row,
            text=f"Stop Hotkey: [{current_stop}]",
            fg_color="#313244",
            hover_color="#45475A",
            width=160,
            command=self._record_stop_hotkey
        )
        self.stop_hk_btn.pack(side="left")

        # Sound Categorization Rule Info
        cat_rule_box = ctk.CTkFrame(container, fg_color="#1E1E2E", corner_radius=10)
        cat_rule_box.pack(fill="x", pady=(0, 16), padx=6, ipady=10)

        cat_title = ctk.CTkLabel(cat_rule_box, text="Live Music Tracking & Categorization", font=ctk.CTkFont(size=14, weight="bold"), text_color="#89B4FA")
        cat_title.pack(anchor="w", padx=16, pady=(6, 4))

        cat_desc = (
            "• ⚡ Quick Sounds: Any audio clip with length UNDER 20 seconds (< 20s).\n"
            "• 🎵 Long Soundtracks: Any audio track with length 20 seconds or longer (≥ 20s).\n"
            "• 🎚️ Live Progress & Seekbar: Located directly above the volume slider on each sound card.\n"
            "   Shows live elapsed time, countdown of time remaining, and allows scrubbing live without cutting off!"
        )
        ctk.CTkLabel(cat_rule_box, text=cat_desc, font=ctk.CTkFont(size=12), text_color="#BAC2DE", justify="left").pack(anchor="w", padx=16, pady=4)

        # About box
        about_box = ctk.CTkFrame(container, fg_color="#1E1E2E", corner_radius=10)
        about_box.pack(fill="x", padx=6, ipady=10)

        ab_title = ctk.CTkLabel(about_box, text="About MikuBoard", font=ctk.CTkFont(size=14, weight="bold"), text_color="#39C5BB")
        ab_title.pack(anchor="w", padx=16, pady=(6, 4))

        ab_text = (
            "MikuBoard provides ultra-low latency real-time audio mixing and Hatsune Miku RVC voice conversion:\n"
            "• Dedicated Soundboard and Voice Changer tabs\n"
            "• Direct physical microphone pass-through or live RVC Miku conversion (Fast & Quality modes)\n"
            "• Dual-output routing: sends soundboard + voice to voice chat AND your earphones\n"
            "• Live interactive seeking across long music tracks without stopping playback\n"
            "• Soft-limiting to prevent clipping and audio crackle\n"
            "• Global background hotkeys (works inside full-screen games)"
        )
        ab_lbl = ctk.CTkLabel(about_box, text=ab_text, font=ctk.CTkFont(size=12), text_color="#BAC2DE", justify="left")
        ab_lbl.pack(anchor="w", padx=16, pady=4)

    # --- Initialization & Device Handling ---

    def _init_sounds_and_devices(self):
        devs = self.engine.get_devices()
        self.device_inputs = devs['inputs']
        self.device_outputs = devs['outputs']

        input_names = [f"[{d['index']}] {d['display']}" for d in self.device_inputs]
        output_names = [f"[{d['index']}] {d['display']}" for d in self.device_outputs]

        self.combo_mic.configure(values=input_names)
        self.combo_vm.configure(values=output_names)
        self.combo_hp.configure(values=output_names)

        saved_mic = self.config_data.get("devices", {}).get("mic_index")
        saved_vm = self.config_data.get("devices", {}).get("virtual_out_index")
        saved_hp = self.config_data.get("devices", {}).get("headphone_index")
        saved_mic_name = self.config_data.get("devices", {}).get("mic_name", "AB13X")
        saved_vm_name = self.config_data.get("devices", {}).get("virtual_out_name", "CABLE Input")
        saved_hp_name = self.config_data.get("devices", {}).get("headphone_name", "AB13X")

        # Self-healing resolution: check index validity and match by name
        mic_idx = self.engine.resolve_valid_device(saved_mic, saved_mic_name, is_input=True)
        hp_idx = self.engine.resolve_valid_device(saved_hp, saved_hp_name, is_input=False)
        vm_idx = self.engine.resolve_valid_device(saved_vm, saved_vm_name, is_input=False)

        # Fallback to auto-detection if unresolved
        auto_mic, auto_vm, auto_hp = self.engine.detect_default_devices()
        if mic_idx is None: mic_idx = auto_mic
        if hp_idx is None: hp_idx = auto_hp
        if vm_idx is None: vm_idx = auto_vm

        self._select_combo_by_index(self.combo_mic, self.device_inputs, mic_idx)
        self._select_combo_by_index(self.combo_vm, self.device_outputs, vm_idx)
        self._select_combo_by_index(self.combo_hp, self.device_outputs, hp_idx)

        self.engine.mic_device = mic_idx
        self.engine.virtual_out = vm_idx
        self.engine.headphone_out = hp_idx

        # Persist detected defaults
        self.config_data["devices"]["mic_index"] = mic_idx
        self.config_data["devices"]["virtual_out_index"] = vm_idx
        self.config_data["devices"]["headphone_index"] = hp_idx
        if mic_idx is not None:
            self.config_data["devices"]["mic_name"] = next((d['name'] for d in self.device_inputs if d['index'] == mic_idx), "")
        if vm_idx is not None:
            self.config_data["devices"]["virtual_out_name"] = next((d['name'] for d in self.device_outputs if d['index'] == vm_idx), "")
        if hp_idx is not None:
            self.config_data["devices"]["headphone_name"] = next((d['name'] for d in self.device_outputs if d['index'] == hp_idx), "")
        self.config_mgr.save(self.config_data)

        # Master volume settings
        vols = self.config_data.get("volumes", {})
        self.engine.mic_volume = float(vols.get("mic_volume", 1.0))
        self.engine.sb_mic_volume = float(vols.get("sb_mic_volume", 1.0))
        self.engine.sb_hp_volume = float(vols.get("sb_hp_volume", 0.8))

        # Start audio engine
        success = self.engine.start()
        self._update_engine_status_ui(success)

        # Load User Sounds ONLY
        saved_sounds = self.config_data.get("sounds", [])
        for s_data in saved_sounds:
            item = SoundItem.from_dict(s_data)
            # Ensure tab, folder, and section exist in tabs_config
            if item.tab not in self.tabs_config:
                self.tabs_config[item.tab] = {item.folder: [item.section]}
            elif item.folder not in self.tabs_config[item.tab]:
                self.tabs_config[item.tab][item.folder] = [item.section]
            elif item.section not in self.tabs_config[item.tab][item.folder]:
                self.tabs_config[item.tab][item.folder].append(item.section)

            self.sound_mgr.reload_sound_data(item)
            self.sound_mgr.sounds[item.id] = item
            self._create_sound_card(item)

        self._render_tabs_bar()
        self._update_tab_header_ui()
        self._relayout_cards()
        self._update_count_label()

    def _select_combo_by_index(self, combo: ctk.CTkComboBox, dev_list: List[Dict], target_idx: Optional[int]):
        if target_idx is None:
            combo.set("[Offline] No Device Connected")
            return
        for d in dev_list:
            if d['index'] == target_idx:
                combo.set(f"[{d['index']}] {d['display']}")
                return
        if dev_list:
            combo.set(f"[{dev_list[0]['index']}] {dev_list[0]['display']}")
        else:
            combo.set("[Offline] No Device Connected")

    def _extract_index_from_combo(self, combo_value: str) -> Optional[int]:
        try:
            if combo_value.startswith("[") and "]" in combo_value:
                idx_str = combo_value[1:combo_value.index("]")]
                if idx_str.isdigit():
                    return int(idx_str)
        except Exception:
            pass
        return None

    def _on_device_selection_changed(self, _=None):
        mic_idx = self._extract_index_from_combo(self.combo_mic.get())
        vm_idx = self._extract_index_from_combo(self.combo_vm.get())
        hp_idx = self._extract_index_from_combo(self.combo_hp.get())

        self.engine.mic_device = mic_idx
        self.engine.virtual_out = vm_idx
        self.engine.headphone_out = hp_idx

        self.config_data["devices"]["mic_index"] = mic_idx
        self.config_data["devices"]["virtual_out_index"] = vm_idx
        self.config_data["devices"]["headphone_index"] = hp_idx
        if mic_idx is not None:
            self.config_data["devices"]["mic_name"] = next((d['name'] for d in self.device_inputs if d['index'] == mic_idx), "")
        if vm_idx is not None:
            self.config_data["devices"]["virtual_out_name"] = next((d['name'] for d in self.device_outputs if d['index'] == vm_idx), "")
        if hp_idx is not None:
            self.config_data["devices"]["headphone_name"] = next((d['name'] for d in self.device_outputs if d['index'] == hp_idx), "")
        self.config_mgr.save(self.config_data)

        self._restart_engine()

    def _restart_engine(self):
        self.engine.stop()
        success = self.engine.start()
        self._update_engine_status_ui(success)

    def _refresh_device_dropdowns(self):
        devs = self.engine.get_devices()
        self.device_inputs = devs['inputs']
        self.device_outputs = devs['outputs']

        input_names = [f"[{d['index']}] {d['display']}" for d in self.device_inputs]
        output_names = [f"[{d['index']}] {d['display']}" for d in self.device_outputs]

        self.combo_mic.configure(values=input_names)
        self.combo_vm.configure(values=output_names)
        self.combo_hp.configure(values=output_names)

        # Check if virtual output (Voicemod or VB-Cable) just became available
        auto_mic, auto_vm, auto_hp = self.engine.detect_default_devices()
        if self.engine.virtual_out is None and auto_vm is not None:
            self.engine.virtual_out = auto_vm
            self._select_combo_by_index(self.combo_vm, self.device_outputs, auto_vm)
            self._restart_engine()

    def _update_engine_status_ui(self, running: bool):
        desc = getattr(self.engine, 'status_description', '')
        if "LIVE MIXER" in desc:
            self.status_pill.configure(text=desc, text_color="#A6E3A1", fg_color="#18342B")
        elif "EARPHONES ACTIVE" in desc:
            self.status_pill.configure(text=desc, text_color="#89B4FA", fg_color="#1E293B")
        elif running:
            self.status_pill.configure(text="● RUNNING", text_color="#A6E3A1", fg_color="#18342B")
        else:
            self.status_pill.configure(text="● AUDIO PAUSED / OFFLINE", text_color="#F38BA8", fg_color="#361C24")

    # --- Sound Management & Categorized Grid ---

    def _create_sound_card(self, item: SoundItem):
        card = SoundCard(
            self.sound_scroll,
            sound_item=item,
            on_play=self._toggle_sound_item,
            on_stop=self._stop_sound_item,
            on_seek=self._on_card_seek,
            on_bind_hotkey=self._record_sound_hotkey,
            on_clear_hotkey=self._clear_sound_hotkey,
            on_volume_change=self._change_sound_volume,
            on_delete=self._delete_sound_item,
            on_toggle_loop=self._toggle_sound_loop,
            on_move=self._prompt_move_sound,
            compact=self.simplicity_mode
        )
        self.cards[item.id] = card

    def _render_tabs_bar(self):
        """Renders the top profile / class tabs bar (e.g. General, Donald Trump, Hatsune Miku, Female, Male)."""
        for w in self.tabs_scroll.winfo_children():
            w.destroy()

        for tab_name in self.tabs_config.keys():
            is_active = (tab_name == self.current_tab)
            c_count = len([s for s in self.sound_mgr.get_all_sounds() if s.tab == tab_name])
            prefix = "⭐" if tab_name == "General" else ("👱" if "trump" in tab_name.lower() else ("🎤" if "miku" in tab_name.lower() else ("👩" if "female" in tab_name.lower() else ("👨" if "male" in tab_name.lower() else "📁"))))
            btn_text = f"{prefix} {tab_name} ({c_count})"

            fg = "#89B4FA" if is_active else "#313244"
            tc = "#11111B" if is_active else "#CDD6F4"
            hov = "#74C7EC" if is_active else "#45475A"

            btn = ctk.CTkButton(
                self.tabs_scroll,
                text=btn_text,
                font=ctk.CTkFont(size=11, weight="bold" if is_active else "normal"),
                fg_color=fg,
                hover_color=hov,
                text_color=tc,
                height=30,
                corner_radius=6,
                command=lambda t=tab_name: self._switch_tab(t)
            )
            btn.pack(side="left", padx=(0, 6), pady=2)

        # "+ Add Profile / Class" button at the end
        add_tab_btn = ctk.CTkButton(
            self.tabs_scroll,
            text="+ Add Tab / Profile",
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#A6E3A1",
            hover_color="#94E2D5",
            text_color="#11111B",
            height=30,
            corner_radius=6,
            command=self._prompt_add_tab
        )
        add_tab_btn.pack(side="left", padx=(4, 6), pady=2)

    def _update_tab_header_ui(self):
        self.tab_info_lbl.configure(text=f"📂 {self.current_tab}")

    def _switch_tab(self, tab_name: str):
        if tab_name in self.tabs_config:
            self.current_tab = tab_name
            self._render_tabs_bar()
            self._update_tab_header_ui()
            self._relayout_cards()
            self._update_count_label()

    def _prompt_add_tab(self):
        dialog = ctk.CTkInputDialog(
            text="Enter class or character name\n(e.g. 'Donald Trump', 'Hatsune Miku', 'Female', 'Male', 'Gaming'):",
            title="Add New Tab / Profile"
        )
        name = dialog.get_input()
        if name and name.strip():
            tab_name = name.strip()
            if tab_name not in self.tabs_config:
                self.tabs_config[tab_name] = {"Main": ["Main"]}
            self._switch_tab(tab_name)
            self._save_sounds_config()

    def _prompt_rename_tab(self):
        dialog = ctk.CTkInputDialog(
            text=f"Enter new name for tab '{self.current_tab}':",
            title="Rename Tab"
        )
        name = dialog.get_input()
        if name and name.strip() and name.strip() != self.current_tab:
            new_tab = name.strip()
            old_tab = self.current_tab
            folders = self.tabs_config.pop(old_tab, {"Main": ["Main"]})
            self.tabs_config[new_tab] = folders
            for s in self.sound_mgr.get_all_sounds():
                if s.tab == old_tab:
                    s.tab = new_tab
            self.current_tab = new_tab
            self._render_tabs_bar()
            self._update_tab_header_ui()
            self._relayout_cards()
            self._update_count_label()
            self._save_sounds_config()

    def _prompt_delete_tab(self):
        if len(self.tabs_config) <= 1:
            messagebox.showwarning("Cannot Delete", "You must keep at least one tab.")
            return

        sounds_in_tab = [s for s in self.sound_mgr.get_all_sounds() if s.tab == self.current_tab]
        if messagebox.askyesno("Delete Tab", f"Delete tab '{self.current_tab}' and remove its {len(sounds_in_tab)} sounds?"):
            for s in sounds_in_tab:
                self.engine.stop_sound(s.id)
                if s.id in self.cards:
                    self.cards[s.id].destroy()
                    del self.cards[s.id]
                self.sound_mgr.remove_sound(s.id)

            del self.tabs_config[self.current_tab]
            self.current_tab = next(iter(self.tabs_config.keys()))
            self._render_tabs_bar()
            self._update_tab_header_ui()
            self._relayout_cards()
            self._update_count_label()
            self._rebind_all_hotkeys()
            self._save_sounds_config()

    # --- Folder (Tier 2 Outer Boundary) Handlers ---

    def _prompt_add_folder(self):
        dialog = ctk.CTkInputDialog(
            text=f"Enter folder name for '{self.current_tab}'\n(e.g. 'Greetings', 'Speech', 'Curses', 'Miku Song'):",
            title="Add Folder Boundary"
        )
        name = dialog.get_input()
        if name and name.strip():
            f_name = name.strip()
            if self.current_tab not in self.tabs_config:
                self.tabs_config[self.current_tab] = {}
            if f_name not in self.tabs_config[self.current_tab]:
                self.tabs_config[self.current_tab][f_name] = ["Main"]
            self._relayout_cards()
            self._save_sounds_config()

    def _prompt_rename_folder(self, old_folder: str):
        dialog = ctk.CTkInputDialog(
            text=f"Enter new name for folder '{old_folder}':",
            title="Rename Folder"
        )
        name = dialog.get_input()
        if name and name.strip() and name.strip() != old_folder:
            new_folder = name.strip()
            folders_dict = self.tabs_config.get(self.current_tab, {})
            if old_folder in folders_dict:
                sec_list = folders_dict.pop(old_folder)
                folders_dict[new_folder] = sec_list

            for s in self.sound_mgr.get_all_sounds():
                if s.tab == self.current_tab and s.folder == old_folder:
                    s.folder = new_folder

            self._relayout_cards()
            self._save_sounds_config()

    def _prompt_delete_folder(self, folder: str):
        f_sounds = [s for s in self.sound_mgr.get_all_sounds() if s.tab == self.current_tab and s.folder == folder]
        msg = f"Delete folder '{folder}' and its {len(f_sounds)} sounds?" if f_sounds else f"Delete folder '{folder}'?"
        if messagebox.askyesno("Delete Folder", msg):
            for s in f_sounds:
                self.engine.stop_sound(s.id)
                if s.id in self.cards:
                    self.cards[s.id].destroy()
                    del self.cards[s.id]
                self.sound_mgr.remove_sound(s.id)

            folders_dict = self.tabs_config.get(self.current_tab, {})
            if folder in folders_dict:
                del folders_dict[folder]
            if not folders_dict:
                folders_dict["Main"] = ["Main"]

            self._relayout_cards()
            self._update_count_label()
            self._render_tabs_bar()
            self._rebind_all_hotkeys()
            self._save_sounds_config()

    def _toggle_folder_collapse(self, folder: str):
        key = (self.current_tab, folder)
        if key in self.collapsed_folders:
            self.collapsed_folders.remove(key)
        else:
            self.collapsed_folders.add(key)
        self._relayout_cards()

    # --- Section (Tier 3 Inner Sub-boundary) Handlers ---

    def _prompt_add_section(self, folder: str):
        dialog = ctk.CTkInputDialog(
            text=f"Enter section name inside folder '{folder}'\n(e.g. 'Favorites', 'Lyrics', 'Main', 'Shorts'):",
            title="Add Section"
        )
        name = dialog.get_input()
        if name and name.strip():
            sec_name = name.strip()
            folders_dict = self.tabs_config.setdefault(self.current_tab, {})
            sec_list = folders_dict.setdefault(folder, [])
            if sec_name not in sec_list:
                sec_list.append(sec_name)
            self._relayout_cards()
            self._save_sounds_config()

    def _prompt_rename_section(self, folder: str, old_sec: str):
        dialog = ctk.CTkInputDialog(
            text=f"Enter new name for section '{old_sec}' in folder '{folder}':",
            title="Rename Section"
        )
        name = dialog.get_input()
        if name and name.strip() and name.strip() != old_sec:
            new_sec = name.strip()
            sec_list = self.tabs_config.get(self.current_tab, {}).get(folder, [])
            if old_sec in sec_list:
                idx = sec_list.index(old_sec)
                sec_list[idx] = new_sec
            for s in self.sound_mgr.get_all_sounds():
                if s.tab == self.current_tab and s.folder == folder and s.section == old_sec:
                    s.section = new_sec
            self._relayout_cards()
            self._save_sounds_config()

    def _prompt_delete_section(self, folder: str, sec: str):
        sec_sounds = [
            s for s in self.sound_mgr.get_all_sounds()
            if s.tab == self.current_tab and s.folder == folder and s.section == sec
        ]
        msg = f"Delete section '{sec}' and its {len(sec_sounds)} sounds?" if sec_sounds else f"Delete section '{sec}'?"
        if messagebox.askyesno("Delete Section", msg):
            for s in sec_sounds:
                self.engine.stop_sound(s.id)
                if s.id in self.cards:
                    self.cards[s.id].destroy()
                    del self.cards[s.id]
                self.sound_mgr.remove_sound(s.id)

            sec_list = self.tabs_config.get(self.current_tab, {}).get(folder, [])
            if sec in sec_list:
                sec_list.remove(sec)
            if not sec_list:
                sec_list.append("Main")

            self._relayout_cards()
            self._update_count_label()
            self._render_tabs_bar()
            self._rebind_all_hotkeys()
            self._save_sounds_config()

    def _toggle_section_collapse(self, folder: str, sec: str):
        key = (self.current_tab, folder, sec)
        if key in self.collapsed_sections:
            self.collapsed_sections.remove(key)
        else:
            self.collapsed_sections.add(key)
        self._relayout_cards()

    # --- Sound Addition & Relocation ---

    def _prompt_add_sound_to_section(self, folder: str, section: str):
        file_paths = filedialog.askopenfilenames(
            title=f"Select Audio File(s) for [{self.current_tab} / {folder} / {section}]",
            filetypes=[
                ("Supported Audio", "*.mp3;*.wav;*.ogg;*.flac"),
                ("MP3 files", "*.mp3"),
                ("WAV files", "*.wav"),
                ("OGG files", "*.ogg"),
                ("FLAC files", "*.flac")
            ]
        )
        if not file_paths:
            return

        # Ensure destination folder & section exist in tabs_config
        if self.current_tab not in self.tabs_config:
            self.tabs_config[self.current_tab] = {folder: [section]}
        elif folder not in self.tabs_config[self.current_tab]:
            self.tabs_config[self.current_tab][folder] = [section]
        elif section not in self.tabs_config[self.current_tab][folder]:
            self.tabs_config[self.current_tab][folder].append(section)

        # Pre-calculate duplicate count for batch progress
        all_sounds = self.sound_mgr.get_all_sounds()
        existing_path_set = {
            os.path.normcase(os.path.abspath(s.file_path))
            for s in all_sounds
        }

        is_batch = len(file_paths) > 1
        dup_count = 0
        for fp in file_paths:
            np = os.path.normcase(os.path.abspath(fp))
            bn = os.path.splitext(os.path.basename(fp))[0].replace("_", " ").title()
            if np in existing_path_set or any(
                s.name.lower() == bn.lower() and s.tab == self.current_tab and s.folder == folder and s.section == section
                for s in all_sounds
            ):
                dup_count += 1

        remaining_dups = dup_count
        batch_remembered_action: Optional[str] = None

        added_count = 0
        replaced_count = 0
        skipped_count = 0
        added_names = []
        replaced_names = []

        for fp in file_paths:
            norm_chosen_path = os.path.normcase(os.path.abspath(fp))
            base_name = os.path.splitext(os.path.basename(fp))[0].replace("_", " ").title()

            # Refresh list of sounds currently in memory
            current_all_sounds = self.sound_mgr.get_all_sounds()

            # 1. Exact file path match anywhere in the soundboard
            matching_path_sounds = [
                s for s in current_all_sounds
                if os.path.normcase(os.path.abspath(s.file_path)) == norm_chosen_path
            ]

            # 2. Same-name match in this exact destination section
            matching_name_sounds = [
                s for s in current_all_sounds
                if s.name.lower() == base_name.lower()
                and s.tab == self.current_tab
                and s.folder == folder
                and s.section == section
            ]

            duplicate_target = None
            dup_reason = ""
            if matching_path_sounds:
                duplicate_target = matching_path_sounds[0]
                dup_reason = "This exact audio file is already added in your soundboard."
            elif matching_name_sounds:
                duplicate_target = matching_name_sounds[0]
                dup_reason = f"A sound clip named '{duplicate_target.name}' already exists in this section."

            if duplicate_target is not None:
                action = batch_remembered_action

                if action is None:
                    remaining_dups -= 1
                    dlg = DuplicateSoundDialog(
                        parent=self,
                        new_file_path=fp,
                        existing_item=duplicate_target,
                        target_tab=self.current_tab,
                        target_folder=folder,
                        target_section=section,
                        reason=dup_reason,
                        is_batch=is_batch,
                        remaining_duplicates_count=max(0, remaining_dups)
                    )
                    self.wait_window(dlg)
                    action = dlg.choice
                    if dlg.apply_to_all and action in ("replace", "duplicate", "skip"):
                        batch_remembered_action = action
                else:
                    remaining_dups -= 1

                if action == "replace":
                    # Stop previous playback if active
                    self.engine.stop_sound(duplicate_target.id)

                    # Update existing item with new file and location
                    duplicate_target.file_path = fp
                    duplicate_target.name = base_name
                    duplicate_target.tab = self.current_tab
                    duplicate_target.folder = folder
                    duplicate_target.section = section
                    self.sound_mgr.reload_sound_data(duplicate_target)

                    # Re-create card widget to refresh UI display
                    if duplicate_target.id in self.cards:
                        self.cards[duplicate_target.id].destroy()
                        del self.cards[duplicate_target.id]
                    self._create_sound_card(duplicate_target)

                    replaced_count += 1
                    replaced_names.append(duplicate_target.name)

                elif action == "duplicate":
                    # Generate distinct copy name
                    existing_names = [s.name for s in self.sound_mgr.get_all_sounds()]
                    dup_name = base_name
                    copy_num = 2
                    while dup_name in existing_names:
                        dup_name = f"{base_name} ({copy_num})"
                        copy_num += 1

                    color = PALETTE_COLORS[len(self.cards) % len(PALETTE_COLORS)]
                    item = self.sound_mgr.add_sound(
                        name=dup_name,
                        file_path=fp,
                        hotkey="",
                        volume=1.0,
                        color=color,
                        tab=self.current_tab,
                        folder=folder,
                        section=section
                    )
                    self._create_sound_card(item)

                    added_count += 1
                    added_names.append(dup_name)

                elif action == "cancel_all":
                    skipped_count += 1
                    break  # Stop processing remaining files in batch

                else:  # "skip" or "cancel"
                    skipped_count += 1
                    continue

            else:
                # No duplicate detected - add sound normally
                color = PALETTE_COLORS[len(self.cards) % len(PALETTE_COLORS)]
                item = self.sound_mgr.add_sound(
                    name=base_name,
                    file_path=fp,
                    hotkey="",
                    volume=1.0,
                    color=color,
                    tab=self.current_tab,
                    folder=folder,
                    section=section
                )
                self._create_sound_card(item)
                added_count += 1
                added_names.append(base_name)

        # Batch finished: update UI and persist configuration once
        if added_count > 0 or replaced_count > 0:
            self._render_tabs_bar()
            self._update_tab_header_ui()
            self._relayout_cards()
            self._update_count_label()
            self._rebind_all_hotkeys()
            self._save_sounds_config()

        # Provide feedback to the user
        if not is_batch:
            # Single-file feedback
            if replaced_count > 0:
                messagebox.showinfo(
                    "Sound Replaced",
                    f"Sound '{replaced_names[0]}' was successfully replaced / moved to [{self.current_tab} > {folder} > {section}]."
                )
            elif added_count > 0:
                messagebox.showinfo(
                    "Sound Added",
                    f"Added '{added_names[0]}' to [{self.current_tab} > {folder} > {section}]."
                )
        else:
            # Multi-file batch feedback
            summary_msg = (
                f"Batch audio import complete:\n\n"
                f"• {added_count} sound(s) added\n"
                f"• {replaced_count} sound(s) replaced\n"
                f"• {skipped_count} sound(s) skipped\n\n"
                f"Destination: [{self.current_tab} > {folder} > {section}]"
            )
            messagebox.showinfo("Batch Import Complete", summary_msg)

    def _prompt_add_sound_to_folder(self, folder: str):
        sec_list = self.tabs_config.get(self.current_tab, {}).get(folder, ["Main"])
        if not sec_list:
            sec_list = ["Main"]
            self.tabs_config.setdefault(self.current_tab, {})[folder] = sec_list
        target_sec = sec_list[0]
        self._prompt_add_sound_to_section(folder, target_sec)

    def _prompt_add_sound(self):
        folders_dict = self.tabs_config.get(self.current_tab, {})
        if not folders_dict:
            folders_dict = {"Main": ["Main"]}
            self.tabs_config[self.current_tab] = folders_dict
        first_folder = next(iter(folders_dict.keys()))
        self._prompt_add_sound_to_folder(first_folder)

    def _prompt_move_sound(self, item: SoundItem):
        def on_moved(sound_item: SoundItem, new_tab: str, new_folder: str, new_section: str):
            sound_item.tab = new_tab
            sound_item.folder = new_folder
            sound_item.section = new_section

            # Ensure hierarchy exists in tabs_config
            if new_tab not in self.tabs_config:
                self.tabs_config[new_tab] = {new_folder: [new_section]}
            elif new_folder not in self.tabs_config[new_tab]:
                self.tabs_config[new_tab][new_folder] = [new_section]
            elif new_section not in self.tabs_config[new_tab][new_folder]:
                self.tabs_config[new_tab][new_folder].append(new_section)

            self._render_tabs_bar()
            self._update_tab_header_ui()
            self._relayout_cards()
            self._update_count_label()
            self._save_sounds_config()

        MoveSoundDialog(
            parent=self,
            sound_item=item,
            tabs_config=self.tabs_config,
            current_tab=self.current_tab,
            on_move_callback=on_moved
        )

    def _on_simplicity_toggled(self):
        self.simplicity_mode = bool(self.simplicity_var.get())
        if "toggles" not in self.config_data:
            self.config_data["toggles"] = {}
        self.config_data["toggles"]["simplicity_mode"] = self.simplicity_mode
        self.config_mgr.save(self.config_data)

        # Switch all sound cards to the selected mode
        for card in self.cards.values():
            card.set_compact_mode(self.simplicity_mode)

        self._relayout_cards()

    def _on_category_filter_changed(self, choice: str):
        if "Quick" in choice:
            self.category_filter = "Quick"
        elif "Long" in choice:
            self.category_filter = "Long"
        else:
            self.category_filter = "All"
        self._relayout_cards()

    def _relayout_cards(self, filter_query: Optional[str] = None):
        for widget in self.sound_scroll.winfo_children():
            widget.grid_forget()

        q = (filter_query if filter_query is not None else self.search_var.get()).lower().strip()
        cols = 3
        current_row = 0
        total_sounds_in_tab = 0

        # Current tab's folders
        folders_dict = self.tabs_config.get(self.current_tab, {})
        if not folders_dict:
            folders_dict = {"Main": ["Main"]}
            self.tabs_config[self.current_tab] = folders_dict

        # Collect cards for this tab
        active_tab_cards = [
            card for card in self.cards.values()
            if card.item.tab == self.current_tab
        ]

        # Group cards by (folder, section)
        # map: folder -> section -> list of cards
        grouped_cards: Dict[str, Dict[str, List[SoundCard]]] = {}
        for f_name, sec_list in folders_dict.items():
            grouped_cards[f_name] = {s_name: [] for s_name in sec_list}

        for card in active_tab_cards:
            total_sounds_in_tab += 1
            if q and q not in card.item.name.lower() and q not in card.item.hotkey.lower():
                continue
            if self.category_filter == "Quick" and not card.item.is_quick:
                continue
            if self.category_filter == "Long" and card.item.is_quick:
                continue

            f = card.item.folder
            s = card.item.section

            # Ensure folder exists in map
            if f not in grouped_cards:
                grouped_cards[f] = {}
                if f not in folders_dict:
                    folders_dict[f] = []
            # Ensure section exists in map
            if s not in grouped_cards[f]:
                grouped_cards[f][s] = []
                if s not in folders_dict[f]:
                    folders_dict[f].append(s)

            grouped_cards[f][s].append(card)

        # Render each Folder (Tier 2) and its Sections (Tier 3)
        for f_name, sections_map in grouped_cards.items():
            total_folder_sounds = sum(len(c_list) for c_list in sections_map.values())
            is_folder_collapsed = (self.current_tab, f_name) in self.collapsed_folders

            # ──────────────────────────────────────────────────────────
            # TIER 2: FOLDER SEPARATOR (Outer Boundary)
            # ──────────────────────────────────────────────────────────
            f_height = 30 if self.simplicity_mode else 38
            f_pady = (8, 2) if self.simplicity_mode else (12, 4)
            f_frame = ctk.CTkFrame(self.sound_scroll, fg_color="#1E1E2E", corner_radius=8, height=f_height)
            f_frame.grid(row=current_row, column=0, columnspan=cols, sticky="ew", padx=6, pady=f_pady)

            # Left side: Collapse toggle + Folder Icon + Folder Name + Count
            f_left = ctk.CTkFrame(f_frame, fg_color="transparent")
            f_left.pack(side="left", padx=10, pady=4)

            f_toggle_char = "▶" if is_folder_collapsed else "▼"
            f_toggle_btn = ctk.CTkButton(
                f_left,
                text=f_toggle_char,
                width=26,
                height=26,
                fg_color="#313244",
                hover_color="#45475A",
                text_color="#89B4FA",
                font=ctk.CTkFont(size=11, weight="bold"),
                corner_radius=4,
                command=lambda f=f_name: self._toggle_folder_collapse(f)
            )
            f_toggle_btn.pack(side="left", padx=(0, 6))

            f_hdr_lbl = ctk.CTkLabel(
                f_left,
                text=f"📁 {f_name.upper()}",
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color="#89B4FA"
            )
            f_hdr_lbl.pack(side="left", padx=(0, 8))

            f_cnt_lbl = ctk.CTkLabel(
                f_left,
                text=f"({total_folder_sounds} sounds)",
                font=ctk.CTkFont(size=11),
                text_color="#A6ADC8"
            )
            f_cnt_lbl.pack(side="left")

            # Right side: + Add Section, + Add Sound, Rename, Delete
            f_right = ctk.CTkFrame(f_frame, fg_color="transparent")
            f_right.pack(side="right", padx=10, pady=4)

            add_sec_btn = ctk.CTkButton(
                f_right,
                text="+ Add Section",
                width=95,
                height=26,
                fg_color="#CBA6F7",
                hover_color="#B4BEFE",
                text_color="#11111B",
                font=ctk.CTkFont(size=11, weight="bold"),
                corner_radius=6,
                command=lambda f=f_name: self._prompt_add_section(f)
            )
            add_sec_btn.pack(side="left", padx=(0, 6))

            add_sound_to_f_btn = ctk.CTkButton(
                f_right,
                text="+ Add Sound",
                width=88,
                height=26,
                fg_color="#89B4FA",
                hover_color="#74C7EC",
                text_color="#11111B",
                font=ctk.CTkFont(size=11, weight="bold"),
                corner_radius=6,
                command=lambda f=f_name: self._prompt_add_sound_to_folder(f)
            )
            add_sound_to_f_btn.pack(side="left", padx=(0, 6))

            rename_f_btn = ctk.CTkButton(
                f_right,
                text="✏ Rename",
                width=68,
                height=26,
                fg_color="#313244",
                hover_color="#45475A",
                text_color="#CDD6F4",
                font=ctk.CTkFont(size=11),
                corner_radius=6,
                command=lambda f=f_name: self._prompt_rename_folder(f)
            )
            rename_f_btn.pack(side="left", padx=(0, 6))

            del_f_btn = ctk.CTkButton(
                f_right,
                text="✕",
                width=26,
                height=26,
                fg_color="#313244",
                hover_color="#ED8796",
                text_color="#A5ADCB",
                font=ctk.CTkFont(size=11, weight="bold"),
                corner_radius=6,
                command=lambda f=f_name: self._prompt_delete_folder(f)
            )
            del_f_btn.pack(side="left")

            current_row += 1

            if is_folder_collapsed:
                continue

            # If folder has no sections at all
            if not sections_map:
                empty_f_lbl = ctk.CTkLabel(
                    self.sound_scroll,
                    text=f"Folder '{f_name}' has no sections yet. Click '+ Add Section' above to create a section boundary!",
                    font=ctk.CTkFont(size=11, slant="italic"),
                    text_color="#6C7086"
                )
                empty_f_lbl.grid(row=current_row, column=0, columnspan=cols, padx=12, pady=6)
                current_row += 1
                continue

            # Render each Section (Tier 3) inside this Folder
            for s_name, s_cards in sections_map.items():
                is_sec_collapsed = (self.current_tab, f_name, s_name) in self.collapsed_sections

                # ──────────────────────────────────────────────────────────
                # TIER 3: SECTION SUB-SEPARATOR (Inner Separator)
                # ──────────────────────────────────────────────────────────
                s_height = 26 if self.simplicity_mode else 32
                s_pady = (2, 2) if self.simplicity_mode else (4, 4)
                s_pad_left = 14 if self.simplicity_mode else 16
                s_frame = ctk.CTkFrame(
                    self.sound_scroll,
                    fg_color="#181825",
                    border_width=1,
                    border_color="#313244",
                    corner_radius=6,
                    height=s_height
                )
                s_frame.grid(row=current_row, column=0, columnspan=cols, sticky="ew", padx=(s_pad_left, 6), pady=s_pady)

                # Left side: Collapse toggle + Tag Icon + Section Name + Count
                s_left = ctk.CTkFrame(s_frame, fg_color="transparent")
                s_left.pack(side="left", padx=8, pady=3)

                s_toggle_char = "▶" if is_sec_collapsed else "▼"
                s_toggle_btn = ctk.CTkButton(
                    s_left,
                    text=s_toggle_char,
                    width=22,
                    height=22,
                    fg_color="#262738",
                    hover_color="#36384C",
                    text_color="#CBA6F7",
                    font=ctk.CTkFont(size=10, weight="bold"),
                    corner_radius=4,
                    command=lambda f=f_name, s=s_name: self._toggle_section_collapse(f, s)
                )
                s_toggle_btn.pack(side="left", padx=(0, 6))

                s_hdr_lbl = ctk.CTkLabel(
                    s_left,
                    text=f"🏷️ SECTION: {s_name.upper()}",
                    font=ctk.CTkFont(size=11, weight="bold"),
                    text_color="#CBA6F7"
                )
                s_hdr_lbl.pack(side="left", padx=(0, 8))

                s_cnt_lbl = ctk.CTkLabel(
                    s_left,
                    text=f"({len(s_cards)} sounds)",
                    font=ctk.CTkFont(size=10),
                    text_color="#9399B2"
                )
                s_cnt_lbl.pack(side="left")

                # Right side: + Add Sound, Rename, Delete
                s_right = ctk.CTkFrame(s_frame, fg_color="transparent")
                s_right.pack(side="right", padx=8, pady=3)

                add_sound_to_sec_btn = ctk.CTkButton(
                    s_right,
                    text="+ Add Sound",
                    width=80,
                    height=22,
                    fg_color="#CBA6F7",
                    hover_color="#B4BEFE",
                    text_color="#11111B",
                    font=ctk.CTkFont(size=10, weight="bold"),
                    corner_radius=4,
                    command=lambda f=f_name, s=s_name: self._prompt_add_sound_to_section(f, s)
                )
                add_sound_to_sec_btn.pack(side="left", padx=(0, 4))

                rename_sec_btn = ctk.CTkButton(
                    s_right,
                    text="✏",
                    width=24,
                    height=22,
                    fg_color="#262738",
                    hover_color="#36384C",
                    text_color="#CDD6F4",
                    font=ctk.CTkFont(size=10),
                    corner_radius=4,
                    command=lambda f=f_name, s=s_name: self._prompt_rename_section(f, s)
                )
                rename_sec_btn.pack(side="left", padx=(0, 4))

                del_sec_btn = ctk.CTkButton(
                    s_right,
                    text="✕",
                    width=22,
                    height=22,
                    fg_color="#262738",
                    hover_color="#ED8796",
                    text_color="#A5ADCB",
                    font=ctk.CTkFont(size=10, weight="bold"),
                    corner_radius=4,
                    command=lambda f=f_name, s=s_name: self._prompt_delete_section(f, s)
                )
                del_sec_btn.pack(side="left")

                current_row += 1

                if is_sec_collapsed:
                    continue

                # Cards in this Section
                if s_cards:
                    if self.simplicity_mode:
                        for c in s_cards:
                            c.grid(row=current_row, column=0, columnspan=cols, padx=6, pady=1, sticky="ew")
                            current_row += 1
                    else:
                        for idx, c in enumerate(s_cards):
                            r = current_row + (idx // cols)
                            col = idx % cols
                            c.grid(row=r, column=col, padx=6, pady=6, sticky="nsew")
                        current_row += (len(s_cards) + cols - 1) // cols
                else:
                    empty_sec_lbl = ctk.CTkLabel(
                        self.sound_scroll,
                        text=f"Section '{s_name}' is empty. Click '+ Add Sound' above to add audio clips into this boundary!",
                        font=ctk.CTkFont(size=11, slant="italic"),
                        text_color="#6C7086"
                    )
                    empty_sec_lbl.grid(row=current_row, column=0, columnspan=cols, padx=16, pady=6)
                    current_row += 1

        if total_sounds_in_tab == 0:
            empty_lbl = ctk.CTkLabel(
                self.sound_scroll,
                text=f"Profile '{self.current_tab}' has no sounds yet.\nClick '+ Add Folder' or '+ Add Sound File' to get started!",
                font=ctk.CTkFont(size=13),
                text_color="#6C7086"
            )
            empty_lbl.grid(row=current_row, column=0, columnspan=cols, pady=40)

    def _filter_sounds(self):
        self._relayout_cards(self.search_var.get())

    def _toggle_sound_item(self, item: SoundItem):
        """
        Toggles sound playback:
        - If active / currently playing: STOPS it immediately and resets progress.
        - If stopped / idle: PLAYS the sound.
        """
        if self.engine.is_sound_playing(item.id):
            self._stop_sound_item(item)
        else:
            self._play_sound_item(item)

    def _play_sound_item(self, item: SoundItem):
        if item.audio_data is None:
            messagebox.showerror("Audio Error", f"Sound file could not be loaded:\n{item.load_error or 'File not found'}")
            return

        # Start from current seek position if user dragged seekbar before playing
        start_sec = item.current_position if (0 < item.current_position < item.duration_seconds - 0.2) else 0.0

        started = self.engine.play_sound(
            sound_id=item.id,
            audio_data=item.audio_data,
            volume=item.volume,
            mode="restart",
            loop=item.loop,
            start_seconds=start_sec
        )
        if started:
            if item.id in self.cards:
                self.cards[item.id].set_playing(True)
        else:
            self._stop_sound_item(item)

    def _stop_sound_item(self, item: SoundItem):
        self.engine.stop_sound(item.id)
        item.current_position = 0.0
        if item.id in self.cards:
            self.cards[item.id].set_playing(False)
            self.cards[item.id].update_live_progress(0.0, item.duration_seconds, item.duration_seconds, is_playing=False)

    def _on_card_seek(self, item: SoundItem, target_seconds: float):
        """Called when user drags or clicks on the live music player seekbar."""
        item.current_position = max(0.0, min(item.duration_seconds, target_seconds))
        if self.engine.is_sound_playing(item.id):
            # Live seek without stopping or cutting off the music
            self.engine.seek_sound(item.id, item.current_position)

    def _stop_all_sounds(self):
        self.engine.stop_all()
        for card in self.cards.values():
            card.item.current_position = 0.0
            card.set_playing(False)
            card.update_live_progress(0.0, card.total_dur, card.total_dur, is_playing=False)

    def _record_sound_hotkey(self, item: SoundItem, on_recorded_cb):
        def cb(combo: str):
            for other in self.sound_mgr.get_all_sounds():
                if other.id != item.id and other.hotkey == combo:
                    other.hotkey = ""
                    if other.id in self.cards:
                        self.cards[other.id]._update_hotkey_ui("")
            item.hotkey = combo
            on_recorded_cb(combo)
            self._rebind_all_hotkeys()
            self._save_sounds_config()

        self.hotkey_mgr.start_recording(cb)

    def _clear_sound_hotkey(self, item: SoundItem):
        item.hotkey = ""
        self._rebind_all_hotkeys()
        self._save_sounds_config()

    def _change_sound_volume(self, item: SoundItem, vol: float):
        # Push new volume to the live ActiveSoundInstance immediately so both
        # headphones and virtual-mic outputs reflect the change without restart.
        self.engine.update_sound_volume(item.id, vol)
        self._save_sounds_config()

    def _toggle_sound_loop(self, item: SoundItem, loop: bool):
        self._save_sounds_config()

    def _delete_sound_item(self, item: SoundItem):
        if messagebox.askyesno("Delete Sound", f"Remove '{item.name}' from soundboard?"):
            self.engine.stop_sound(item.id)
            if item.id in self.cards:
                self.cards[item.id].destroy()
                del self.cards[item.id]
            self.sound_mgr.remove_sound(item.id)
            self._relayout_cards()
            self._update_count_label()
            self._render_tabs_bar()
            self._rebind_all_hotkeys()
            self._save_sounds_config()

    def _update_count_label(self):
        all_sounds = self.sound_mgr.get_all_sounds()
        tab_sounds = [s for s in all_sounds if s.tab == self.current_tab]
        quick_c = len([s for s in tab_sounds if s.is_quick])
        long_c = len([s for s in tab_sounds if not s.is_quick])
        total_c = len(tab_sounds)

        self.count_lbl.configure(text=f"{total_c} sounds in {self.current_tab}  (⚡ {quick_c} quick | 🎵 {long_c} long)")

        self.cat_filter_btn.configure(values=[
            f"All ({total_c})",
            f"⚡ Quick ({quick_c})",
            f"🎵 Long ({long_c})"
        ])

    # --- Hotkey Dispatching ---

    def _rebind_all_hotkeys(self):
        self.hotkey_mgr.clear_all()

        stop_hk = self.config_data.get("stop_all_hotkey", "F12")
        if stop_hk:
            self.hotkey_mgr.register(stop_hk, lambda: self.after(0, self._stop_all_sounds))

        for item in self.sound_mgr.get_all_sounds():
            if item.hotkey:
                def make_trigger(s_item=item):
                    return lambda: self.after(0, lambda: self._toggle_sound_item(s_item))
                self.hotkey_mgr.register(item.hotkey, make_trigger(item))

    def _record_stop_hotkey(self):
        self.stop_hk_btn.configure(text="[Press Key...]", fg_color="#F5A97F", text_color="#181825")

        def on_recorded(combo: str):
            self.config_data["stop_all_hotkey"] = combo
            self.stop_all_btn.configure(text=f"⏹ STOP ALL ({combo})")
            self.stop_hk_btn.configure(text=f"Stop Hotkey: [{combo}]", fg_color="#313244", text_color="#CDD6F4")
            self._rebind_all_hotkeys()
            self.config_mgr.save(self.config_data)

        self.hotkey_mgr.start_recording(on_recorded)

    # --- Volume & Mute Handlers ---

    def _toggle_mic_mute(self):
        self.engine.mic_muted = not self.engine.mic_muted
        if self.engine.mic_muted:
            self.mic_mute_btn.configure(text="🎤 MIC MUTED", fg_color="#F38BA8", hover_color="#EB6F92", text_color="#11111B")
        else:
            self.mic_mute_btn.configure(text="🎤 MIC ON", fg_color="#313244", hover_color="#45475A", text_color="#A6E3A1")
        self.config_data["toggles"]["mic_muted"] = self.engine.mic_muted

    def _toggle_sb_mute(self):
        self.engine.sb_muted = not self.engine.sb_muted
        if self.engine.sb_muted:
            self.sb_mute_btn.configure(text="🔊 SB MUTED", fg_color="#F38BA8", hover_color="#EB6F92", text_color="#11111B")
        else:
            self.sb_mute_btn.configure(text="🔊 SB ON", fg_color="#313244", hover_color="#45475A", text_color="#A6E3A1")
        self.config_data["toggles"]["sb_muted"] = self.engine.sb_muted

    def _toggle_sidetone(self):
        self.engine.sidetone_enabled = not self.engine.sidetone_enabled
        if self.engine.sidetone_enabled:
            self.sidetone_btn.configure(text="🎧 HEAR SELF: ON", fg_color="#39C5BB", hover_color="#74C7EC", text_color="#0F111A")
        else:
            self.sidetone_btn.configure(text="🎧 HEAR SELF: OFF", fg_color="#252A40", hover_color="#313754", text_color="#A6ADC8")
        if "toggles" not in self.config_data:
            self.config_data["toggles"] = {}
        self.config_data["toggles"]["sidetone_enabled"] = self.engine.sidetone_enabled

    # ------------------------------------------------------------------
    # Always-On-Top
    # ------------------------------------------------------------------
    def _enforce_always_on_top(self):
        """Re-assert Win32 HWND_TOPMOST every 500 ms so fullscreen apps
        (e.g. Roblox exclusive-fullscreen) cannot push us to the back."""
        if not self.always_on_top:
            return  # Stop looping when toggled OFF
        try:
            HWND_TOPMOST  = -1
            SWP_NOMOVE    = 0x0002
            SWP_NOSIZE    = 0x0001
            SWP_NOACTIVATE = 0x0010
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            if hwnd == 0:
                hwnd = self.winfo_id()
            ctypes.windll.user32.SetWindowPos(
                hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
            )
        except Exception:
            pass
        self.after(500, self._enforce_always_on_top)

    def _toggle_always_on_top(self):
        self.always_on_top = not self.always_on_top
        self.wm_attributes("-topmost", self.always_on_top)
        if self.always_on_top:
            self._enforce_always_on_top()
        aot_text = "📌 ON TOP: ON"  if self.always_on_top else "📌 ON TOP: OFF"
        aot_fg   = "#CBA6F7"        if self.always_on_top else "#313244"
        aot_tc   = "#11111B"        if self.always_on_top else "#A6ADC8"
        self.aot_btn.configure(text=aot_text, fg_color=aot_fg, text_color=aot_tc)
        if "toggles" not in self.config_data:
            self.config_data["toggles"] = {}
        self.config_data["toggles"]["always_on_top"] = self.always_on_top
        self.config_mgr.save(self.config_data)

    def _on_mic_gain_change(self, val: float):
        self.engine.mic_volume = val
        self.lbl_mic_val.configure(text=f"{int(val * 100)}%")
        self.config_data["volumes"]["mic_volume"] = round(val, 2)

    def _on_sb_mic_vol_change(self, val: float):
        self.engine.sb_mic_volume = val
        self.lbl_sb_mic_val.configure(text=f"{int(val * 100)}%")
        self.config_data["volumes"]["sb_mic_volume"] = round(val, 2)

    def _on_sb_hp_vol_change(self, val: float):
        self.engine.sb_hp_volume = val
        self.lbl_sb_hp_val.configure(text=f"{int(val * 100)}%")
        self.config_data["volumes"]["sb_hp_volume"] = round(val, 2)

    # --- Voice Changer Handlers ---

    def _apply_vc_toggle_ui(self, enabled: bool):
        if enabled:
            self.vc_toggle_btn.configure(
                text="🎭 VC: ON", fg_color="#39C5BB", hover_color="#74C7EC", text_color="#0F111A"
            )
            if hasattr(self, "header_vc_btn"):
                self.header_vc_btn.configure(
                    text="🎭 VC: ON", fg_color="#39C5BB", hover_color="#74C7EC", text_color="#0F111A"
                )
        else:
            self.vc_toggle_btn.configure(
                text="🎭 VC: OFF", fg_color="#252A40", hover_color="#313754", text_color="#A6ADC8"
            )
            if hasattr(self, "header_vc_btn"):
                self.header_vc_btn.configure(
                    text="🎭 VC: OFF", fg_color="#252A40", hover_color="#313754", text_color="#A6ADC8"
                )

    def _toggle_voice_changer(self):
        if self.voice_changer is None:
            messagebox.showerror("Voice Changer Unavailable", "Voice changer module could not be loaded.", parent=self)
            return

        if not self._vc_desired_enabled:
            if not self.voice_changer.is_installed():
                msg = "Voice engine not installed. Run setup_env.bat in E:\\new\\voice_engine\\ first."
                self.vc_status_lbl.configure(text="Engine not installed", text_color="#F38BA8")
                messagebox.showwarning("Voice Engine Not Installed", msg, parent=self)
                return

            voices = self._scan_vc_voices()
            self.vc_voice_combo.configure(values=voices)
            selected_voice = self.vc_voice_combo.get()
            if selected_voice not in voices:
                selected_voice = voices[0]
                self.vc_voice_combo.set(selected_voice)

            if not selected_voice or selected_voice == "(No voices)":
                voices_dir = self.vc_config.get("voices_dir", "D:\\voices")
                messagebox.showwarning("No Voices Found", f"No voice folders found in {voices_dir}.", parent=self)
                return

            self._vc_desired_enabled = True
            self._vc_req_id += 1
            req_id = self._vc_req_id
            voices_dir = str(self.vc_config.get("voices_dir", "D:\\voices"))

            self._vc_busy_status = "Starting engine..."
            self.vc_toggle_btn.configure(
                text="🎭 VC: ...", fg_color="#F9E2AF", hover_color="#F9E2AF", text_color="#0F111A"
            )
            if hasattr(self, "header_vc_btn"):
                self.header_vc_btn.configure(
                    text="🎭 VC: ...", fg_color="#F9E2AF", hover_color="#F9E2AF", text_color="#0F111A"
                )
            self.vc_status_lbl.configure(text=self._vc_busy_status, text_color="#F9E2AF")

            def _start_and_load():
                ok = self.voice_changer.start_engine()
                if not ok:
                    err = self.voice_changer.last_error or "Engine failed to start"
                    self.after(0, lambda: self._on_vc_async_done(req_id, False, selected_voice, err))
                    return
                self.after(0, lambda: self._set_vc_busy_if_current(req_id, f"Loading {selected_voice}..."))
                resp = self.voice_changer.load_voice(selected_voice, voices_dir)
                success = resp.get("status") == "ok"
                err = "" if success else resp.get("message", "Failed to load voice")
                self.after(0, lambda: self._on_vc_async_done(req_id, success, selected_voice, err))

            threading.Thread(target=_start_and_load, daemon=True).start()
        else:
            self._vc_desired_enabled = False
            self._vc_req_id += 1
            self._vc_busy_status = None
            self.voice_changer.is_enabled = False
            self.voice_changer.clear_error()
            self.vc_config["enabled"] = False
            self.config_mgr.save(self.config_data)
            self._apply_vc_toggle_ui(False)
            self._update_vc_status_label()

    def _set_vc_busy_if_current(self, req_id: int, text: str):
        if req_id == self._vc_req_id and self._vc_desired_enabled:
            self._vc_busy_status = text
            self.vc_status_lbl.configure(text=text, text_color="#F9E2AF")

    def _on_vc_async_done(self, req_id: int, success: bool, voice_name: str, error_msg: str):
        if req_id != self._vc_req_id:
            return
        self._vc_busy_status = None
        if not self._vc_desired_enabled:
            if self.voice_changer is not None:
                self.voice_changer.is_enabled = False
            self._apply_vc_toggle_ui(False)
            self._update_vc_status_label()
            return

        if success and self.voice_changer is not None:
            self.voice_changer.is_enabled = True
            self.vc_config["enabled"] = True
            self.vc_config["current_voice"] = voice_name
            self.config_mgr.save(self.config_data)
            self._apply_vc_toggle_ui(True)
        else:
            self._vc_desired_enabled = False
            if self.voice_changer is not None:
                self.voice_changer.is_enabled = False
            self.vc_config["enabled"] = False
            self.config_mgr.save(self.config_data)
            self._apply_vc_toggle_ui(False)
            if error_msg:
                self.vc_status_lbl.configure(text=f"Error: {error_msg[:42]}", text_color="#F38BA8")
                return
        self._update_vc_status_label()

    def _on_vc_voice_changed(self, choice: str):
        if not choice or choice == "(No voices)":
            return
        self.vc_config["current_voice"] = choice
        self.config_mgr.save(self.config_data)
        if self.voice_changer is not None and self._vc_desired_enabled:
            self._vc_req_id += 1
            req_id = self._vc_req_id
            voices_dir = str(self.vc_config.get("voices_dir", "D:\\voices"))
            self._vc_busy_status = f"Loading voice ({choice})..."
            self.vc_status_lbl.configure(text=self._vc_busy_status, text_color="#F9E2AF")

            def _load():
                resp = self.voice_changer.load_voice(choice, voices_dir)
                success = resp.get("status") == "ok"
                err = "" if success else resp.get("message", "Failed to load voice")
                self.after(0, lambda: self._on_vc_async_done(req_id, success, choice, err))

            threading.Thread(target=_load, daemon=True).start()

    def _set_vc_pitch_preset(self, semitones: int):
        self.vc_pitch_slider.set(semitones)
        self._on_vc_pitch_changed(semitones)

    def _on_vc_pitch_changed(self, val: float):
        semitones = int(round(val))
        self.vc_pitch_val_lbl.configure(text=self._format_vc_pitch(semitones))
        self.vc_config["pitch_semitones"] = semitones
        if semitones != self._vc_last_sent_pitch:
            self._vc_last_sent_pitch = semitones
            if self.voice_changer is not None:
                threading.Thread(target=self.voice_changer.set_pitch, args=(semitones,), daemon=True).start()
        if self._vc_pitch_save_job is not None:
            try:
                self.after_cancel(self._vc_pitch_save_job)
            except Exception:
                pass
        self._vc_pitch_save_job = self.after(300, self._save_vc_pitch_config)

    def _save_vc_pitch_config(self):
        self._vc_pitch_save_job = None
        self.config_mgr.save(self.config_data)

    def _on_vc_index_changed(self, val: float):
        rate = max(0.0, min(1.0, round(float(val), 1)))
        self.vc_index_val_lbl.configure(text=f"{rate:.1f}")
        self.vc_config["index_rate"] = rate
        if rate != self._vc_last_sent_index:
            self._vc_last_sent_index = rate
            if self.voice_changer is not None:
                threading.Thread(target=self.voice_changer.set_index_rate, args=(rate,), daemon=True).start()
        if self._vc_index_save_job is not None:
            try:
                self.after_cancel(self._vc_index_save_job)
            except Exception:
                pass
        self._vc_index_save_job = self.after(300, self._save_vc_index_config)

    def _save_vc_index_config(self):
        self._vc_index_save_job = None
        self.config_mgr.save(self.config_data)

    def _on_vc_f0_changed(self, choice: str):
        method = str(choice).strip().lower()
        if method not in ("rmvpe", "pm"):
            return
        self.vc_config["f0_method"] = method
        self.config_mgr.save(self.config_data)
        if self.voice_changer is not None:
            threading.Thread(target=self.voice_changer.set_f0_method, args=(method,), daemon=True).start()

    def _on_vc_low_latency_toggled(self):
        enabled = bool(self.vc_low_latency_var.get())
        self.vc_config["low_latency"] = enabled
        self.config_mgr.save(self.config_data)
        if enabled:
            self.vc_f0_combo.set("pm")
        else:
            saved_f0 = str(self.vc_config.get("f0_method", "pm")).lower()
            if saved_f0 in ("rmvpe", "pm"):
                self.vc_f0_combo.set(saved_f0)
        if self.voice_changer is not None:
            def _apply_ll():
                self.voice_changer.set_low_latency(enabled)
                if not enabled:
                    saved_f0 = str(self.vc_config.get("f0_method", "pm")).lower()
                    if saved_f0 in ("rmvpe", "pm"):
                        self.voice_changer.set_f0_method(saved_f0)
            threading.Thread(target=_apply_ll, daemon=True).start()

    def _on_vc_auto_tune_toggled(self):
        enabled = bool(self.vc_auto_tune_var.get())
        self.vc_config["auto_tune"] = enabled
        self.config_mgr.save(self.config_data)
        self._vc_at_bad_streak = 0
        self._vc_at_window_start = 0.0

    # [VC-SIDETONE] handler for "Monitor converted voice only" checkbox
    def _on_vc_monitor_conv_toggled(self):
        enabled = bool(self.vc_monitor_conv_var.get())
        self.vc_config["monitor_converted_only"] = enabled
        if self.engine is not None:
            self.engine.monitor_converted_only = enabled
        self.config_mgr.save(self.config_data)

    def _on_vc_gate_changed(self, val: float):
        db = int(round(float(val)))
        self.vc_gate_val_lbl.configure(text=f"{db} dB")
        self.vc_config["gate_threshold_db"] = float(db)
        if self.voice_changer is not None:
            self.voice_changer.set_gate_threshold(float(db))
        if self._vc_gate_save_job is not None:
            try:
                self.after_cancel(self._vc_gate_save_job)
            except Exception:
                pass
        self._vc_gate_save_job = self.after(300, self._save_vc_gate_config)

    def _save_vc_gate_config(self):
        self._vc_gate_save_job = None
        self.config_mgr.save(self.config_data)

    def _on_vc_noise_suppress_toggled(self):
        enabled = bool(self.vc_ns_var.get())
        self.vc_config["noise_suppression"] = enabled
        if self.voice_changer is not None:
            self.voice_changer.set_noise_suppression(enabled)
        self.config_mgr.save(self.config_data)

    def _on_vc_chunk_changed(self, choice: str):
        try:
            chunk = max(512, min(32768, int(choice)))
        except ValueError:
            return
        self.vc_config["chunk_size"] = chunk
        self.config_mgr.save(self.config_data)
        if self.voice_changer is not None:
            threading.Thread(target=self.voice_changer.set_chunk_size, args=(chunk,), daemon=True).start()

    def _on_vc_mode_changed(self, choice: str):
        mode = "Quality" if str(choice).strip().lower() == "quality" else "Fast"
        self.vc_config["quality_mode"] = mode

        if mode == "Quality":
            f0 = "rmvpe"
            chunk = 12288  # Measured RTF=0.488 on GTX 1650 (<0.8 budget)
            ctx = 0.5
            xfade = 50.0
            idx_rate = 0.0
            ns = False
            auto_tune = False
            low_lat = False
            prebuf_ms = float(self.vc_config.get("quality_prebuffer_ms", 600.0))
            if float(self.vc_config.get("gate_threshold_db", -45.0)) <= -79.5:
                self.vc_config["gate_threshold_db"] = -45.0
                self.vc_gate_slider.set(-45)
                self.vc_gate_val_lbl.configure(text="-45 dB")
        else:
            f0 = "pm"
            chunk = 4096
            ctx = 0.25
            xfade = 30.0
            idx_rate = 0.0
            ns = True
            auto_tune = True
            low_lat = False
            prebuf_ms = 0.0

        self.vc_config["f0_method"] = f0
        self.vc_config["chunk_size"] = chunk
        self.vc_config["context_sec"] = ctx
        self.vc_config["crossfade_ms"] = xfade
        self.vc_config["index_rate"] = idx_rate
        self.vc_config["noise_suppression"] = ns
        self.vc_config["auto_tune"] = auto_tune
        self.vc_config["low_latency"] = low_lat

        # Update UI controls
        self.vc_f0_combo.set(f0)
        self.vc_chunk_combo.set(str(chunk))
        self.vc_index_slider.set(idx_rate)
        self.vc_index_val_lbl.configure(text=f"{idx_rate:.1f}")
        self._vc_last_sent_index = idx_rate
        self.vc_ns_var.set(ns)
        self.vc_auto_tune_var.set(auto_tune)
        self.vc_low_latency_var.set(low_lat)
        self.config_mgr.save(self.config_data)
        self._reset_vc_auto_tune()

        if self.voice_changer is not None:
            gate_db = float(self.vc_config.get("gate_threshold_db", -45.0))
            is_quality = (mode == "Quality")
            def _apply_preset():
                self.voice_changer.set_prebuffer_ms(prebuf_ms if is_quality else 600.0)
                self.voice_changer.set_quality_mode(is_quality)
                self.voice_changer.set_low_latency(low_lat)
                self.voice_changer.set_f0_method(f0)
                self.voice_changer.set_chunk_size(chunk)
                self.voice_changer.set_context_sec(ctx)
                self.voice_changer.set_crossfade_ms(xfade)
                self.voice_changer.set_index_rate(idx_rate)
                self.voice_changer.set_noise_suppression(ns)
                self.voice_changer.set_gate_threshold(gate_db)
            threading.Thread(target=_apply_preset, daemon=True).start()

    def _reset_vc_auto_tune(self):
        self._vc_at_window_start = 0.0
        self._vc_at_bad_streak = 0
        self._vc_at_prev_losses = 0
        self._vc_at_prev_conv = 0

    def _check_vc_auto_tune(self):
        """Monitor underruns/drops over consecutive 5s windows (10s total) and apply lighter settings."""
        if (
            self.voice_changer is None
            or not self.voice_changer.is_enabled
            or not self.voice_changer.is_ready
            or self._vc_busy_status
            or not bool(self.vc_auto_tune_var.get())
        ):
            self._reset_vc_auto_tune()
            return

        now = time.monotonic()
        if now < self._vc_at_cooldown_until:
            return

        diag = self.voice_changer.get_diagnostics()
        total_losses = int(diag.get("underruns", 0)) + int(diag.get("chunks_dropped", 0))
        total_conv = int(diag.get("chunks_converted", 0))

        if self._vc_at_window_start <= 0.0:
            self._vc_at_window_start = now
            self._vc_at_prev_losses = total_losses
            self._vc_at_prev_conv = total_conv
            self._vc_at_bad_streak = 0
            return

        if (now - self._vc_at_window_start) < 5.0:
            return

        delta_losses = max(0, total_losses - self._vc_at_prev_losses)
        delta_conv = max(0, total_conv - self._vc_at_prev_conv)
        self._vc_at_window_start = now
        self._vc_at_prev_losses = total_losses
        self._vc_at_prev_conv = total_conv

        # High underruns/drops while actively converting
        if delta_conv > 0 and delta_losses >= 15:
            self._vc_at_bad_streak += 1
        else:
            self._vc_at_bad_streak = 0

        if self._vc_at_bad_streak < 2:
            return  # Require 2 x 5s = 10 seconds of sustained drops

        self._vc_at_bad_streak = 0
        self._vc_at_cooldown_until = now + 12.0

        cur_f0 = str(self.vc_config.get("f0_method", "pm")).lower()
        cur_ctx = float(self.vc_config.get("context_sec", 0.25))
        cur_chunk = int(self.vc_config.get("chunk_size", 4096))
        is_quality = str(self.vc_config.get("quality_mode", "Fast")).lower() == "quality"

        notice = None
        if is_quality:
            # Quality mode auto-tune may ONLY increase chunk_size (never downgrade rmvpe -> pm)
            next_chunk = None
            for cand in (8192, 12288, 16384):
                if cur_chunk < cand:
                    next_chunk = cand
                    break
            if next_chunk is not None:
                self.vc_config["chunk_size"] = next_chunk
                self.vc_chunk_combo.set(str(next_chunk))
                self.config_mgr.save(self.config_data)
                threading.Thread(target=self.voice_changer.set_chunk_size, args=(next_chunk,), daemon=True).start()
                notice = f"⚡ Auto-tuned: Chunk → {next_chunk}"
        elif cur_f0 != "pm":
            self.vc_config["f0_method"] = "pm"
            self.vc_f0_combo.set("pm")
            self.config_mgr.save(self.config_data)
            threading.Thread(target=self.voice_changer.set_f0_method, args=("pm",), daemon=True).start()
            notice = "⚡ Auto-tuned: F0 → pm"
        elif cur_ctx > 0.15:
            new_ctx = 0.15
            self.vc_config["context_sec"] = new_ctx
            self.config_mgr.save(self.config_data)
            threading.Thread(target=self.voice_changer.set_context_sec, args=(new_ctx,), daemon=True).start()
            notice = f"⚡ Auto-tuned: Context → {new_ctx}s"
        elif cur_chunk < 6144:
            new_chunk = 6144
            self.vc_config["chunk_size"] = new_chunk
            self.config_mgr.save(self.config_data)
            threading.Thread(target=self.voice_changer.set_chunk_size, args=(new_chunk,), daemon=True).start()
            notice = f"⚡ Auto-tuned: Chunk → {new_chunk}"
        elif cur_chunk < 8192:
            new_chunk = 8192
            self.vc_config["chunk_size"] = new_chunk
            self.vc_chunk_combo.set(str(new_chunk))
            self.config_mgr.save(self.config_data)
            threading.Thread(target=self.voice_changer.set_chunk_size, args=(new_chunk,), daemon=True).start()
            notice = f"⚡ Auto-tuned: Chunk → {new_chunk}"

        if notice:
            self._vc_at_notice_text = notice
            self._vc_at_notice_until = now + 6.0

    def _update_vc_status_label(self):
        if self._vc_busy_status:
            self.vc_status_lbl.configure(text=self._vc_busy_status, text_color="#F9E2AF")
            return
        if self.voice_changer is None:
            self.vc_status_lbl.configure(text="VC Unavailable", text_color="#F38BA8")
            return
        if self._vc_desired_enabled and not self.voice_changer.is_enabled and not self._vc_busy_status:
            # Worker disabled VC after max reconnection failures
            self._vc_desired_enabled = False
            self.vc_config["enabled"] = False
            self._apply_vc_toggle_ui(False)

        self._check_vc_auto_tune()
        if self._vc_at_notice_text and time.monotonic() < self._vc_at_notice_until:
            self.vc_status_lbl.configure(text=self._vc_at_notice_text, text_color="#F9E2AF")
            return
        self._vc_at_notice_text = None

        if self.voice_changer.is_enabled:
            if self.voice_changer.is_ready:
                if self.voice_changer.engine_too_slow:
                    self.vc_status_lbl.configure(text="⚠ Engine too slow", text_color="#FAB387")
                else:
                    voice = self.voice_changer.current_voice or self.vc_config.get("current_voice", "")
                    lat = self.voice_changer.latency_ms
                    mode_tag = " [Q]" if self.voice_changer.quality_mode else ""
                    self.vc_status_lbl.configure(text=f"● {voice}{mode_tag} | {lat:.0f} ms", text_color="#A6E3A1")
            elif self.voice_changer.last_error:
                err = self.voice_changer.last_error
                self.vc_status_lbl.configure(text=f"Error: {err[:42]}", text_color="#F38BA8")
            else:
                self.vc_status_lbl.configure(text="Connecting...", text_color="#F9E2AF")
        else:
            if self.voice_changer.last_error:
                err = self.voice_changer.last_error
                self.vc_status_lbl.configure(text=f"Error: {err[:42]}", text_color="#F38BA8")
            else:
                self.vc_status_lbl.configure(text="VC Off", text_color="#A6ADC8")

    # --- Real-Time Update Loop ---

    def _start_update_loop(self):
        def update():
            # 1. Real-time VU Meters
            self.meter_mic.update_level(self.engine.peak_mic_in)
            self.meter_vm.update_level(self.engine.peak_virtual_out)
            self.meter_hp.update_level(self.engine.peak_hp_out)

            # 1b. Live mic level indicator next to noise gate slider
            try:
                import math
                if self.voice_changer is not None and self.voice_changer.is_enabled and self.voice_changer.is_ready:
                    lvl_db = self.voice_changer.input_level_db
                    gate_open = self.voice_changer.gate_is_open
                else:
                    peak = max(1e-4, float(self.engine.peak_mic_in))
                    lvl_db = max(-80.0, min(0.0, 20.0 * math.log10(peak)))
                    thresh = float(self.vc_config.get("gate_threshold_db", -45.0))
                    gate_open = lvl_db >= thresh
                norm = max(0.0, min(1.0, (lvl_db + 75.0) / 75.0))
                self.vc_gate_meter.set(norm)
                self.vc_gate_meter.configure(progress_color="#A6E3A1" if gate_open else "#585B70")
            except Exception:
                pass

            # 2. Live Music Player Tracking & Seekbar updates
            for sid, card in self.cards.items():
                prog = self.engine.get_sound_progress(sid)
                if prog is not None:
                    cur_sec, tot_sec, rem_sec = prog
                    card.item.current_position = cur_sec
                    card.update_live_progress(cur_sec, tot_sec, rem_sec, is_playing=True)
                else:
                    if card.is_playing:
                        # Just finished playing
                        card.item.current_position = 0.0
                        card.set_playing(False)
                        card.update_live_progress(0.0, card.total_dur, card.total_dur, is_playing=False)

            self.after(33, update)

        def update_vc_status():
            self._update_vc_status_label()
            self.after(500, update_vc_status)

        self.after(33, update)
        self.after(500, update_vc_status)

    # --- Save & Close ---

    def _save_sounds_config(self):
        self.config_data["tabs"] = self.tabs_config
        self.config_data["sounds"] = [s.to_dict() for s in self.sound_mgr.get_all_sounds()]
        self.config_mgr.save(self.config_data)

    def _on_close(self):
        # Persist window size and position
        try:
            self.config_data["window_geometry"] = self.geometry()
        except Exception:
            pass
        if self._vc_pitch_save_job is not None:
            try:
                self.after_cancel(self._vc_pitch_save_job)
            except Exception:
                pass
            self._vc_pitch_save_job = None
        if self._vc_index_save_job is not None:
            try:
                self.after_cancel(self._vc_index_save_job)
            except Exception:
                pass
            self._vc_index_save_job = None
        if self._vc_gate_save_job is not None:
            try:
                self.after_cancel(self._vc_gate_save_job)
            except Exception:
                pass
            self._vc_gate_save_job = None
        self._vc_desired_enabled = False
        self.vc_config["enabled"] = False
        self._save_sounds_config()
        if self.voice_changer is not None:
            self.voice_changer.stop_engine()
        self.hotkey_mgr.stop()
        self.engine.stop()
        self.destroy()
