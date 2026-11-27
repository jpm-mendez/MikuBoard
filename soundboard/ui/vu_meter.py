import tkinter as tk
import customtkinter as ctk

class VUMeter(ctk.CTkFrame):
    """Real-time LED-style audio level meter with peak hold and decay."""
    def __init__(self, master, label: str = "Level", width: int = 180, height: int = 16, **kwargs):
        super().__init__(master, **kwargs)
        self.width = width
        self.height = height
        self.current_level = 0.0
        self.peak_level = 0.0
        self.decay_rate = 0.05

        # Label above or beside
        self.label_widget = ctk.CTkLabel(self, text=label, font=ctk.CTkFont(size=11, weight="bold"), text_color="#94A3B8")
        self.label_widget.pack(side="left", padx=(4, 8))

        # Canvas for LED segments
        self.canvas = tk.Canvas(
            self,
            width=self.width,
            height=self.height,
            bg="#181825",
            highlightthickness=1,
            highlightbackground="#313244",
            bd=0
        )
        self.canvas.pack(side="left", padx=2, pady=2)

        self.num_segments = 16
        self.segment_padding = 2
        self.segment_width = (self.width - (self.num_segments + 1) * self.segment_padding) / self.num_segments
        self.rects = []

        self._init_segments()

    def _init_segments(self):
        self.canvas.delete("all")
        self.rects.clear()

        for i in range(self.num_segments):
            x0 = self.segment_padding + i * (self.segment_width + self.segment_padding)
            x1 = x0 + self.segment_width
            y0 = self.segment_padding
            y1 = self.height - self.segment_padding

            # Colors from green (low) to yellow (mid) to red (high)
            pct = i / (self.num_segments - 1)
            if pct < 0.6:
                on_color = "#10B981"  # Emerald Green
                off_color = "#064E3B"
            elif pct < 0.85:
                on_color = "#F59E0B"  # Amber Yellow
                off_color = "#78350F"
            else:
                on_color = "#EF4444"  # Coral Red
                off_color = "#7F1D1D"

            rect_id = self.canvas.create_rectangle(x0, y0, x1, y1, fill=off_color, outline="")
            self.rects.append((rect_id, on_color, off_color))

    def update_level(self, level: float):
        """Updates level between 0.0 and 1.0 with smooth falloff."""
        # Fast attack, smooth decay
        if level > self.current_level:
            self.current_level = level
        else:
            self.current_level = max(0.0, self.current_level - self.decay_rate)

        active_count = int(round(self.current_level * self.num_segments))
        for i, (rect_id, on_color, off_color) in enumerate(self.rects):
            color = on_color if i < active_count else off_color
            self.canvas.itemconfig(rect_id, fill=color)
