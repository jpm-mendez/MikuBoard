import threading
from typing import Dict, Callable, Optional, Set, Tuple
from pynput import keyboard
from pynput.keyboard import Key, KeyCode

class HotkeyManager:
    """
    Global low-level keyboard listener that intercepts hotkeys across all applications
    (even when minimized or playing full-screen games).
    """
    def __init__(self):
        self.callbacks: Dict[str, Callable[[], None]] = {}
        self.pressed_modifiers: Set[str] = set()
        self.recording_callback: Optional[Callable[[str], None]] = None
        self.listener: Optional[keyboard.Listener] = None
        self.lock = threading.Lock()
        self.is_running = False

    def _normalize_key(self, key) -> Tuple[bool, str, str]:
        is_mod = False
        mod_name = ""
        key_str = ""

        if key in (Key.ctrl, Key.ctrl_l, Key.ctrl_r):
            return True, "CTRL", "CTRL"
        elif key in (Key.alt, Key.alt_l, Key.alt_r, Key.alt_gr):
            return True, "ALT", "ALT"
        elif key in (Key.shift, Key.shift_l, Key.shift_r):
            return True, "SHIFT", "SHIFT"
        elif key in (Key.cmd, Key.cmd_l, Key.cmd_r):
            return True, "WIN", "WIN"

        if hasattr(key, 'name') and key.name:
            key_str = key.name.upper()
        elif isinstance(key, KeyCode):
            if key.char and key.char.isprintable():
                key_str = key.char.upper()
            elif hasattr(key, 'vk') and key.vk is not None:
                # Standard Windows Numpad VKs (96 - 105)
                if 96 <= key.vk <= 105:
                    key_str = f"NUM_{key.vk - 96}"
                elif key.vk == 110:
                    key_str = "NUM_DEC"
                elif key.vk == 106:
                    key_str = "NUM_MUL"
                elif key.vk == 107:
                    key_str = "NUM_ADD"
                elif key.vk == 109:
                    key_str = "NUM_SUB"
                elif key.vk == 111:
                    key_str = "NUM_DIV"
                else:
                    key_str = f"KEY_{key.vk}"
        else:
            key_str = str(key).upper()

        return False, "", key_str

    def _build_combo_string(self, key_str: str) -> str:
        parts = []
        for mod in ("CTRL", "ALT", "SHIFT", "WIN"):
            if mod in self.pressed_modifiers:
                parts.append(mod)
        if key_str and key_str not in parts:
            parts.append(key_str)
        return "+".join(parts)

    def _on_press(self, key):
        is_mod, mod_name, key_str = self._normalize_key(key)

        with self.lock:
            if is_mod:
                self.pressed_modifiers.add(mod_name)
                return

            combo = self._build_combo_string(key_str)

            # If currently recording a new hotkey for a sound
            if self.recording_callback is not None:
                cb = self.recording_callback
                self.recording_callback = None
                threading.Thread(target=cb, args=(combo,), daemon=True).start()
                return

            # Normal hotkey dispatch
            if combo in self.callbacks:
                cb = self.callbacks[combo]
                threading.Thread(target=cb, daemon=True).start()

    def _on_release(self, key):
        is_mod, mod_name, _ = self._normalize_key(key)
        with self.lock:
            if is_mod and mod_name in self.pressed_modifiers:
                self.pressed_modifiers.remove(mod_name)

    def register(self, hotkey_str: str, callback: Callable[[], None]):
        """Registers a callback for a hotkey combination (e.g. 'F1', 'CTRL+NUM_1')."""
        norm = hotkey_str.upper().strip()
        if not norm:
            return
        with self.lock:
            self.callbacks[norm] = callback

    def unregister(self, hotkey_str: str):
        norm = hotkey_str.upper().strip()
        with self.lock:
            self.callbacks.pop(norm, None)

    def clear_all(self):
        with self.lock:
            self.callbacks.clear()
            self.recording_callback = None

    def start_recording(self, callback: Callable[[str], None]):
        """Enters recording mode: the next pressed key combo is sent to callback."""
        with self.lock:
            self.recording_callback = callback

    def cancel_recording(self):
        with self.lock:
            self.recording_callback = None

    def start(self):
        if not self.is_running:
            self.listener = keyboard.Listener(
                on_press=self._on_press,
                on_release=self._on_release
            )
            self.listener.daemon = True
            self.listener.start()
            self.is_running = True

    def stop(self):
        if self.is_running and self.listener:
            self.listener.stop()
            self.listener = None
            self.is_running = False
