#!/usr/bin/env python3
"""
MikuBoard - Voice Changer & Soundboard Studio for Discord, Voice Chat, and Gaming.
Routes microphone audio (with optional Hatsune Miku RVC) + soundboard clips
into a virtual audio device with headphone monitoring.
"""
import sys
import os

# Ensure project root is in sys.path when launched from source
if not getattr(sys, "frozen", False):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from soundboard.ui.main_window import MainWindow

def main():
    try:
        app = MainWindow()
        app.mainloop()
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as e:
        import traceback
        traceback.print_exc()
        if getattr(sys, "frozen", False):
            try:
                import tkinter.messagebox as mb
                mb.showerror("MikuBoard Error", f"MikuBoard encountered a startup error:\n\n{e}")
            except Exception:
                pass
        sys.exit(1)

if __name__ == "__main__":
    main()
