import os
import numpy as np
import soundfile as sf

def generate_sample_sounds(output_dir: str):
    """Generates built-in sound effects for immediate testing and fun."""
    os.makedirs(output_dir, exist_ok=True)
    sr = 44100

    samples = {
        "airhorn.wav": _gen_airhorn(sr),
        "chime.wav": _gen_chime(sr),
        "laser.wav": _gen_laser(sr),
        "boing.wav": _gen_boing(sr),
        "bass_drop.wav": _gen_bass_drop(sr),
        "victory.wav": _gen_victory(sr),
        "buzzer.wav": _gen_buzzer(sr),
        "quack.wav": _gen_quack(sr),
    }

    created_paths = {}
    for filename, audio in samples.items():
        filepath = os.path.join(output_dir, filename)
        if not os.path.exists(filepath):
            sf.write(filepath, audio, sr)
        created_paths[filename] = filepath

    return created_paths

def _gen_chime(sr):
    t = np.linspace(0, 1.2, int(sr * 1.2), endpoint=False)
    env = np.exp(-4 * t)
    s = (0.5 * np.sin(2 * np.pi * 1046.5 * t) + 0.3 * np.sin(2 * np.pi * 2093 * t)) * env
    return np.column_stack((s, s)).astype(np.float32)

def _gen_laser(sr):
    t = np.linspace(0, 0.35, int(sr * 0.35), endpoint=False)
    freq = 1500 * np.exp(-12 * t) + 150
    s = 0.5 * np.sin(2 * np.pi * freq * t) * np.exp(-4 * t)
    return np.column_stack((s, s)).astype(np.float32)

def _gen_airhorn(sr):
    t = np.linspace(0, 0.65, int(sr * 0.65), endpoint=False)
    attack = np.minimum(1.0, t * 35)
    decay = np.exp(-1.4 * t)
    env = attack * decay
    # Harmonic stadium fanfare chord
    horn = (0.35 * np.sin(2 * np.pi * 349.23 * t) +
            0.28 * np.sin(2 * np.pi * 440.00 * t) +
            0.28 * np.sin(2 * np.pi * 523.25 * t) +
            0.15 * np.sin(2 * np.pi * 698.46 * t) +
            0.10 * np.sin(2 * np.pi * 880.00 * t))
    horn = np.clip(horn * 1.6, -0.85, 0.85) * env
    return np.column_stack((horn, horn)).astype(np.float32)

def _gen_boing(sr):
    t = np.linspace(0, 0.75, int(sr * 0.75), endpoint=False)
    env = np.exp(-3.5 * t)
    mod = 220 + 380 * t + 70 * np.sin(2 * np.pi * 16 * t)
    s = 0.5 * np.sin(2 * np.pi * mod * t) * env
    return np.column_stack((s, s)).astype(np.float32)

def _gen_bass_drop(sr):
    t = np.linspace(0, 1.1, int(sr * 1.1), endpoint=False)
    env = np.exp(-3.2 * t)
    freq = 130 * np.exp(-5.5 * t) + 38
    s = 0.7 * np.sin(2 * np.pi * freq * t) * env
    return np.column_stack((s, s)).astype(np.float32)

def _gen_victory(sr):
    notes = [523.25, 659.25, 783.99, 1046.50] # C5, E5, G5, C6
    fanfare = []
    for n in notes:
        t_n = np.linspace(0, 0.16, int(sr * 0.16), endpoint=False)
        env_n = np.exp(-4.5 * t_n)
        s = 0.4 * np.sin(2 * np.pi * n * t_n) * env_n
        fanfare.append(s)
    fanfare_arr = np.concatenate(fanfare)
    return np.column_stack((fanfare_arr, fanfare_arr)).astype(np.float32)

def _gen_buzzer(sr):
    t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False)
    env = np.minimum(1.0, t * 50) * np.exp(-2.0 * t)
    # Harsh low square/sawtooth wave
    buzz = 0.4 * np.sign(np.sin(2 * np.pi * 120 * t)) + 0.2 * np.sin(2 * np.pi * 240 * t)
    s = buzz * env
    return np.column_stack((s, s)).astype(np.float32)

def _gen_quack(sr):
    t = np.linspace(0, 0.45, int(sr * 0.45), endpoint=False)
    env = np.sin(np.pi * np.clip(t / 0.45, 0, 1))
    f = 450 + 200 * np.sin(2 * np.pi * 25 * t)
    s = 0.45 * np.sin(2 * np.pi * f * t) * env
    return np.column_stack((s, s)).astype(np.float32)
