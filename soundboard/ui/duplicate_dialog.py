import os
import tkinter as tk
import customtkinter as ctk
from typing import Optional, Callable
from soundboard.sound_manager import SoundItem

class DuplicateSoundDialog(ctk.CTkToplevel):
    """
    Modal warning dialog shown when the user selects an audio file that is
    already registered in the soundboard.
    Supports both single-file and batch multi-selection import.
    """
    def __init__(
        self,
        parent,
        new_file_path: str,
        existing_item: SoundItem,
        target_tab: str,
        target_folder: str,
        target_section: str,
        on_action: Optional[Callable[[str, bool], None]] = None,
        reason: str = "This audio file is already registered in your soundboard.",
        is_batch: bool = False,
        remaining_duplicates_count: int = 0
    ):
        super().__init__(parent)
        self.title("Duplicate Audio File Warning")
        h = 510 if is_batch and remaining_duplicates_count > 0 else 460
        self.geometry(f"560x{h}")
        self.minsize(520, 430)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.new_file_path = new_file_path
        self.existing_item = existing_item
        self.target_tab = target_tab
        self.target_folder = target_folder
        self.target_section = target_section
        self.on_action = on_action
        self.reason = reason
        self.is_batch = is_batch
        self.remaining_duplicates_count = remaining_duplicates_count

        self.choice: str = "cancel_all" if is_batch else "cancel"
        self.apply_to_all: bool = False
        self.apply_all_var = ctk.BooleanVar(value=False)

        self.configure(fg_color="#181825")
        self._build_ui()

        # Center on parent window
        self.update_idletasks()
        try:
            px = parent.winfo_rootx() + (parent.winfo_width() // 2) - 280
            py = parent.winfo_rooty() + (parent.winfo_height() // 2) - (h // 2)
            self.geometry(f"+{max(0, px)}+{max(0, py)}")
        except Exception:
            pass

        self.protocol("WM_DELETE_WINDOW", lambda: self._choose("cancel_all" if self.is_batch else "cancel"))

    def _build_ui(self):
        # 1. Warning Banner
        banner = ctk.CTkFrame(self, fg_color="#36252C", border_width=1, border_color="#F38BA8", corner_radius=8)
        banner.pack(fill="x", padx=16, pady=(16, 10))

        b_title = ctk.CTkLabel(
            banner,
            text="⚠️ DUPLICATE FILE DETECTED",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color="#F38BA8"
        )
        b_title.pack(anchor="w", padx=14, pady=(10, 2))

        b_sub = ctk.CTkLabel(
            banner,
            text=self.reason,
            font=ctk.CTkFont(size=11),
            text_color="#CDD6F4"
        )
        b_sub.pack(anchor="w", padx=14, pady=(0, 10))

        # 2. Details Card
        card = ctk.CTkFrame(self, fg_color="#1E1E2E", corner_radius=8)
        card.pack(fill="both", expand=True, padx=16, pady=(0, 10))

        file_name = os.path.basename(self.new_file_path)

        # File Selected
        f_row = ctk.CTkFrame(card, fg_color="transparent")
        f_row.pack(fill="x", padx=14, pady=(10, 4))
        ctk.CTkLabel(f_row, text="Selected File:", font=ctk.CTkFont(size=11, weight="bold"), text_color="#A6ADC8", width=120, anchor="w").pack(side="left")
        ctk.CTkLabel(f_row, text=file_name, font=ctk.CTkFont(size=11, weight="bold"), text_color="#89B4FA", anchor="w").pack(side="left", fill="x", expand=True)

        # File Path
        p_row = ctk.CTkFrame(card, fg_color="transparent")
        p_row.pack(fill="x", padx=14, pady=(0, 8))
        ctk.CTkLabel(p_row, text="Path:", font=ctk.CTkFont(size=10), text_color="#6C7086", width=120, anchor="w").pack(side="left")
        disp_path = self.new_file_path if len(self.new_file_path) <= 52 else "..." + self.new_file_path[-48:]
        ctk.CTkLabel(p_row, text=disp_path, font=ctk.CTkFont(size=10), text_color="#A6ADC8", anchor="w").pack(side="left", fill="x", expand=True)

        # Divider
        div1 = ctk.CTkFrame(card, fg_color="#313244", height=1)
        div1.pack(fill="x", padx=14, pady=4)

        # Existing Sound Entry
        e_row = ctk.CTkFrame(card, fg_color="transparent")
        e_row.pack(fill="x", padx=14, pady=(6, 2))
        ctk.CTkLabel(e_row, text="Existing Clip:", font=ctk.CTkFont(size=11, weight="bold"), text_color="#A6ADC8", width=120, anchor="w").pack(side="left")
        ctk.CTkLabel(e_row, text=f"\"{self.existing_item.name}\"", font=ctk.CTkFont(size=11, weight="bold"), text_color="#F9E2AF", anchor="w").pack(side="left", fill="x", expand=True)

        e_loc = ctk.CTkFrame(card, fg_color="transparent")
        e_loc.pack(fill="x", padx=14, pady=(0, 6))
        ctk.CTkLabel(e_loc, text="Current Place:", font=ctk.CTkFont(size=10), text_color="#6C7086", width=120, anchor="w").pack(side="left")
        loc_str = f"Tab: [{self.existing_item.tab}]  ►  Folder: [{self.existing_item.folder}]  ►  Section: [{self.existing_item.section}]"
        ctk.CTkLabel(e_loc, text=loc_str, font=ctk.CTkFont(size=10), text_color="#CDD6F4", anchor="w").pack(side="left", fill="x", expand=True)

        # Divider
        div2 = ctk.CTkFrame(card, fg_color="#313244", height=1)
        div2.pack(fill="x", padx=14, pady=4)

        # Target Destination
        t_loc = ctk.CTkFrame(card, fg_color="transparent")
        t_loc.pack(fill="x", padx=14, pady=(6, 10))
        ctk.CTkLabel(t_loc, text="Target Place:", font=ctk.CTkFont(size=11, weight="bold"), text_color="#A6ADC8", width=120, anchor="w").pack(side="left")
        tgt_str = f"Tab: [{self.target_tab}]  ►  Folder: [{self.target_folder}]  ►  Section: [{self.target_section}]"
        ctk.CTkLabel(t_loc, text=tgt_str, font=ctk.CTkFont(size=11, weight="bold"), text_color="#A6E3A1", anchor="w").pack(side="left", fill="x", expand=True)

        # 3. Decision Prompt
        prompt_lbl = ctk.CTkLabel(
            self,
            text="Choose how you want to handle this duplicate:",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#BAC2DE"
        )
        prompt_lbl.pack(anchor="w", padx=20, pady=(0, 6))

        # Checkbox for batch multi-file import
        if self.is_batch and self.remaining_duplicates_count > 0:
            chk_frame = ctk.CTkFrame(self, fg_color="transparent")
            chk_frame.pack(fill="x", padx=18, pady=(0, 8))
            chk = ctk.CTkCheckBox(
                chk_frame,
                text=f"Apply this choice to remaining duplicates in batch ({self.remaining_duplicates_count} more)",
                variable=self.apply_all_var,
                font=ctk.CTkFont(size=11),
                text_color="#89B4FA",
                checkbox_height=18,
                checkbox_width=18
            )
            chk.pack(side="left")

        # 4. Action Buttons Box
        btn_box = ctk.CTkFrame(self, fg_color="transparent")
        btn_box.pack(fill="x", padx=16, pady=(0, 16))

        if self.is_batch:
            # Cancel All Button
            cancel_all_btn = ctk.CTkButton(
                btn_box,
                text="✕ Cancel All",
                width=88,
                height=34,
                fg_color="#313244",
                hover_color="#ED8796",
                text_color="#CDD6F4",
                font=ctk.CTkFont(size=11),
                command=lambda: self._choose("cancel_all")
            )
            cancel_all_btn.pack(side="right", padx=(6, 0))

            # Skip Single File Button
            skip_btn = ctk.CTkButton(
                btn_box,
                text="⏭ Skip",
                width=72,
                height=34,
                fg_color="#313244",
                hover_color="#45475A",
                text_color="#CDD6F4",
                font=ctk.CTkFont(size=11),
                command=lambda: self._choose("skip")
            )
            skip_btn.pack(side="right", padx=(6, 0))
        else:
            # Single-file Cancel Button
            cancel_btn = ctk.CTkButton(
                btn_box,
                text="✕ Cancel",
                width=85,
                height=34,
                fg_color="#313244",
                hover_color="#45475A",
                text_color="#CDD6F4",
                font=ctk.CTkFont(size=11),
                command=lambda: self._choose("cancel")
            )
            cancel_btn.pack(side="right", padx=(8, 0))

        # Keep Both (Add Duplicate) Button
        keep_btn = ctk.CTkButton(
            btn_box,
            text="➕ Keep Both",
            width=135,
            height=34,
            fg_color="#A6E3A1",
            hover_color="#94E2D5",
            text_color="#11111B",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._choose("duplicate")
        )
        keep_btn.pack(side="right", padx=(6, 0))

        # Replace Existing Button
        replace_btn = ctk.CTkButton(
            btn_box,
            text="🔄 Replace Existing",
            width=140,
            height=34,
            fg_color="#F9E2AF",
            hover_color="#F5C2E7",
            text_color="#11111B",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._choose("replace")
        )
        replace_btn.pack(side="right")

    def _choose(self, action: str):
        self.choice = action
        self.apply_to_all = bool(self.apply_all_var.get())
        if self.on_action:
            try:
                self.on_action(action, self.apply_to_all)
            except TypeError:
                self.on_action(action)
        self.destroy()
