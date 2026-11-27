import os
import customtkinter as ctk
from typing import Callable, Optional
from soundboard.sound_manager import SoundItem

def format_time(seconds: float) -> str:
    """Formats seconds into mm:ss format."""
    s = max(0, int(round(seconds)))
    m = s // 60
    sec = s % 60
    return f"{m:02d}:{sec:02d}"

class SoundCard(ctk.CTkFrame):
    """
    Soundboard card widget supporting two display modes:
      1. Detailed Mode: Full seekbar, live scrub, volume slider, loop toggle, hotkey binder.
      2. Simplicity Mode: Ultra-compact media-player list row (height ~26px) showing
         play/stop icon, sound name, hotkey, duration, file path, and quick actions.
    """
    def __init__(self, master, sound_item: SoundItem,
                 on_play: Callable[[SoundItem], None],
                 on_stop: Callable[[SoundItem], None],
                 on_seek: Callable[[SoundItem, float], None],
                 on_bind_hotkey: Callable[[SoundItem, Callable[[str], None]], None],
                 on_clear_hotkey: Callable[[SoundItem], None],
                 on_volume_change: Callable[[SoundItem, float], None],
                 on_delete: Callable[[SoundItem], None],
                 on_toggle_loop: Callable[[SoundItem, bool], None],
                 on_move: Optional[Callable[[SoundItem], None]] = None,
                 compact: bool = False,
                 **kwargs):
        super().__init__(master, corner_radius=6, fg_color="#24273A", **kwargs)
        self.item = sound_item
        self.on_play = on_play
        self.on_stop = on_stop
        self.on_seek = on_seek
        self.on_bind_hotkey = on_bind_hotkey
        self.on_clear_hotkey = on_clear_hotkey
        self.on_volume_change = on_volume_change
        self.on_delete = on_delete
        self.on_toggle_loop = on_toggle_loop
        self.on_move = on_move
        self.compact = compact

        self.is_playing = False
        self.is_binding = False
        self.is_seeking = False
        self.total_dur = max(0.1, self.item.duration_seconds)

        self._build_ui()

    def set_compact_mode(self, compact: bool):
        """Switches between Simplicity (ultra-compact list) and Detailed layouts on the fly."""
        if self.compact == compact:
            return
        self.compact = compact
        for w in self.winfo_children():
            w.destroy()
        self._build_ui()
        self.set_playing(self.is_playing)

    def _build_ui(self):
        if self.compact:
            self._build_compact_ui()
        else:
            self._build_detailed_ui()

    # =========================================================================
    # SIMPLICITY MODE (Ultra-compact list row matching media player list view)
    # =========================================================================

    def _build_compact_ui(self):
        bg_col = "#1E2B38" if self.is_playing else "#181825"
        border_col = "#A6E3A1" if self.is_playing else "#2A2B3D"
        self.configure(
            fg_color=bg_col,
            border_width=1,
            border_color=border_col,
            corner_radius=4
        )

        inner = ctk.CTkFrame(self, fg_color="transparent")
        inner.pack(fill="x", expand=True, padx=6, pady=2)

        # 1. Play / Stop Icon Button
        play_fg = "#ED8796" if self.is_playing else "#313244"
        play_hov = "#D20F39" if self.is_playing else "#45475A"
        play_tc = "#11111B" if self.is_playing else self.item.color
        play_icon = "⏹" if self.is_playing else "▶"
        self.play_btn = ctk.CTkButton(
            inner,
            text=play_icon,
            width=26,
            height=22,
            font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=play_fg,
            hover_color=play_hov,
            text_color=play_tc,
            corner_radius=4,
            command=self._handle_play_click
        )
        self.play_btn.pack(side="left", padx=(0, 8))

        # 2. Sound Title (Bold, easy to read, click row to play/stop)
        name_tc = "#A6E3A1" if self.is_playing else "#CAD3F5"
        self.title_label = ctk.CTkLabel(
            inner,
            text=self.item.name,
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=name_tc,
            anchor="w"
        )
        self.title_label.pack(side="left", padx=(0, 8))
        self.title_label.bind("<Button-1>", lambda e: self._handle_play_click())

        # 3. Hotkey badge (if assigned or clickable to bind)
        if self.item.hotkey:
            self.hk_btn = ctk.CTkButton(
                inner,
                text=f"[{self.item.hotkey}]",
                width=46,
                height=18,
                font=ctk.CTkFont(size=9, weight="bold"),
                fg_color="#313244",
                hover_color="#45475A",
                text_color="#8AADF4",
                corner_radius=4,
                command=self._handle_hotkey_click
            )
            self.hk_btn.pack(side="left", padx=(0, 6))
            self.hk_btn.bind("<Button-3>", lambda e: self._handle_clear_hotkey())
        else:
            self.hk_btn = ctk.CTkButton(
                inner,
                text="[+Key]",
                width=38,
                height=18,
                font=ctk.CTkFont(size=9),
                fg_color="transparent",
                hover_color="#313244",
                text_color="#585B70",
                corner_radius=4,
                command=self._handle_hotkey_click
            )
            self.hk_btn.pack(side="left", padx=(0, 6))

        # Loop indicator
        if self.item.loop:
            self.loop_lbl = ctk.CTkLabel(
                inner,
                text="🔁",
                font=ctk.CTkFont(size=9),
                text_color="#CBA6F7"
            )
            self.loop_lbl.pack(side="left", padx=(0, 4))

        # --- Right Side Elements ---
        right_box = ctk.CTkFrame(inner, fg_color="transparent")
        right_box.pack(side="right")

        # Delete button '✕'
        self.del_btn = ctk.CTkButton(
            right_box,
            text="✕",
            width=20,
            height=20,
            fg_color="#313244",
            hover_color="#ED8796",
            text_color="#A5ADCB",
            corner_radius=4,
            font=ctk.CTkFont(size=9, weight="bold"),
            command=lambda: self.on_delete(self.item)
        )
        self.del_btn.pack(side="right", padx=(3, 0))

        # Move button '📁'
        if self.on_move:
            self.move_btn = ctk.CTkButton(
                right_box,
                text="📁",
                width=20,
                height=20,
                fg_color="#313244",
                hover_color="#45475A",
                text_color="#CDD6F4",
                corner_radius=4,
                font=ctk.CTkFont(size=9),
                command=lambda: self.on_move(self.item)
            )
            self.move_btn.pack(side="right", padx=(3, 0))

        # Duration / Live countdown
        initial_time = f"00:00 / {format_time(self.total_dur)}" if self.is_playing else format_time(self.total_dur)
        self.lbl_time_compact = ctk.CTkLabel(
            right_box,
            text=initial_time,
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold" if self.is_playing else "normal"),
            text_color="#89B4FA" if self.is_playing else "#A6ADC8",
            width=65,
            anchor="e"
        )
        self.lbl_time_compact.pack(side="right", padx=(6, 6))

        # Path / Directory text (like the user's media player recent files screenshot)
        dir_name = os.path.dirname(self.item.file_path).replace("/", "\\")
        if len(dir_name) > 42:
            disp_path = dir_name[:16] + "..." + dir_name[-20:]
        else:
            disp_path = dir_name

        self.lbl_path = ctk.CTkLabel(
            right_box,
            text=disp_path,
            font=ctk.CTkFont(size=10),
            text_color="#6C7086",
            anchor="e"
        )
        self.lbl_path.pack(side="right", padx=(0, 8))
        self.lbl_path.bind("<Button-1>", lambda e: self._handle_play_click())

        # Hover effects
        self.bind("<Enter>", lambda e: self._on_compact_hover(True))
        self.bind("<Leave>", lambda e: self._on_compact_hover(False))
        inner.bind("<Enter>", lambda e: self._on_compact_hover(True))
        inner.bind("<Leave>", lambda e: self._on_compact_hover(False))

    def _on_compact_hover(self, is_hover: bool):
        if self.compact and not self.is_playing:
            self.configure(fg_color="#212234" if is_hover else "#181825")

    # =========================================================================
    # DETAILED MODE (Full live seekbar, volume slider, loop, hotkey binder)
    # =========================================================================

    def _build_detailed_ui(self):
        self.configure(fg_color="#24273A", border_width=0, corner_radius=10)

        # Color accent strip on top
        self.accent = ctk.CTkFrame(self, height=4, fg_color=self.item.color, corner_radius=2)
        self.accent.pack(fill="x", padx=4, pady=(4, 0))

        # Main inner container
        inner = ctk.CTkFrame(self, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=12, pady=10)

        # Header: Sound Title & Delete Button
        header = ctk.CTkFrame(inner, fg_color="transparent")
        header.pack(fill="x", pady=(0, 4))

        display_name = self.item.name if len(self.item.name) <= 22 else self.item.name[:20] + "..."
        self.title_label = ctk.CTkLabel(
            header,
            text=display_name,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#CAD3F5",
            anchor="w"
        )
        self.title_label.pack(side="left", fill="x", expand=True)

        self.del_btn = ctk.CTkButton(
            header,
            text="✕",
            width=22,
            height=22,
            fg_color="#363A4F",
            hover_color="#ED8796",
            text_color="#A5ADCB",
            corner_radius=6,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self.on_delete(self.item)
        )
        self.del_btn.pack(side="right")

        if self.on_move:
            self.move_btn = ctk.CTkButton(
                header,
                text="📁",
                width=24,
                height=22,
                fg_color="#363A4F",
                hover_color="#89B4FA",
                text_color="#A5ADCB",
                corner_radius=6,
                font=ctk.CTkFont(size=10),
                command=lambda: self.on_move(self.item)
            )
            self.move_btn.pack(side="right", padx=(0, 4))

        # Category badge (<20s Quick vs >=20s Long)
        badge_row = ctk.CTkFrame(inner, fg_color="transparent")
        badge_row.pack(fill="x", pady=(0, 6))

        if self.item.is_quick:
            cat_text = "⚡ QUICK (<20s)"
            cat_fg = "#18342B"
            cat_tc = "#A6E3A1"
        else:
            cat_text = "🎵 LONG (≥20s)"
            cat_fg = "#2B1D3A"
            cat_tc = "#CBA6F7"

        self.cat_badge = ctk.CTkLabel(
            badge_row,
            text=cat_text,
            font=ctk.CTkFont(size=9, weight="bold"),
            fg_color=cat_fg,
            text_color=cat_tc,
            corner_radius=6,
            padx=6,
            pady=1
        )
        self.cat_badge.pack(side="left")

        # Big Play / Stop Button
        self.play_btn = ctk.CTkButton(
            inner,
            text="▶  PLAY",
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=self.item.color,
            hover_color="#4F46E5",
            height=34,
            corner_radius=8,
            command=self._handle_play_click
        )
        self.play_btn.pack(fill="x", pady=(0, 8))

        # Controls row: Hotkey & Loop
        ctrl_row = ctk.CTkFrame(inner, fg_color="transparent")
        ctrl_row.pack(fill="x", pady=(0, 8))

        hk_text = f"[{self.item.hotkey}]" if self.item.hotkey else "[+ Key]"
        self.hk_btn = ctk.CTkButton(
            ctrl_row,
            text=hk_text,
            width=75,
            height=24,
            fg_color="#363A4F",
            hover_color="#5B6078",
            text_color="#8AADF4",
            font=ctk.CTkFont(size=10, weight="bold"),
            corner_radius=6,
            command=self._handle_hotkey_click
        )
        self.hk_btn.pack(side="left", padx=(0, 6))

        self.hk_clear_btn = ctk.CTkButton(
            ctrl_row,
            text="CLR",
            width=32,
            height=24,
            fg_color="#363A4F",
            hover_color="#ED8796",
            text_color="#A5ADCB",
            font=ctk.CTkFont(size=9),
            corner_radius=6,
            command=self._handle_clear_hotkey
        )
        self.hk_clear_btn.pack(side="left")

        self.loop_var = ctk.BooleanVar(value=self.item.loop)
        self.loop_cb = ctk.CTkCheckBox(
            ctrl_row,
            text="Loop",
            variable=self.loop_var,
            font=ctk.CTkFont(size=10),
            checkbox_width=15,
            checkbox_height=15,
            border_width=2,
            command=self._handle_loop_toggle
        )
        self.loop_cb.pack(side="right")

        # LIVE MUSIC LENGTH TRACKING & SEEKBAR
        seek_box = ctk.CTkFrame(inner, fg_color="#1E1E2E", corner_radius=8)
        seek_box.pack(fill="x", pady=(0, 8), padx=1, ipady=4)

        time_row = ctk.CTkFrame(seek_box, fg_color="transparent")
        time_row.pack(fill="x", padx=8, pady=(2, 2))

        self.lbl_elapsed = ctk.CTkLabel(
            time_row,
            text="00:00",
            font=ctk.CTkFont(family="Consolas", size=10, weight="bold"),
            text_color="#89B4FA"
        )
        self.lbl_elapsed.pack(side="left")

        self.lbl_remaining = ctk.CTkLabel(
            time_row,
            text=f"-{format_time(self.total_dur)}",
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color="#F38BA8"
        )
        self.lbl_remaining.pack(side="left", fill="x", expand=True)

        self.lbl_total = ctk.CTkLabel(
            time_row,
            text=format_time(self.total_dur),
            font=ctk.CTkFont(family="Consolas", size=10),
            text_color="#A6ADC8"
        )
        self.lbl_total.pack(side="right")

        num_steps = max(20, int(self.total_dur * 10))
        self.seek_slider = ctk.CTkSlider(
            seek_box,
            from_=0.0,
            to=self.total_dur,
            number_of_steps=num_steps,
            height=14,
            progress_color=self.item.color,
            button_color="#CDD6F4",
            button_hover_color="#89B4FA",
            command=self._on_seek_drag
        )
        self.seek_slider.set(0.0)
        self.seek_slider.pack(fill="x", padx=8, pady=(0, 2))

        self.seek_slider.bind("<Button-1>", self._on_seek_press)
        self.seek_slider.bind("<ButtonRelease-1>", self._on_seek_release)

        # VOLUME TRACKING ROW
        vol_row = ctk.CTkFrame(inner, fg_color="transparent")
        vol_row.pack(fill="x", pady=(0, 2))

        vol_lbl = ctk.CTkLabel(vol_row, text="Vol:", font=ctk.CTkFont(size=10), text_color="#8087A2")
        vol_lbl.pack(side="left", padx=(0, 4))

        self.vol_slider = ctk.CTkSlider(
            vol_row,
            from_=0.0,
            to=1.5,
            number_of_steps=30,
            height=14,
            progress_color=self.item.color,
            command=self._handle_volume_change
        )
        self.vol_slider.set(self.item.volume)
        self.vol_slider.pack(side="left", fill="x", expand=True)

        self.vol_val_lbl = ctk.CTkLabel(
            vol_row,
            text=f"{int(self.item.volume * 100)}%",
            font=ctk.CTkFont(size=10),
            text_color="#CAD3F5",
            width=34
        )
        self.vol_val_lbl.pack(side="right", padx=(4, 0))

    # --- Live Tracking Updates ---

    def update_live_progress(self, current_sec: float, total_sec: float, rem_sec: float, is_playing: bool):
        """Called by the main GUI update loop to refresh elapsed time, remaining countdown, and seekbar position."""
        if is_playing != self.is_playing:
            self.set_playing(is_playing)

        if self.compact:
            if hasattr(self, 'lbl_time_compact'):
                if is_playing:
                    self.lbl_time_compact.configure(text=f"{format_time(current_sec)} / {format_time(total_sec)}")
                else:
                    self.lbl_time_compact.configure(text=format_time(total_sec))
        else:
            if not self.is_seeking:
                if hasattr(self, 'lbl_elapsed'):
                    self.lbl_elapsed.configure(text=format_time(current_sec))
                if hasattr(self, 'lbl_remaining'):
                    self.lbl_remaining.configure(text=f"-{format_time(rem_sec)}")
                if hasattr(self, 'seek_slider'):
                    self.seek_slider.set(current_sec)

    def _on_seek_press(self, event=None):
        self.is_seeking = True

    def _on_seek_drag(self, val: float):
        rem = max(0.0, self.total_dur - val)
        if hasattr(self, 'lbl_elapsed'):
            self.lbl_elapsed.configure(text=format_time(val))
        if hasattr(self, 'lbl_remaining'):
            self.lbl_remaining.configure(text=f"-{format_time(rem)}")

    def _on_seek_release(self, event=None):
        if hasattr(self, 'seek_slider'):
            target_val = self.seek_slider.get()
            self.is_seeking = False
            self.on_seek(self.item, target_val)

    # --- Button & Control Handlers ---

    def _handle_play_click(self):
        if self.is_playing:
            self.on_stop(self.item)
            self.set_playing(False)
        else:
            self.on_play(self.item)

    def _handle_hotkey_click(self):
        if self.is_binding:
            return
        self.is_binding = True
        self.hk_btn.configure(text="[...]" if self.compact else "[Press Key...]", fg_color="#F5A97F", text_color="#181825")

        def on_recorded(combo: str):
            self.is_binding = False
            self.item.hotkey = combo
            self.after(0, lambda: self._update_hotkey_ui(combo))

        self.on_bind_hotkey(self.item, on_recorded)

    def _update_hotkey_ui(self, combo: str):
        if hasattr(self, 'hk_btn'):
            if self.compact:
                self.hk_btn.configure(
                    text=f"[{combo}]" if combo else "[+Key]",
                    fg_color="#313244",
                    text_color="#8AADF4" if combo else "#585B70"
                )
            else:
                self.hk_btn.configure(
                    text=f"[{combo}]" if combo else "[+ Key]",
                    fg_color="#363A4F",
                    text_color="#8AADF4"
                )

    def _handle_clear_hotkey(self):
        self.item.hotkey = ""
        self._update_hotkey_ui("")
        self.on_clear_hotkey(self.item)

    def _handle_volume_change(self, val: float):
        self.item.volume = round(val, 2)
        if hasattr(self, 'vol_val_lbl'):
            self.vol_val_lbl.configure(text=f"{int(val * 100)}%")
        self.on_volume_change(self.item, self.item.volume)

    def _handle_loop_toggle(self):
        if hasattr(self, 'loop_var'):
            self.item.loop = self.loop_var.get()
            self.on_toggle_loop(self.item, self.item.loop)

    def set_playing(self, playing: bool):
        self.is_playing = playing
        if self.compact:
            if playing:
                self.configure(border_color="#A6E3A1", fg_color="#1E2B38")
                if hasattr(self, 'play_btn'):
                    self.play_btn.configure(text="⏹", fg_color="#ED8796", hover_color="#D20F39", text_color="#11111B")
                if hasattr(self, 'title_label'):
                    self.title_label.configure(text_color="#A6E3A1")
                if hasattr(self, 'lbl_time_compact'):
                    self.lbl_time_compact.configure(text_color="#A6E3A1")
            else:
                self.configure(border_color="#2A2B3D", fg_color="#181825")
                if hasattr(self, 'play_btn'):
                    self.play_btn.configure(text="▶", fg_color="#313244", hover_color="#45475A", text_color=self.item.color)
                if hasattr(self, 'title_label'):
                    self.title_label.configure(text_color="#CAD3F5")
                if hasattr(self, 'lbl_time_compact'):
                    self.lbl_time_compact.configure(text=format_time(self.total_dur), text_color="#A6ADC8")
        else:
            if playing:
                self.play_btn.configure(text="⏹  STOP", fg_color="#ED8796", hover_color="#D20F39")
            else:
                self.play_btn.configure(text="▶  PLAY", fg_color=self.item.color, hover_color="#4F46E5")
