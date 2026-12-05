"""Hinter der Tür – lässt deine Stimme in Discord klingen, als stündest du hinter einer Tür.

Mikrofon -> Effekt -> virtuelles Kabel (VB-Cable "CABLE Input").
In Discord wählst du als Eingabegerät "CABLE Output".
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
import urllib.request
import webbrowser
from tkinter import messagebox, ttk

import numpy as np
import sounddevice as sd

from dsp import DoorEffect

VERSION = "1.0.0"
GITHUB_REPO = "uvision3d/hinter-der-tuer"
EXE_NAME = "HinterDerTuer.exe"
VBCABLE_URL = "https://vb-audio.com/Cable/"

BLOCK_MS = 10
PREFERRED_HOSTAPIS = ["Windows DirectSound", "MME", "Windows WASAPI"]

PRESETS = {
    "Holztür": dict(cutoff=700, reverb=30, rt60=0.5, resonance=4, gain=70),
    "Dicke Tür": dict(cutoff=380, reverb=25, rt60=0.5, resonance=5, gain=75),
    "Badezimmer": dict(cutoff=900, reverb=60, rt60=1.1, resonance=3, gain=55),
    "Nebenzimmer": dict(cutoff=300, reverb=45, rt60=0.8, resonance=2, gain=80),
}
DEFAULTS = dict(PRESETS["Holztür"], hostapi="", mic="", out="", monitor=False,
                monitor_dev="", door_closed=True)


def settings_path():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "HinterDerTuer")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "settings.json")


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(settings_path(), encoding="utf-8") as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    return s


def save_settings(s):
    try:
        with open(settings_path(), "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2, ensure_ascii=False)
    except OSError:
        pass


# --------------------------------------------------------------------------- Audio

class Fifo:
    """Puffer zwischen Mikrofon- und Ausgabe-Stream (die laufen getrennt,
    damit beliebige Geräte kombiniert werden können)."""

    def __init__(self, max_samples):
        self.buf = np.zeros(0, dtype=np.float32)
        self.max = max_samples
        self.lock = threading.Lock()
        self.primed = False

    def push(self, x):
        with self.lock:
            self.buf = np.concatenate([self.buf, x])
            if len(self.buf) > self.max:  # Ausgabe hinkt hinterher: Altes verwerfen
                self.buf = self.buf[-self.max // 2:]

    def pop(self, n):
        with self.lock:
            if not self.primed:
                if len(self.buf) < 2 * n:
                    return np.zeros(n, dtype=np.float32)
                self.primed = True
            if len(self.buf) < n:
                self.primed = False
                out = np.zeros(n, dtype=np.float32)
                out[:len(self.buf)] = self.buf
                self.buf = self.buf[:0]
                return out
            out, self.buf = self.buf[:n], self.buf[n:]
            return out


class Engine:
    def __init__(self):
        self.streams = []
        self.fifos = []
        self.effect = None
        self.level_in = 0.0
        self.level_out = 0.0
        self.sr = 48000
        self.block = 480
        self.error = None

    @property
    def running(self):
        return bool(self.streams)

    def start(self, mic, out, monitor, params, door_closed):
        self.stop()
        last_err = None
        for sr in (48000, 44100):
            try:
                self._open(sr, mic, out, monitor, params, door_closed)
                return
            except Exception as e:  # noqa: BLE001 – Gerät kann die Rate nicht
                last_err = e
                self.stop()
        raise last_err

    def _open(self, sr, mic, out, monitor, params, door_closed):
        self.sr = sr
        self.block = int(sr * BLOCK_MS / 1000)
        self.effect = DoorEffect(sr, self.block)
        self.effect.door_closed = door_closed
        self.set_params(params)
        outputs = [out] + ([monitor] if monitor is not None else [])
        self.fifos = [Fifo(sr // 5) for _ in outputs]

        def in_cb(indata, frames, t, status):
            x = indata[:, 0].astype(np.float64)
            y = self.effect.process(x).astype(np.float32)
            self.level_in = float(np.sqrt(np.mean(x ** 2)))
            self.level_out = float(np.sqrt(np.mean(y ** 2)))
            for f in self.fifos:
                f.push(y)

        def make_out_cb(fifo):
            def out_cb(outdata, frames, t, status):
                outdata[:] = fifo.pop(frames)[:, None]
            return out_cb

        s = sd.InputStream(device=mic, channels=1, samplerate=sr, blocksize=self.block,
                           dtype="float32", latency="low", callback=in_cb)
        self.streams.append(s)
        for dev, fifo in zip(outputs, self.fifos):
            ch = min(2, sd.query_devices(dev)["max_output_channels"])
            self.streams.append(sd.OutputStream(
                device=dev, channels=ch, samplerate=sr, blocksize=self.block,
                dtype="float32", latency="low", callback=make_out_cb(fifo)))
        for st in self.streams:
            st.start()

    def set_params(self, p):
        if self.effect:
            self.effect.set_params(cutoff_hz=p["cutoff"], reverb=p["reverb"] / 100.0,
                                   rt60_s=p["rt60"], resonance_db=p["resonance"],
                                   gain=p["gain"] / 100.0)

    def set_door(self, closed):
        if self.effect:
            self.effect.door_closed = closed

    def stop(self):
        for st in self.streams:
            try:
                st.stop()
                st.close()
            except Exception:  # noqa: BLE001
                pass
        self.streams = []
        self.level_in = self.level_out = 0.0


# --------------------------------------------------------------------------- Update

def _vtuple(v):
    return tuple(int(p) for p in v.lstrip("v").split(".") if p.isdigit())


def check_for_update():
    """Gibt (version, download_url, release_url) zurück, falls es eine neuere Version gibt."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "HinterDerTuer"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    tag = data.get("tag_name", "")
    if not tag or _vtuple(tag) <= _vtuple(VERSION):
        return None
    asset = next((a for a in data.get("assets", []) if a["name"].lower() == EXE_NAME.lower()), None)
    return tag.lstrip("v"), (asset or {}).get("browser_download_url"), data.get("html_url")


def install_update(download_url, progress=None):
    """Neue EXE laden, dann per kleinem Batch-Skript nach dem Beenden austauschen."""
    exe = sys.executable
    new = exe + ".new"
    req = urllib.request.Request(download_url, headers={"User-Agent": "HinterDerTuer"})
    with urllib.request.urlopen(req, timeout=30) as r, open(new, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(done / total)
    # Pfade gehen als Argumente rein (Unicode-sicher), das Skript selbst ist reines ASCII.
    bat = os.path.join(tempfile.gettempdir(), "hinterdertuer_update.bat")
    with open(bat, "w", encoding="ascii") as f:
        f.write('''@echo off
set tries=0
:wait
ping -n 2 127.0.0.1 >nul
set /a tries+=1
del "%~1" >nul 2>&1
if not exist "%~1" goto swap
if %tries% lss 30 goto wait
exit /b 1
:swap
move /y "%~2" "%~1" >nul
start "" "%~1"
del "%~f0"
''')
    subprocess.Popen(["cmd", "/c", bat, exe, new], creationflags=0x08000000)  # CREATE_NO_WINDOW


# --------------------------------------------------------------------------- GUI

class App:
    def __init__(self, root):
        self.root = root
        self.engine = Engine()
        self.s = load_settings()
        self._param_job = None

        root.title(f"Hinter der Tür  v{VERSION}")
        root.resizable(False, False)
        style = ttk.Style()
        style.configure("Big.TButton", font=("Segoe UI", 13, "bold"), padding=10)
        style.configure("Hint.TLabel", foreground="#555")
        style.configure("Update.TFrame", background="#fff4cc")
        style.configure("Update.TLabel", background="#fff4cc")

        main = ttk.Frame(root, padding=14)
        main.grid(sticky="nsew")
        main.columnconfigure(1, weight=1)
        r = 0

        # Update-Hinweis (versteckt, bis eins gefunden wird)
        self.upd_frame = ttk.Frame(main, style="Update.TFrame", padding=8)
        self.upd_label = ttk.Label(self.upd_frame, style="Update.TLabel")
        self.upd_label.pack(side="left")
        self.upd_btn = ttk.Button(self.upd_frame, text="Jetzt aktualisieren", command=self.do_update)
        self.upd_btn.pack(side="right")
        self.upd_web = ttk.Button(self.upd_frame, text="Im Browser")
        self.upd_web.pack(side="right", padx=4)
        self.upd_row = r
        r += 1

        # Geräte
        dev = ttk.LabelFrame(main, text="Geräte", padding=10)
        dev.grid(row=r, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        dev.columnconfigure(1, weight=1)
        r += 1
        self.hostapi_cb = self._combo(dev, 0, "Audio-Treiber")
        self.mic_cb = self._combo(dev, 1, "Mikrofon")
        self.out_cb = self._combo(dev, 2, "Ausgabe (an Discord)")
        self.monitor_var = tk.BooleanVar(value=self.s["monitor"])
        ttk.Checkbutton(dev, text="Mithören über", variable=self.monitor_var,
                        command=self._devices_changed).grid(row=3, column=0, sticky="w", pady=3)
        self.mon_cb = ttk.Combobox(dev, state="readonly", width=46)
        self.mon_cb.grid(row=3, column=1, sticky="ew", pady=3)
        self.mon_cb.bind("<<ComboboxSelected>>", lambda e: self._devices_changed())
        self.hostapi_cb.bind("<<ComboboxSelected>>", lambda e: self._fill_devices())
        for cb in (self.mic_cb, self.out_cb):
            cb.bind("<<ComboboxSelected>>", lambda e: self._devices_changed())
        bar = ttk.Frame(dev)
        bar.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Button(bar, text="Geräte neu laden", command=self.reload_devices).pack(side="left")
        self.cable_hint = ttk.Label(bar, text="", foreground="#b00020", cursor="hand2")
        self.cable_hint.pack(side="left", padx=10)
        self.cable_hint.bind("<Button-1>", lambda e: webbrowser.open(VBCABLE_URL))

        # Start + Tür
        ctl = ttk.Frame(main)
        ctl.grid(row=r, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        ctl.columnconfigure(0, weight=1)
        ctl.columnconfigure(1, weight=1)
        r += 1
        self.start_btn = ttk.Button(ctl, style="Big.TButton", command=self.toggle_run)
        self.start_btn.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        self.door_btn = ttk.Button(ctl, style="Big.TButton", command=self.toggle_door)
        self.door_btn.grid(row=0, column=1, sticky="ew", padx=(5, 0))

        # Presets
        pre = ttk.Frame(main)
        pre.grid(row=r, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        r += 1
        ttk.Label(pre, text="Vorlagen:").pack(side="left", padx=(0, 6))
        for name in PRESETS:
            ttk.Button(pre, text=name, command=lambda n=name: self.apply_preset(n)).pack(side="left", padx=2)

        # Regler
        sl = ttk.LabelFrame(main, text="Klang", padding=10)
        sl.grid(row=r, column=0, columnspan=2, sticky="ew")
        sl.columnconfigure(1, weight=1)
        r += 1
        self.vars = {}
        self._slider(sl, 0, "cutoff", "Dumpfheit", 200, 2500, lambda v: f"{v:.0f} Hz",
                     "weniger = dumpfer / dickere Tür")
        self._slider(sl, 1, "reverb", "Raumhall", 0, 100, lambda v: f"{v:.0f} %",
                     "Hall des Zimmers hinter der Tür")
        self._slider(sl, 2, "rt60", "Raumgröße", 0.2, 2.0, lambda v: f"{v:.1f} s", "Nachhallzeit")
        self._slider(sl, 3, "resonance", "Türklang", 0, 10, lambda v: f"{v:.0f} dB",
                     "Brummen des Türblatts")
        self._slider(sl, 4, "gain", "Lautstärke", 10, 200, lambda v: f"{v:.0f} %", "")

        # Pegel
        lv = ttk.Frame(main, padding=(0, 10, 0, 0))
        lv.grid(row=r, column=0, columnspan=2, sticky="ew")
        lv.columnconfigure(1, weight=1)
        r += 1
        ttk.Label(lv, text="Mikrofon").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.meter_in = ttk.Progressbar(lv, maximum=60)
        self.meter_in.grid(row=0, column=1, sticky="ew", pady=2)
        ttk.Label(lv, text="Ausgang").grid(row=1, column=0, sticky="w", padx=(0, 8))
        self.meter_out = ttk.Progressbar(lv, maximum=60)
        self.meter_out.grid(row=1, column=1, sticky="ew", pady=2)

        self.status = ttk.Label(main, style="Hint.TLabel", wraplength=520, justify="left")
        self.status.grid(row=r, column=0, columnspan=2, sticky="w", pady=(10, 0))
        r += 1
        ttk.Label(main, style="Hint.TLabel", wraplength=520, justify="left",
                  text="In Discord: Einstellungen → Sprache & Video → Eingabegerät = "
                       "„CABLE Output (VB-Audio Virtual Cable)“. Dort Rauschunterdrückung, "
                       "Echounterdrückung und automatische Verstärkung ausschalten."
                  ).grid(row=r, column=0, columnspan=2, sticky="w", pady=(6, 0))

        self.reload_devices()
        self._update_buttons()
        self._set_status("Bereit. Auf „Start“ klicken.")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._poll_levels()
        threading.Thread(target=self._bg_update_check, daemon=True).start()

    # ---------- Widgets
    def _combo(self, parent, row, label):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 10))
        cb = ttk.Combobox(parent, state="readonly", width=46)
        cb.grid(row=row, column=1, sticky="ew", pady=3)
        return cb

    def _slider(self, parent, row, key, label, lo, hi, fmt, hint):
        var = tk.DoubleVar(value=self.s[key])
        self.vars[key] = var
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10))
        val = ttk.Label(parent, width=8, anchor="e")
        sc = ttk.Scale(parent, from_=lo, to=hi, variable=var, length=280)
        sc.grid(row=row, column=1, sticky="ew", pady=4)
        val.grid(row=row, column=2, sticky="e")
        ttk.Label(parent, text=hint, style="Hint.TLabel").grid(row=row, column=3, sticky="w", padx=(8, 0))

        def changed(*_):
            val.config(text=fmt(var.get()))
            self._params_changed()
        var.trace_add("write", changed)
        val.config(text=fmt(var.get()))

    # ---------- Geräte
    def reload_devices(self):
        if self.engine.running:
            self.stop()
        try:
            sd._terminate()
            sd._initialize()
        except Exception:  # noqa: BLE001
            pass
        self.hostapis = [h["name"] for h in sd.query_hostapis()]
        self.hostapi_cb["values"] = self.hostapis
        want = self.s["hostapi"] if self.s["hostapi"] in self.hostapis else next(
            (h for h in PREFERRED_HOSTAPIS if h in self.hostapis), self.hostapis[0])
        self.hostapi_cb.set(want)
        self._fill_devices()

    def _fill_devices(self):
        hi = self.hostapis.index(self.hostapi_cb.get())
        devs = [(i, d) for i, d in enumerate(sd.query_devices()) if d["hostapi"] == hi]
        self.in_devs = [(i, d["name"]) for i, d in devs if d["max_input_channels"] > 0]
        self.out_devs = [(i, d["name"]) for i, d in devs if d["max_output_channels"] > 0]
        in_names = [n for _, n in self.in_devs]
        out_names = [n for _, n in self.out_devs]
        self.mic_cb["values"] = in_names
        self.out_cb["values"] = out_names
        self.mon_cb["values"] = out_names

        def default_name(kind):
            try:
                d = sd.default.device[kind]
                return sd.query_devices(d)["name"] if d is not None and d >= 0 else ""
            except Exception:  # noqa: BLE001
                return ""

        def pick(cb, names, saved, pred, default_kind):
            """Reihenfolge: gespeichert -> Windows-Standardgerät -> passendes -> erstes."""
            if saved in names:
                return cb.set(saved)
            if default_kind is not None:
                dn = default_name(default_kind)[:20]
                m = next((n for n in names if dn and n.startswith(dn) and pred(n)), None)
                if m:
                    return cb.set(m)
            cb.set(next((n for n in names if pred(n)), names[0] if names else ""))

        is_cable_in = lambda n: "cable input" in n.lower()  # noqa: E731
        pick(self.mic_cb, in_names, self.s["mic"], lambda n: "cable" not in n.lower()
             and "mapper" not in n.lower() and "primär" not in n.lower() and "primary" not in n.lower(), 0)
        pick(self.out_cb, out_names, self.s["out"], is_cable_in, None)
        pick(self.mon_cb, out_names, self.s["monitor_dev"], lambda n: not is_cable_in(n), 1)

        if any(is_cable_in(n) for n in out_names):
            self.cable_hint.config(text="")
        else:
            self.cable_hint.config(text="VB-Cable nicht gefunden – hier klicken zum Download")
        self._devices_changed()

    def _devices_changed(self):
        self.s.update(hostapi=self.hostapi_cb.get(), mic=self.mic_cb.get(), out=self.out_cb.get(),
                      monitor=self.monitor_var.get(), monitor_dev=self.mon_cb.get())
        save_settings(self.s)
        if self.engine.running:
            self.start()

    def _dev_index(self, devs, name):
        return next((i for i, n in devs if n == name), None)

    # ---------- Steuerung
    def params(self):
        return {k: v.get() for k, v in self.vars.items()}

    def _params_changed(self):
        # Neu berechnen erst, wenn der Regler kurz ruht (IR-Berechnung kostet ein paar ms)
        if self._param_job:
            self.root.after_cancel(self._param_job)
        self._param_job = self.root.after(80, self._apply_params)

    def _apply_params(self):
        self._param_job = None
        p = self.params()
        self.engine.set_params(p)
        self.s.update(p)
        save_settings(self.s)

    def apply_preset(self, name):
        for k, v in PRESETS[name].items():
            self.vars[k].set(v)
        self._set_status(f"Vorlage „{name}“ geladen.")

    def toggle_run(self):
        if self.engine.running:
            self.stop()
        else:
            self.start()

    def start(self):
        mic = self._dev_index(self.in_devs, self.mic_cb.get())
        out = self._dev_index(self.out_devs, self.out_cb.get())
        mon = self._dev_index(self.out_devs, self.mon_cb.get()) if self.monitor_var.get() else None
        if mic is None or out is None:
            messagebox.showwarning("Hinter der Tür", "Bitte Mikrofon und Ausgabe auswählen.")
            return
        if mon == out:
            mon = None
        try:
            self.engine.start(mic, out, mon, self.params(), self.s["door_closed"])
        except Exception as e:  # noqa: BLE001
            self.engine.stop()
            self._set_status(f"Konnte Audio nicht starten: {e}\n"
                             "Tipp: anderen Audio-Treiber oben auswählen (z. B. MME).")
            self._update_buttons()
            return
        self._set_status(f"Läuft ({self.engine.sr} Hz). Deine Stimme geht jetzt an "
                         f"„{self.out_cb.get()}“.")
        self._update_buttons()

    def stop(self):
        self.engine.stop()
        self._set_status("Gestoppt.")
        self._update_buttons()

    def toggle_door(self):
        self.s["door_closed"] = not self.s["door_closed"]
        self.engine.set_door(self.s["door_closed"])
        save_settings(self.s)
        self._update_buttons()

    def _update_buttons(self):
        self.start_btn.config(text="■  Stopp" if self.engine.running else "▶  Start")
        self.door_btn.config(text="🚪  Tür ist ZU" if self.s["door_closed"] else "🚪  Tür ist OFFEN")

    def _set_status(self, text):
        self.status.config(text=text)

    def _poll_levels(self):
        def db(x):
            return max(0.0, 60.0 + 20.0 * np.log10(max(x, 1e-6)))
        self.meter_in["value"] = db(self.engine.level_in)
        self.meter_out["value"] = db(self.engine.level_out)
        self.root.after(50, self._poll_levels)

    # ---------- Update
    def _bg_update_check(self):
        try:
            info = check_for_update()
        except Exception:  # noqa: BLE001 – offline o. Ä.: still ignorieren
            return
        if info:
            self.root.after(0, lambda: self._show_update(*info))

    def _show_update(self, version, dl_url, page_url):
        self._update_info = (version, dl_url, page_url)
        self.upd_label.config(text=f"Neue Version {version} verfügbar.")
        self.upd_web.config(command=lambda: webbrowser.open(page_url))
        if not (getattr(sys, "frozen", False) and dl_url):
            self.upd_btn.pack_forget()
        self.upd_frame.grid(row=self.upd_row, column=0, columnspan=2, sticky="ew", pady=(0, 10))

    def do_update(self):
        version, dl_url, page_url = self._update_info
        self.upd_btn.config(state="disabled")
        self.engine.stop()

        def prog(p):
            self.root.after(0, lambda: self.upd_label.config(text=f"Lade Version {version} … {p:.0%}"))

        def work():
            try:
                install_update(dl_url, prog)
            except Exception as e:  # noqa: BLE001
                self.root.after(0, lambda: self._update_failed(e, page_url))
                return
            self.root.after(0, self.root.destroy)
        threading.Thread(target=work, daemon=True).start()

    def _update_failed(self, err, page_url):
        self.upd_btn.config(state="normal")
        self.upd_label.config(text="Update fehlgeschlagen.")
        if messagebox.askyesno("Update fehlgeschlagen",
                               f"{err}\n\nDie neue Version stattdessen im Browser herunterladen?"):
            webbrowser.open(page_url)

    def on_close(self):
        self.engine.stop()
        save_settings(self.s)
        self.root.destroy()


def main():
    if os.name == "nt":
        try:  # scharfe Schrift auf hochauflösenden Bildschirmen
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
