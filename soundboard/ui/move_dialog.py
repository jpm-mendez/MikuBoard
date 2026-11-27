import tkinter as tk
import customtkinter as ctk
from typing import Dict, List, Callable
from soundboard.sound_manager import SoundItem

class MoveSoundDialog(ctk.CTkToplevel):
    """
    Modal dialog allowing users to move a sound between Profiles (Tabs),
    Folders (Outer Boundaries), and Sections (Inner Sub-boundaries).
    """
    def __init__(
        self,
        parent,
        sound_item: SoundItem,
        tabs_config: Dict[str, Dict[str, List[str]]],
        current_tab: str,
        on_move_callback: Callable[[SoundItem, str, str, str], None]
    ):
        super().__init__(parent)

        self.title("Move Sound Clip")
        self.geometry("460x420")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.item = sound_item
        self.tabs_config = tabs_config
        self.on_move_callback = on_move_callback

        self.selected_tab = ctk.StringVar(value=sound_item.tab or current_tab)
        self.selected_folder = ctk.StringVar(value=sound_item.folder or "Main")
        self.selected_section = ctk.StringVar(value=sound_item.section or "Main")

        self.configure(fg_color="#181825")
        self._build_ui()

        # Center on parent window
        self.update_idletasks()
        try:
            px = parent.winfo_rootx() + (parent.winfo_width() // 2) - 230
            py = parent.winfo_rooty() + (parent.winfo_height() // 2) - 210
            self.geometry(f"+{max(0, px)}+{max(0, py)}")
        except Exception:
            pass

    def _build_ui(self):
        # Header banner
        hdr = ctk.CTkFrame(self, fg_color="#1E1E2E", corner_radius=8)
        hdr.pack(fill="x", padx=16, pady=(16, 12))

        title = ctk.CTkLabel(
            hdr,
            text="📁 Move Sound to Boundary",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color="#89B4FA"
        )
        title.pack(anchor="w", padx=12, pady=(10, 2))

        name_lbl = ctk.CTkLabel(
            hdr,
            text=f"Clip: \"{self.item.name}\"",
            font=ctk.CTkFont(size=12, slant="italic"),
            text_color="#CDD6F4"
        )
        name_lbl.pack(anchor="w", padx=12, pady=(0, 4))

        curr_info = ctk.CTkLabel(
            hdr,
            text=f"Current: [{self.item.tab}]  ►  Folder: [{self.item.folder}]  ►  Section: [{self.item.section}]",
            font=ctk.CTkFont(size=10),
            text_color="#A6ADC8"
        )
        curr_info.pack(anchor="w", padx=12, pady=(0, 10))

        # Destination Form
        form = ctk.CTkFrame(self, fg_color="#1E1E2E", corner_radius=8)
        form.pack(fill="both", expand=True, padx=16, pady=(0, 14))

        # 1. Target Tab (Profile / Class)
        tab_row = ctk.CTkFrame(form, fg_color="transparent")
        tab_row.pack(fill="x", padx=14, pady=(12, 6))

        ctk.CTkLabel(
            tab_row,
            text="1. Destination Tab:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#CDD6F4",
            width=140,
            anchor="w"
        ).pack(side="left")

        tab_names = list(self.tabs_config.keys())
        if self.selected_tab.get() not in tab_names and tab_names:
            self.selected_tab.set(tab_names[0])

        self.tab_menu = ctk.CTkOptionMenu(
            tab_row,
            variable=self.selected_tab,
            values=tab_names,
            command=self._on_tab_changed,
            fg_color="#313244",
            button_color="#45475A",
            text_color="#CDD6F4",
            width=240
        )
        self.tab_menu.pack(side="left")

        # 2. Target Folder (Tier 2 Outer Boundary)
        f_row = ctk.CTkFrame(form, fg_color="transparent")
        f_row.pack(fill="x", padx=14, pady=6)

        ctk.CTkLabel(
            f_row,
            text="2. Destination Folder:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#89B4FA",
            width=140,
            anchor="w"
        ).pack(side="left")

        self.folder_combo = ctk.CTkComboBox(
            f_row,
            variable=self.selected_folder,
            values=self._get_folders_for_tab(self.selected_tab.get()),
            command=self._on_folder_changed,
            fg_color="#313244",
            border_color="#45475A",
            text_color="#CDD6F4",
            width=240
        )
        self.folder_combo.pack(side="left")

        # 3. Target Section (Tier 3 Inner Sub-boundary)
        s_row = ctk.CTkFrame(form, fg_color="transparent")
        s_row.pack(fill="x", padx=14, pady=6)

        ctk.CTkLabel(
            s_row,
            text="3. Destination Section:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#CBA6F7",
            width=140,
            anchor="w"
        ).pack(side="left")

        self.sec_combo = ctk.CTkComboBox(
            s_row,
            variable=self.selected_section,
            values=self._get_sections_for_folder(self.selected_tab.get(), self.selected_folder.get()),
            fg_color="#313244",
            border_color="#45475A",
            text_color="#CDD6F4",
            width=240
        )
        self.sec_combo.pack(side="left")

        note_lbl = ctk.CTkLabel(
            form,
            text="💡 Tip: You can select existing names or type brand new Folder/Section names directly into the boxes!",
            font=ctk.CTkFont(size=10, slant="italic"),
            text_color="#A6ADC8",
            wraplength=400,
            justify="left"
        )
        note_lbl.pack(anchor="w", padx=14, pady=(8, 12))

        # Action Buttons
        btn_box = ctk.CTkFrame(self, fg_color="transparent")
        btn_box.pack(fill="x", padx=16, pady=(0, 16))

        cancel_btn = ctk.CTkButton(
            btn_box,
            text="Cancel",
            width=100,
            height=32,
            fg_color="#313244",
            hover_color="#45475A",
            text_color="#CDD6F4",
            command=self.destroy
        )
        cancel_btn.pack(side="right", padx=(8, 0))

        confirm_btn = ctk.CTkButton(
            btn_box,
            text="Move Sound",
            width=120,
            height=32,
            fg_color="#89B4FA",
            hover_color="#74C7EC",
            text_color="#11111B",
            font=ctk.CTkFont(weight="bold"),
            command=self._confirm_move
        )
        confirm_btn.pack(side="right")

    def _get_folders_for_tab(self, tab: str) -> List[str]:
        folders_dict = self.tabs_config.get(tab, {})
        f_list = list(folders_dict.keys())
        return f_list if f_list else ["Main"]

    def _get_sections_for_folder(self, tab: str, folder: str) -> List[str]:
        folders_dict = self.tabs_config.get(tab, {})
        s_list = folders_dict.get(folder, ["Main"])
        return list(s_list) if s_list else ["Main"]

    def _on_tab_changed(self, new_tab: str):
        folders = self._get_folders_for_tab(new_tab)
        self.folder_combo.configure(values=folders)
        if folders:
            self.selected_folder.set(folders[0])
            self._on_folder_changed(folders[0])

    def _on_folder_changed(self, new_folder: str):
        sections = self._get_sections_for_folder(self.selected_tab.get(), new_folder)
        self.sec_combo.configure(values=sections)
        if sections:
            self.selected_section.set(sections[0])

    def _confirm_move(self):
        t = self.selected_tab.get().strip() or "General"
        f = self.selected_folder.get().strip() or "Main"
        s = self.selected_section.get().strip() or "Main"

        self.destroy()
        self.on_move_callback(self.item, t, f, s)
