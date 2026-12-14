"""
tunemusic Pro — Free Studio AI Engine (100% Open-Source / Zero Paid APIs)
1. Solfejo / Hum-to-Instrument: Extracts vocal/whistle melody (YIN F0 + onset tracking + scale snap),
   writes clean Standard MIDI (.mid), renders multi-sampled studio SoundFont via FluidSynth, and finishes
   with instrument-specific amp/EQ/reverb DSP in FFmpeg (48kHz stereo WAV).
2. Voz de Celular -> Microfone de Estúdio: Spectral denoise, de-room, U87-style presence/air EQ,
   de-esser, optical compression, and subtle studio ambience.
3. Auto-Mix por Canal & Masterização por Referência: Per-channel studio chains + real FFT Match-EQ
   against any reference song + LUFS loudness normalization & True-Peak limiting.
"""
import math
import os
import re
import struct
import subprocess
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import soundfile as sf
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from scipy import signal

router = APIRouter(prefix="/api/studio-ai", tags=["Studio AI"])

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs" / "studio_ai"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

def _resolve_ffmpeg() -> str:
    env_bin = os.getenv("FFMPEG_BIN", "").strip()
    if env_bin:
        return env_bin
    local_win = BASE_DIR / "desktop_app" / "node_modules" / "ffmpeg-static" / "ffmpeg.exe"
    if local_win.is_file():
        return str(local_win)
    return "ffmpeg"


FFMPEG_BIN = _resolve_ffmpeg()
FLUIDSYNTH_BIN = os.getenv("FLUIDSYNTH_BIN", "fluidsynth")

SOUNDFONT_CANDIDATES = [
    "/usr/share/sounds/sf2/FluidR3_GM.sf2",
    "/usr/share/soundfonts/FluidR3_GM.sf2",
    "/usr/share/sounds/sf2/default-GM.sf2",
    str(BASE_DIR / "data" / "FluidR3_GM.sf2"),
]

# General MIDI Program numbers (0-127) + studio finishing FFmpeg filter chains
INSTRUMENT_PRESETS: Dict[str, Dict] = {
    "sanfona": {
        "label": "Sanfona / Acordeon",
        "program": 21,  # Accordion
        "transpose": 0,
        "fx": "highpass=f=110,equalizer=f=900:t=q:w=1.2:g=2.5,equalizer=f=3200:t=q:w=1.4:g=3.0,acompressor=threshold=-16dB:ratio=3:attack=12:release=120,aecho=0.8:0.7:28|42:0.18|0.12,loudnorm=I=-14:TP=-1.2:LRA=9",
    },
    "guitarra_solo": {
        "label": "Guitarra Solo (Overdrive)",
        "program": 29,  # Overdriven Guitar
        "transpose": 0,
        "fx": "highpass=f=100,lowpass=f=6800,equalizer=f=1800:t=q:w=1.1:g=4.0,equalizer=f=3500:t=q:w=1.5:g=2.5,acompressor=threshold=-18dB:ratio=4:attack=8:release=90,aecho=0.8:0.75:45|90:0.22|0.14,loudnorm=I=-13:TP=-1.0:LRA=8",
    },
    "guitarra_limpa": {
        "label": "Guitarra Limpa (Pop / Worship)",
        "program": 27,  # Electric Guitar (clean)
        "transpose": 0,
        "fx": "highpass=f=110,equalizer=f=2800:t=q:w=1.2:g=3.0,acompressor=threshold=-18dB:ratio=3:attack=15:release=140,aecho=0.8:0.8:55|110:0.28|0.18,loudnorm=I=-14:TP=-1.2:LRA=10",
    },
    "violao_aco": {
        "label": "Violão Aço",
        "program": 25,  # Acoustic Guitar (steel)
        "transpose": 0,
        "fx": "highpass=f=95,equalizer=f=220:t=q:w=1.4:g=-2.0,equalizer=f=4500:t=q:w=1.2:g=3.2,acompressor=threshold=-16dB:ratio=2.8:attack=15:release=130,aecho=0.8:0.7:30|50:0.16|0.10,loudnorm=I=-14:TP=-1.2:LRA=10",
    },
    "violao_nylon": {
        "label": "Violão Nylon",
        "program": 24,  # Acoustic Guitar (nylon)
        "transpose": 0,
        "fx": "highpass=f=90,equalizer=f=3200:t=q:w=1.3:g=2.5,acompressor=threshold=-17dB:ratio=2.5:attack=18:release=150,aecho=0.8:0.72:32|54:0.18|0.10,loudnorm=I=-14:TP=-1.2:LRA=10",
    },
    "saxofone": {
        "label": "Saxofone Alto",
        "program": 65,  # Alto Sax
        "transpose": 0,
        "fx": "highpass=f=120,equalizer=f=1200:t=q:w=1.2:g=2.5,equalizer=f=4200:t=q:w=1.4:g=2.0,acompressor=threshold=-16dB:ratio=3.2:attack=12:release=120,aecho=0.8:0.78:40|75:0.24|0.15,loudnorm=I=-14:TP=-1.2:LRA=9",
    },
    "metais": {
        "label": "Metais / Trompete (Brass)",
        "program": 61,  # Brass Section
        "transpose": 0,
        "fx": "highpass=f=120,equalizer=f=2200:t=q:w=1.2:g=3.2,acompressor=threshold=-15dB:ratio=3.5:attack=10:release=100,aecho=0.8:0.7:35|65:0.20|0.12,loudnorm=I=-13:TP=-1.0:LRA=8",
    },
    "piano": {
        "label": "Piano de Cauda",
        "program": 0,  # Acoustic Grand Piano
        "transpose": 0,
        "fx": "highpass=f=60,equalizer=f=3800:t=q:w=1.3:g=2.2,acompressor=threshold=-18dB:ratio=2.5:attack=20:release=180,aecho=0.8:0.75:40|80:0.22|0.14,loudnorm=I=-14:TP=-1.2:LRA=11",
    },
    "violino": {
        "label": "Violino / Cordas Solo",
        "program": 40,  # Violin
        "transpose": 0,
        "fx": "highpass=f=160,equalizer=f=2600:t=q:w=1.4:g=2.0,acompressor=threshold=-17dB:ratio=2.5:attack=25:release=180,aecho=0.8:0.8:50|95:0.28|0.18,loudnorm=I=-14:TP=-1.2:LRA=10",
    },
    "baixo": {
        "label": "Baixo Elétrico",
        "program": 33,  # Electric Bass (finger)
        "transpose": -12,
        "fx": "highpass=f=38,lowpass=f=3200,equalizer=f=85:t=q:w=1.1:g=3.5,equalizer=f=700:t=q:w=1.3:g=2.0,acompressor=threshold=-16dB:ratio=4.0:attack=10:release=90,loudnorm=I=-14:TP=-1.2:LRA=8",
    },
    "synth_lead": {
        "label": "Synth Lead Moderno",
        "program": 81,  # Lead 2 (sawtooth)
        "transpose": 0,
        "fx": "highpass=f=110,equalizer=f=2400:t=q:w=1.2:g=2.5,acompressor=threshold=-16dB:ratio=3.0:attack=10:release=100,aecho=0.8:0.78:45|90:0.24|0.16,loudnorm=I=-14:TP=-1.2:LRA=9",
    },
}

NOTE_ROOTS = {
    "C": 0, "C#": 1, "DB": 1, "D": 2, "D#": 3, "EB": 3, "E": 4,
    "F": 5, "F#": 6, "GB": 6, "G": 7, "G#": 8, "AB": 8, "A": 9,
    "A#": 10, "BB": 10, "B": 11,
}
MAJOR_INTERVALS = {0, 2, 4, 5, 7, 9, 11}
MINOR_INTERVALS = {0, 2, 3, 5, 7, 8, 10}


def _find_soundfont() -> Optional[str]:
    for cand in SOUNDFONT_CANDIDATES:
        if os.path.isfile(cand):
            return cand
    return None


def _decode_to_mono_wav(src_path: Path, dst_path: Path, sr: int = 22050) -> None:
    cmd = [
        FFMPEG_BIN, "-y", "-i", str(src_path),
        "-vn", "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le",
        str(dst_path),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode != 0 or not dst_path.exists():
        raise RuntimeError(f"FFmpeg decode falhou: {res.stderr.decode('utf-8', errors='ignore')[:250]}")


def _yin_pitch_frame(frame: np.ndarray, sr: int, fmin: float = 75.0, fmax: float = 1150.0, thresh: float = 0.16) -> float:
    """Fast vectorized YIN pitch estimator for a single audio frame."""
    n = len(frame)
    tau_min = max(2, int(sr / fmax))
    tau_max = min(n // 2, int(sr / fmin))
    if tau_max <= tau_min:
        return 0.0

    # Autocorrelation via FFT for O(N log N) speed
    f_pad = np.zeros(2 * n, dtype=np.float64)
    f_pad[:n] = frame - np.mean(frame)
    spec = np.fft.rfft(f_pad)
    acf = np.fft.irfft(spec * np.conj(spec))[:tau_max + 1]
    sq = np.cumsum(f_pad[:n] ** 2)
    # Difference function d(tau)
    taus = np.arange(1, tau_max + 1)
    # Energy terms for exact YIN difference
    e0 = sq[n - 1 - taus]
    e1 = sq[n - 1] - sq[taus - 1]
    diff = np.maximum(0.0, e0 + e1 - 2.0 * acf[1:tau_max + 1])

    # Cumulative mean normalized difference (CMNDF)
    cum = np.cumsum(diff)
    cmndf = np.ones_like(diff)
    nz = cum > 1e-12
    cmndf[nz] = diff[nz] * taus[nz] / cum[nz]

    # Search for first local minimum below threshold
    sub = cmndf[tau_min - 1:]
    below = np.where(sub < thresh)[0]
    if len(below) > 0:
        idx = below[0]
        while idx + 1 < len(sub) and sub[idx + 1] < sub[idx]:
            idx += 1
        tau = tau_min + idx
    else:
        # Fallback: global minimum if still reasonably pitched
        idx = int(np.argmin(sub))
        if sub[idx] > 0.30:
            return 0.0
        tau = tau_min + idx

    # Parabolic interpolation around tau
    t_idx = tau - 1
    if 1 <= t_idx < len(cmndf) - 1:
        y0, y1, y2 = cmndf[t_idx - 1], cmndf[t_idx], cmndf[t_idx + 1]
        denom = (y0 - 2 * y1 + y2)
        if abs(denom) > 1e-12:
            tau = tau + 0.5 * (y0 - y2) / denom

    return float(sr / tau) if tau > 0 else 0.0


def _snap_midi_to_scale(midi_note: int, key_root: Optional[int], is_minor: bool) -> int:
    if key_root is None:
        return midi_note
    intervals = MINOR_INTERVALS if is_minor else MAJOR_INTERVALS
    pc = (midi_note - key_root) % 12
    if pc in intervals:
        return midi_note
    # Snap to nearest in-scale semitone
    for delta in (1, -1, 2, -2):
        if ((midi_note + delta) - key_root) % 12 in intervals:
            return midi_note + delta
    return midi_note


def extract_solfejo_notes(
    wav_path: Path,
    key_str: str = "free",
    transpose: int = 0,
) -> Tuple[List[Dict], float]:
    """Extracts clean musical notes [{midi, start, end, velocity}] from vocal hum/singing."""
    y, sr = sf.read(str(wav_path), dtype="float32")
    if y.ndim > 1:
        y = np.mean(y, axis=1)
    dur_sec = len(y) / float(sr)
    if dur_sec < 0.2:
        return [], dur_sec

    # Bandpass 75Hz - 3500Hz to isolate human voice/whistle fundamental
    sos = signal.butter(4, [75.0, min(3500.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
    y_filt = signal.sosfilt(sos, y)

    # Parse optional scale snap (e.g. "G", "Am", "C#m", "free")
    key_root = None
    is_minor = False
    k_clean = (key_str or "free").strip()
    if k_clean and k_clean.lower() not in ("free", "livre", "cromatico", "cromático", "auto"):
        is_minor = k_clean.endswith("m") or k_clean.lower().endswith("min")
        root_name = re.sub(r"(?:min|maj|m)$", "", k_clean, flags=re.I).upper()
        key_root = NOTE_ROOTS.get(root_name)

    win = 1024
    hop = 256  # ~11.6ms resolution at 22050Hz
    n_frames = max(1, (len(y_filt) - win) // hop + 1)
    rms_arr = np.zeros(n_frames, dtype=np.float64)
    midi_arr = np.zeros(n_frames, dtype=np.float64)

    for i in range(n_frames):
        seg = y_filt[i * hop : i * hop + win]
        if len(seg) < win:
            seg = np.pad(seg, (0, win - len(seg)))
        rms = float(np.sqrt(np.mean(seg ** 2)))
        rms_arr[i] = rms

    # Adaptive noise floor
    max_rms = float(np.max(rms_arr)) if len(rms_arr) else 0.0
    if max_rms < 1e-4:
        return [], dur_sec
    vad_thresh = max(max_rms * 0.11, float(np.percentile(rms_arr, 20)) * 1.8)

    for i in range(n_frames):
        if rms_arr[i] < vad_thresh:
            continue
        seg = y_filt[i * hop : i * hop + win]
        if len(seg) < win:
            seg = np.pad(seg, (0, win - len(seg)))
        f0 = _yin_pitch_frame(seg, sr)
        if 75.0 <= f0 <= 1150.0:
            midi_arr[i] = 69.0 + 12.0 * math.log2(f0 / 440.0)

    # Median filter voiced pitch contour to kill 1-frame octave glitches
    voiced = midi_arr > 0
    if np.sum(voiced) < 3:
        return [], dur_sec

    smoothed = midi_arr.copy()
    for i in range(2, n_frames - 2):
        if voiced[i]:
            neigh = midi_arr[i - 2 : i + 3]
            neigh_v = neigh[neigh > 0]
            if len(neigh_v) >= 2:
                smoothed[i] = float(np.median(neigh_v))

    # Quantize frames to semitone + optional scale + detect re-articulation onsets
    q_notes = np.zeros(n_frames, dtype=np.int32)
    for i in range(n_frames):
        if smoothed[i] > 0:
            m = int(round(smoothed[i])) + int(transpose)
            m = max(28, min(96, m))
            q_notes[i] = _snap_midi_to_scale(m, key_root, is_minor)

    # Energy-dip onset detection so repeated same-pitch notes ("tá-tá-tá") separate cleanly!
    rms_smooth = np.convolve(rms_arr, np.ones(3) / 3.0, mode="same")
    is_dip = np.zeros(n_frames, dtype=bool)
    for i in range(2, n_frames - 2):
        if rms_smooth[i] < rms_smooth[i - 2] * 0.62 and rms_smooth[i + 2] > rms_smooth[i] * 1.35:
            is_dip[i] = True

    # Segment into notes
    raw_notes: List[Dict] = []
    cur_pitch = 0
    cur_start = 0
    cur_rms_vals: List[float] = []

    def _flush(end_idx: int):
        nonlocal cur_pitch, cur_start, cur_rms_vals
        if cur_pitch > 0:
            dur_f = end_idx - cur_start
            if dur_f >= 4:  # at least ~46ms to ignore breath clicks
                t0 = (cur_start * hop) / float(sr)
                t1 = (end_idx * hop) / float(sr)
                avg_r = float(np.mean(cur_rms_vals)) if cur_rms_vals else max_rms * 0.5
                vel = int(np.clip(58 + (avg_r / max_rms) * 62, 52, 122))
                raw_notes.append({
                    "midi": int(cur_pitch),
                    "start": round(t0, 4),
                    "end": round(t1, 4),
                    "velocity": vel,
                })
        cur_pitch = 0
        cur_rms_vals = []

    for i in range(n_frames):
        p = int(q_notes[i])
        if p == 0:
            _flush(i)
        elif p != cur_pitch or (is_dip[i] and (i - cur_start) >= 6):
            _flush(i)
            cur_pitch = p
            cur_start = i
            cur_rms_vals = [rms_arr[i]]
        else:
            cur_rms_vals.append(rms_arr[i])
    _flush(n_frames)

    # Bridge tiny <35ms gaps between identical notes
    merged: List[Dict] = []
    for nt in raw_notes:
        if merged and merged[-1]["midi"] == nt["midi"] and (nt["start"] - merged[-1]["end"]) < 0.035:
            merged[-1]["end"] = nt["end"]
            merged[-1]["velocity"] = max(merged[-1]["velocity"], nt["velocity"])
        else:
            merged.append(nt)

    return merged, dur_sec


def _write_vlq(val: int) -> bytes:
    buf = [val & 0x7F]
    val >>= 7
    while val:
        buf.append((val & 0x7F) | 0x80)
        val >>= 7
    buf.reverse()
    return bytes(buf)


def write_standard_midi(notes: List[Dict], midi_path: Path, program: int = 21, bpm: float = 120.0) -> None:
    """Writes a clean Standard MIDI File (Format 0, 480 PPQ) with zero external MIDI dependencies."""
    ppq = 480
    us_per_beat = int(round(60_000_000.0 / max(40.0, bpm)))
    ticks_per_sec = ppq * (bpm / 60.0)

    events: List[Tuple[int, int, bytes]] = []
    # Tempo meta event
    events.append((0, 0, b"\xFF\x51\x03" + us_per_beat.to_bytes(3, "big")))
    # Program change on channel 0
    events.append((0, 1, bytes([0xC0, max(0, min(127, int(program)))])))
    # Channel volume = 115, expression = 120
    events.append((0, 2, bytes([0xB0, 7, 115])))
    events.append((0, 3, bytes([0xB0, 11, 120])))

    for nt in notes:
        t_on = max(0, int(round(nt["start"] * ticks_per_sec)))
        t_off = max(t_on + 24, int(round(nt["end"] * ticks_per_sec)))
        pitch = max(0, min(127, int(nt["midi"])))
        vel = max(1, min(127, int(nt.get("velocity", 96))))
        events.append((t_on, 10, bytes([0x90, pitch, vel])))
        events.append((t_off, 5, bytes([0x80, pitch, 0])))

    events.sort(key=lambda e: (e[0], e[1]))

    track_bytes = bytearray()
    last_tick = 0
    for tick, _ord, payload in events:
        delta = max(0, tick - last_tick)
        last_tick = tick
        track_bytes.extend(_write_vlq(delta))
        track_bytes.extend(payload)
    # End of track
    track_bytes.extend(b"\x00\xFF\x2F\x00")

    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, ppq)
    track = b"MTrk" + struct.pack(">I", len(track_bytes)) + bytes(track_bytes)
    with open(midi_path, "wb") as f:
        f.write(header + track)


def _synth_notes_numpy(notes: List[Dict], raw_wav: Path, instrument: str = "sanfona", sr: int = 48000) -> None:
    """Built-in studio harmonic/Karplus-Strong synthesizer fallback (works 100% locally on Windows without FluidSynth!)."""
    if not notes:
        raise RuntimeError("Nenhuma nota para sintetizar.")
    total_sec = max(n["end"] for n in notes) + 1.2
    n_samples = int(math.ceil(total_sec * sr))
    buf = np.zeros(n_samples, dtype=np.float64)

    # Harmonic recipes per instrument (harmonic_index, relative_amp)
    RECIPES = {
        "sanfona": [(1, 1.0), (2, 0.72), (3, 0.55), (4, 0.35), (5, 0.25), (6, 0.14)],
        "guitarra_solo": [(1, 1.0), (2, 0.85), (3, 0.65), (4, 0.45), (5, 0.30), (6, 0.20)],
        "guitarra_limpa": [(1, 1.0), (2, 0.50), (3, 0.25), (4, 0.12)],
        "violao_aco": [(1, 1.0), (2, 0.60), (3, 0.38), (4, 0.22), (5, 0.12)],
        "violao_nylon": [(1, 1.0), (2, 0.42), (3, 0.18), (4, 0.08)],
        "saxofone": [(1, 1.0), (2, 0.65), (3, 0.50), (4, 0.28), (5, 0.18)],
        "metais": [(1, 1.0), (2, 0.85), (3, 0.70), (4, 0.50), (5, 0.32), (6, 0.20)],
        "piano": [(1, 1.0), (2, 0.52), (3, 0.26), (4, 0.14), (5, 0.08)],
        "violino": [(1, 1.0), (2, 0.60), (3, 0.42), (4, 0.28), (5, 0.18)],
        "baixo": [(1, 1.0), (2, 0.48), (3, 0.18), (4, 0.06)],
        "synth_lead": [(1, 1.0), (2, 0.75), (3, 0.55), (4, 0.40), (5, 0.28)],
    }
    harmonics = RECIPES.get(instrument, RECIPES["sanfona"])
    is_plucked = instrument in ("violao_aco", "violao_nylon", "guitarra_limpa", "piano", "baixo")
    is_overdrive = instrument == "guitarra_solo"
    is_accordion = instrument == "sanfona"

    for nt in notes:
        i0 = max(0, int(round(nt["start"] * sr)))
        dur = max(0.06, (nt["end"] - nt["start"]) + (0.28 if is_plucked else 0.14))
        n_len = min(n_samples - i0, int(round(dur * sr)))
        if n_len <= 16:
            continue

        freq = 440.0 * (2.0 ** ((nt["midi"] - 69) / 12.0))
        vel = float(nt.get("velocity", 96)) / 127.0
        t = np.arange(n_len, dtype=np.float64) / float(sr)

        # Gentle expressive vibrato for sustained instruments
        vib = 0.0 if is_plucked else (0.0045 * np.sin(2.0 * np.pi * 5.2 * t) * np.clip(t / 0.18, 0.0, 1.0))
        phase = 2.0 * np.pi * freq * (t + np.cumsum(vib) / float(sr))

        wave = np.zeros(n_len, dtype=np.float64)
        for h_idx, h_amp in harmonics:
            if freq * h_idx < sr * 0.44:
                wave += h_amp * np.sin(h_idx * phase)
                if is_accordion and h_idx <= 3:
                    # Musette detuned reed pair for authentic sertanejo accordion shimmer!
                    wave += (h_amp * 0.45) * np.sin(h_idx * phase * 1.0035)
                    wave += (h_amp * 0.45) * np.sin(h_idx * phase * 0.9965)

        if is_overdrive:
            # Warm tube overdrive saturation
            wave = np.tanh(wave * 2.8) * 0.85

        # Musical ADSR envelope
        atk_s = 0.008 if is_plucked else 0.032
        rel_s = 0.18 if is_plucked else 0.12
        atk_n = max(1, min(n_len // 3, int(atk_s * sr)))
        rel_n = max(1, min(n_len // 2, int(rel_s * sr)))
        env = np.ones(n_len, dtype=np.float64)
        env[:atk_n] = np.linspace(0.0, 1.0, atk_n)
        if is_plucked:
            env *= np.exp(-t * (2.4 if instrument != "baixo" else 1.8))
        env[-rel_n:] *= np.linspace(1.0, 0.0, rel_n)

        buf[i0 : i0 + n_len] += wave * env * vel * 0.28

    peak = float(np.max(np.abs(buf)))
    if peak > 1e-6:
        buf = buf * (0.88 / peak)
    stereo = np.column_stack([buf, buf])
    sf.write(str(raw_wav), stereo, sr, subtype="PCM_24")


def _render_midi_to_wav(midi_path: Path, raw_wav: Path, final_wav: Path, fx_chain: str, notes: Optional[List[Dict]] = None, instrument: str = "sanfona") -> None:
    sf2 = _find_soundfont()
    rendered_with_fs = False
    if sf2:
        try:
            cmd = [
                FLUIDSYNTH_BIN, "-ni", "-F", str(raw_wav), "-r", "48000", "-g", "0.9",
                sf2, str(midi_path),
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if res.returncode == 0 and raw_wav.exists() and raw_wav.stat().st_size >= 1024:
                rendered_with_fs = True
        except Exception:
            rendered_with_fs = False

    if not rendered_with_fs:
        _synth_notes_numpy(notes or [], raw_wav, instrument=instrument, sr=48000)

    # Apply studio EQ / compression / reverb / loudness via FFmpeg
    cmd_fx = [
        FFMPEG_BIN, "-y", "-i", str(raw_wav),
        "-af", fx_chain,
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s24le",
        str(final_wav),
    ]
    res_fx = subprocess.run(cmd_fx, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res_fx.returncode != 0 or not final_wav.exists():
        import shutil
        shutil.copy2(raw_wav, final_wav)


@router.get("/presets")
async def studio_ai_presets():
    return {
        "ok": True,
        "instruments": [
            {"id": k, "label": v["label"]}
            for k, v in INSTRUMENT_PRESETS.items()
        ],
    }


@router.post("/solfejo-to-instrument")
async def solfejo_to_instrument(
    file: UploadFile = File(...),
    instrument: str = Form(default="sanfona"),
    key: str = Form(default="free"),
):
    """Converts vocal humming / solfejo into a clean 48kHz WAV solo + MIDI file (100% Free)."""
    preset = INSTRUMENT_PRESETS.get(instrument, INSTRUMENT_PRESETS["sanfona"])
    uid = uuid.uuid4().hex[:10]
    ext = Path(file.filename or "solfejo.wav").suffix or ".webm"
    src_path = UPLOAD_DIR / f"solf_src_{uid}{ext}"
    mono_path = UPLOAD_DIR / f"solf_mono_{uid}.wav"
    mid_path = OUTPUT_DIR / f"solo_{instrument}_{uid}.mid"
    raw_wav = UPLOAD_DIR / f"solf_raw_{uid}.wav"
    out_wav = OUTPUT_DIR / f"solo_{instrument}_{uid}.wav"

    try:
        content = await file.read()
        with open(src_path, "wb") as f:
            f.write(content)

        _decode_to_mono_wav(src_path, mono_path, sr=22050)
        notes, dur_sec = extract_solfejo_notes(mono_path, key_str=key, transpose=preset["transpose"])
        if not notes:
            return {
                "ok": False,
                "error": "Não detectamos melodia cantada/solfejada neste áudio. Cante ou assobie mais perto do microfone e tente novamente.",
            }

        write_standard_midi(notes, mid_path, program=preset["program"], bpm=120.0)
        _render_midi_to_wav(mid_path, raw_wav, out_wav, preset["fx"], notes=notes, instrument=instrument)

        return {
            "ok": True,
            "instrument": instrument,
            "instrument_label": preset["label"],
            "key": key,
            "notes_detected": len(notes),
            "duration_sec": round(dur_sec, 2),
            "wav_url": f"/api/studio-ai/file/{out_wav.name}",
            "midi_url": f"/api/studio-ai/file/{mid_path.name}",
            "wav_filename": out_wav.name,
            "midi_filename": mid_path.name,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        for p in (src_path, mono_path, raw_wav):
            if p.exists():
                try:
                    os.remove(p)
                except Exception:
                    pass


# =============================================================================
# 2. VOZ DE CELULAR -> MICROFONE DE ESTÚDIO (100% GRÁTIS)
# =============================================================================
VOICE_PRESETS: Dict[str, str] = {
    "cabine_seca": (
        "highpass=f=85,afftdn=nr=16:nf=-32:tn=1,"
        "equalizer=f=240:t=q:w=1.3:g=-2.8,"
        "equalizer=f=3200:t=q:w=1.2:g=3.5,"
        "equalizer=f=11000:t=q:w=0.9:g=3.2,"
        "deesser=i=0.35:m=0.5:f=0.5:s=o,"
        "acompressor=threshold=-18dB:ratio=3.8:attack=8:release=110:makeup=3,"
        "alimiter=limit=0.89:attack=5:release=50,"
        "loudnorm=I=-14:TP=-1.0:LRA=8"
    ),
    "sertanejo_palco": (
        "highpass=f=90,afftdn=nr=14:nf=-30:tn=1,"
        "equalizer=f=260:t=q:w=1.4:g=-3.0,"
        "equalizer=f=2800:t=q:w=1.1:g=4.2,"
        "equalizer=f=10500:t=q:w=0.9:g=3.8,"
        "deesser=i=0.4:m=0.5:f=0.5:s=o,"
        "acompressor=threshold=-19dB:ratio=4.2:attack=6:release=95:makeup=4,"
        "aecho=0.8:0.75:38|72:0.18|0.11,"
        "loudnorm=I=-13:TP=-1.0:LRA=7"
    ),
    "pop_radio": (
        "highpass=f=95,afftdn=nr=16:nf=-32:tn=1,"
        "equalizer=f=220:t=q:w=1.2:g=-3.2,"
        "equalizer=f=4200:t=q:w=1.2:g=4.5,"
        "equalizer=f=12500:t=q:w=0.8:g=4.2,"
        "deesser=i=0.45:m=0.5:f=0.5:s=o,"
        "acompressor=threshold=-20dB:ratio=4.5:attack=5:release=85:makeup=4,"
        "aecho=0.8:0.7:30|58:0.14|0.09,"
        "loudnorm=I=-13:TP=-1.0:LRA=6"
    ),
    "worship_ambiente": (
        "highpass=f=85,afftdn=nr=14:nf=-32:tn=1,"
        "equalizer=f=250:t=q:w=1.3:g=-2.5,"
        "equalizer=f=3500:t=q:w=1.2:g=3.2,"
        "equalizer=f=11500:t=q:w=0.9:g=3.6,"
        "deesser=i=0.35:m=0.5:f=0.5:s=o,"
        "acompressor=threshold=-18dB:ratio=3.2:attack=10:release=130:makeup=3,"
        "aecho=0.8:0.84:55|110|170:0.26|0.18|0.12,"
        "loudnorm=I=-14:TP=-1.0:LRA=9"
    ),
}


@router.post("/voice-studio")
async def voice_to_studio(
    file: UploadFile = File(...),
    style: str = Form(default="sertanejo_palco"),
):
    """Transforms phone/room vocal recordings into clean studio condenser quality."""
    uid = uuid.uuid4().hex[:10]
    ext = Path(file.filename or "voz.wav").suffix or ".wav"
    src_path = UPLOAD_DIR / f"voz_src_{uid}{ext}"
    out_wav = OUTPUT_DIR / f"voz_studio_{style}_{uid}.wav"
    fx = VOICE_PRESETS.get(style, VOICE_PRESETS["sertanejo_palco"])

    try:
        content = await file.read()
        with open(src_path, "wb") as f:
            f.write(content)

        cmd = [
            FFMPEG_BIN, "-y", "-i", str(src_path),
            "-vn", "-af", fx,
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s24le",
            str(out_wav),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if res.returncode != 0 or not out_wav.exists():
            raise RuntimeError("Falha ao processar voz: " + res.stderr.decode("utf-8", errors="ignore")[:250])

        return {
            "ok": True,
            "style": style,
            "wav_url": f"/api/studio-ai/file/{out_wav.name}",
            "wav_filename": out_wav.name,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        if src_path.exists():
            try:
                os.remove(src_path)
            except Exception:
                pass


# =============================================================================
# 3. AUTO-MIX POR CANAL & MASTERIZAÇÃO POR REFERÊNCIA (FFT MATCH EQ + LUFS)
# =============================================================================
CHANNEL_MIX_PRESETS: Dict[str, str] = {
    "voz": VOICE_PRESETS["sertanejo_palco"],
    "bateria": (
        "highpass=f=32,equalizer=f=60:t=q:w=1.1:g=3.5,equalizer=f=380:t=q:w=1.4:g=-3.0,"
        "equalizer=f=4500:t=q:w=1.2:g=3.2,acompressor=threshold=-16dB:ratio=4.0:attack=12:release=80:makeup=3,"
        "loudnorm=I=-13:TP=-1.0:LRA=7"
    ),
    "baixo": (
        "highpass=f=35,lowpass=f=4000,equalizer=f=75:t=q:w=1.0:g=3.8,equalizer=f=220:t=q:w=1.3:g=-2.0,"
        "equalizer=f=900:t=q:w=1.4:g=2.5,acompressor=threshold=-16dB:ratio=4.5:attack=10:release=90:makeup=3,"
        "loudnorm=I=-13:TP=-1.0:LRA=6"
    ),
    "violao_guitarra": (
        "highpass=f=95,equalizer=f=250:t=q:w=1.3:g=-2.8,equalizer=f=3200:t=q:w=1.2:g=3.0,"
        "equalizer=f=9000:t=q:w=1.0:g=2.2,acompressor=threshold=-17dB:ratio=3.0:attack=14:release=110:makeup=2,"
        "loudnorm=I=-14:TP=-1.0:LRA=8"
    ),
    "sanfona_teclado": (
        "highpass=f=90,equalizer=f=420:t=q:w=1.4:g=-2.0,equalizer=f=2600:t=q:w=1.2:g=2.8,"
        "acompressor=threshold=-16dB:ratio=3.0:attack=14:release=120:makeup=2,"
        "loudnorm=I=-14:TP=-1.0:LRA=8"
    ),
    "metais": (
        "highpass=f=110,equalizer=f=1800:t=q:w=1.2:g=3.0,equalizer=f=5500:t=q:w=1.2:g=2.0,"
        "acompressor=threshold=-15dB:ratio=3.8:attack=10:release=95:makeup=3,"
        "loudnorm=I=-13:TP=-1.0:LRA=7"
    ),
    "master_palco": (
        "highpass=f=30,equalizer=f=55:t=q:w=1.0:g=2.2,equalizer=f=280:t=q:w=1.4:g=-1.5,"
        "equalizer=f=3500:t=q:w=1.1:g=1.8,equalizer=f=11000:t=q:w=0.9:g=2.2,"
        "acompressor=threshold=-14dB:ratio=2.5:attack=20:release=150:makeup=2,"
        "loudnorm=I=-9.5:TP=-1.0:LRA=6"
    ),
    "master_spotify": (
        "highpass=f=28,equalizer=f=55:t=q:w=1.0:g=1.8,equalizer=f=300:t=q:w=1.4:g=-1.2,"
        "equalizer=f=3800:t=q:w=1.1:g=1.5,equalizer=f=11500:t=q:w=0.9:g=2.0,"
        "acompressor=threshold=-16dB:ratio=2.2:attack=25:release=160:makeup=1.5,"
        "loudnorm=I=-14.0:TP=-1.0:LRA=8"
    ),
}


def _apply_fft_reference_match(target_wav: Path, ref_wav: Path, out_wav: Path, strength: float = 0.65) -> None:
    """Computes average 1/3-octave spectral profile of target vs reference and applies smooth linear-phase Match EQ."""
    y_t, sr_t = sf.read(str(target_wav), dtype="float64")
    y_r, sr_r = sf.read(str(ref_wav), dtype="float64")
    if y_t.ndim == 1:
        y_t = np.column_stack([y_t, y_t])
    if y_r.ndim == 1:
        y_r = np.column_stack([y_r, y_r])

    mono_t = np.mean(y_t, axis=1)
    mono_r = np.mean(y_r, axis=1)

    nfft = 4096
    _, p_t = signal.welch(mono_t, fs=sr_t, nperseg=nfft)
    freqs, p_r = signal.welch(mono_r, fs=sr_r, nperseg=nfft)

    db_t = 10.0 * np.log10(np.maximum(p_t, 1e-12))
    db_r = 10.0 * np.log10(np.maximum(p_r, 1e-12))

    # Smooth delta curve and clamp to +/- 6 dB for musical mastering safety
    delta_db = (db_r - db_t) * float(strength)
    delta_db = signal.savgol_filter(delta_db, window_length=31, polyorder=3)
    delta_db = np.clip(delta_db, -6.0, 6.0)
    # Don't boost sub-30Hz rumble or >17kHz air noise
    delta_db[freqs < 30.0] = 0.0
    delta_db[freqs > 17000.0] = 0.0

    gain = 10.0 ** (delta_db / 20.0)
    # Build minimum/linear-phase FIR filter via inverse FFT
    ir = np.fft.irfft(gain)
    ir = np.fft.fftshift(ir)
    ir_len = 513
    mid = len(ir) // 2
    kernel = ir[mid - ir_len // 2 : mid + ir_len // 2 + 1] * np.hanning(ir_len)

    out_l = signal.fftconvolve(y_t[:, 0], kernel, mode="same")
    out_r = signal.fftconvolve(y_t[:, 1], kernel, mode="same")
    out = np.column_stack([out_l, out_r])

    # Soft peak safety before FFmpeg loudnorm
    peak = float(np.max(np.abs(out)))
    if peak > 0.98:
        out = out * (0.95 / peak)

    sf.write(str(out_wav), out, sr_t, subtype="PCM_24")


@router.post("/mix-master")
async def auto_mix_master(
    file: UploadFile = File(...),
    channel_type: str = Form(default="master_palco"),
    reference_file: Optional[UploadFile] = File(default=None),
):
    """Per-channel Auto-Mix OR Reference-Matched Mastering (100% Free)."""
    uid = uuid.uuid4().hex[:10]
    ext = Path(file.filename or "audio.wav").suffix or ".wav"
    src_path = UPLOAD_DIR / f"mix_src_{uid}{ext}"
    ref_path = UPLOAD_DIR / f"mix_ref_{uid}.wav"
    tgt_48 = UPLOAD_DIR / f"mix_t48_{uid}.wav"
    matched_wav = UPLOAD_DIR / f"mix_matched_{uid}.wav"
    out_wav = OUTPUT_DIR / f"mix_{channel_type}_{uid}.wav"

    try:
        content = await file.read()
        with open(src_path, "wb") as f:
            f.write(content)

        input_for_fx = src_path
        used_reference = False

        if reference_file is not None and reference_file.filename:
            ref_raw = UPLOAD_DIR / f"mix_ref_raw_{uid}{Path(reference_file.filename).suffix or '.mp3'}"
            try:
                with open(ref_raw, "wb") as fr:
                    fr.write(await reference_file.read())
                subprocess.run([FFMPEG_BIN, "-y", "-i", str(src_path), "-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s24le", str(tgt_48)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                subprocess.run([FFMPEG_BIN, "-y", "-i", str(ref_raw), "-vn", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s24le", str(ref_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                if tgt_48.exists() and ref_path.exists():
                    _apply_fft_reference_match(tgt_48, ref_path, matched_wav, strength=0.65)
                    input_for_fx = matched_wav
                    used_reference = True
            finally:
                if ref_raw.exists():
                    try:
                        os.remove(ref_raw)
                    except Exception:
                        pass

        fx = CHANNEL_MIX_PRESETS.get(channel_type, CHANNEL_MIX_PRESETS["master_palco"])
        cmd = [
            FFMPEG_BIN, "-y", "-i", str(input_for_fx),
            "-vn", "-af", fx,
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s24le",
            str(out_wav),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if res.returncode != 0 or not out_wav.exists():
            raise RuntimeError("Erro no Auto-Mix/Master: " + res.stderr.decode("utf-8", errors="ignore")[:250])

        return {
            "ok": True,
            "channel_type": channel_type,
            "used_reference": used_reference,
            "wav_url": f"/api/studio-ai/file/{out_wav.name}",
            "wav_filename": out_wav.name,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        for p in (src_path, ref_path, tgt_48, matched_wav):
            if p.exists():
                try:
                    os.remove(p)
                except Exception:
                    pass


@router.get("/file/{filename}")
async def download_studio_ai_file(filename: str):
    safe = os.path.basename(filename)
    p = OUTPUT_DIR / safe
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Arquivo processado não encontrado.")
    media = "audio/midi" if safe.endswith(".mid") else "audio/wav"
    return FileResponse(str(p), filename=safe, media_type=media)
