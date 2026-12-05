"""Audio-Effekt "hinter der Tür": nur numpy, keine weiteren Abhängigkeiten.

Der ganze Effekt ist linear. Er wird deshalb zu EINER Impulsantwort
zusammengefasst:
    Stimme -> Raum hinter der Tür (trocken + Hall) -> Tür (Tiefpass, Resonanz)
und blockweise per FFT gefaltet (Overlap-Add).
"""
import threading

import numpy as np


def _next_pow2(n):
    return 1 << (int(n) - 1).bit_length()


def door_fir(sr, cutoff_hz, resonance_db, ntaps=1023):
    """Linearphasiges FIR: Tiefpass 4. Ordnung, Hochpass gegen Rumpeln,
    und eine leichte Resonanz des Türblatts (um 160 Hz)."""
    nfft = 8192
    f = np.fft.rfftfreq(nfft, 1.0 / sr)
    fs = np.maximum(f, 1.0)
    lowpass = 1.0 / np.sqrt(1.0 + (fs / cutoff_hz) ** 8)
    highpass = 1.0 / np.sqrt(1.0 + (60.0 / fs) ** 4)
    res_f = 160.0
    bump_db = resonance_db * np.exp(-0.5 * (np.log2(fs / res_f) / 0.6) ** 2)
    mag = lowpass * highpass * 10.0 ** (bump_db / 20.0)
    h = np.fft.irfft(mag, nfft)
    h = np.roll(h, ntaps // 2)[:ntaps] * np.hanning(ntaps)
    return h


def room_ir(sr, rt60_s, seed=7):
    """Synthetischer Raumhall: abklingendes, abgedunkeltes Rauschen."""
    rt60_s = max(0.05, float(rt60_s))
    n = int(rt60_s * sr)
    t = np.arange(n) / sr
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(n)
    # leicht abdunkeln (hohe Frequenzen klingen in echten Räumen schneller ab)
    k = max(1, int(sr / 6000))
    noise = np.convolve(noise, np.ones(k) / k, mode="same")
    ir = noise * 10.0 ** (-3.0 * t / rt60_s)  # -60 dB bei rt60
    predelay = np.zeros(int(0.012 * sr))
    ir = np.concatenate([predelay, ir])
    return ir / np.sqrt(np.sum(ir ** 2))


def build_ir(sr, cutoff_hz, reverb, rt60_s, resonance_db, gain):
    """Gesamte Impulsantwort für die aktuellen Regler."""
    reverb = float(np.clip(reverb, 0.0, 1.0))
    room = room_ir(sr, rt60_s) * reverb
    room[0] += 1.0 - 0.6 * reverb  # Direktschall (trocken)
    h = np.convolve(door_fir(sr, cutoff_hz, resonance_db), room)
    return h * gain


class Convolver:
    """FFT-Faltung mit fester Blockgröße (Overlap-Add). Thread-sicherer IR-Tausch."""

    def __init__(self, block):
        self.block = block
        self._lock = threading.Lock()
        self._pending = None
        self.n = 0
        self.H = None
        self.acc = None

    def set_ir(self, h):
        n = _next_pow2(self.block + len(h) - 1)
        H = np.fft.rfft(h, n)
        with self._lock:
            self._pending = (n, H)

    def process(self, x):
        with self._lock:
            pending, self._pending = self._pending, None
        if pending is not None:
            n, H = pending
            if n != self.n or self.acc is None:
                acc = np.zeros(n)
                if self.acc is not None:
                    m = min(n, len(self.acc))
                    acc[:m] = self.acc[:m]
                self.acc = acc
            self.n, self.H = n, H
        if self.H is None:
            return x.copy()
        y = np.fft.irfft(np.fft.rfft(x, self.n) * self.H, self.n)
        self.acc += y
        b = self.block
        out = self.acc[:b].copy()
        self.acc[:-b] = self.acc[b:]
        self.acc[-b:] = 0.0
        return out


class DoorEffect:
    """Effekt mit weichem Umschalten Tür zu (Effekt) / Tür offen (normal)."""

    def __init__(self, sr, block):
        self.sr = sr
        self.block = block
        self.conv = Convolver(block)
        self.door_closed = True
        self._mix = 1.0  # 1 = Effekt, 0 = trocken
        self._dry_gain = 1.0

    def set_params(self, cutoff_hz, reverb, rt60_s, resonance_db, gain):
        self.conv.set_ir(build_ir(self.sr, cutoff_hz, reverb, rt60_s, resonance_db, gain))

    def process(self, x):
        wet = self.conv.process(x)
        target = 1.0 if self.door_closed else 0.0
        if self._mix == target:
            if target == 1.0:
                out = wet
            else:
                out = x * self._dry_gain
        else:
            ramp = np.linspace(self._mix, target, len(x), endpoint=False)
            out = wet * ramp + x * self._dry_gain * (1.0 - ramp)
            self._mix = target
        return np.tanh(out)  # weicher Begrenzer statt hartem Clipping


def process_offline(x, sr, block=480, **params):
    """Ganze Aufnahme bearbeiten (für Tests und Hörproben)."""
    fx = DoorEffect(sr, block)
    fx.set_params(**params)
    pad = (-len(x)) % block
    tail = int(sr * (params.get("rt60_s", 1.0) + 0.1))
    tail += (-tail) % block
    xx = np.concatenate([x, np.zeros(pad + tail)])
    return np.concatenate([fx.process(xx[i:i + block]) for i in range(0, len(xx), block)])
