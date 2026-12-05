# Hinter der Tür 🚪

Kleine Windows-App, die deine Stimme in Discord (oder jedem anderen Voice-Chat) so klingen lässt,
als stündest du hinter einer geschlossenen Tür: dumpf, etwas leiser, mit dem Hall des Zimmers dahinter.

![Screenshot](assets/screenshot.png)

Hörprobe: [assets/hoerprobe.mp3](assets/hoerprobe.mp3) (Original → Holztür → Dicke Tür → Badezimmer)

## Einrichten (einmalig)

1. **VB-Cable installieren** (kostenloses virtuelles Mikrofon): https://vb-audio.com/Cable/
   ZIP entpacken, `VBCABLE_Setup_x64.exe` per Rechtsklick **als Administrator** ausführen, PC neu starten.
   Prüfen, ob Windows danach noch deine normalen Lautsprecher als Standard-Wiedergabegerät nutzt.
2. **`HinterDerTuer.exe`** unter [Releases](../../releases/latest) herunterladen und starten.
   Falls Windows SmartScreen warnt: „Weitere Informationen“ → „Trotzdem ausführen“ (die EXE ist nicht signiert).
3. In der App: dein **Mikrofon** wählen und als **Ausgabe** „CABLE Input“ (wird automatisch vorgewählt) → **Start**.
4. In **Discord**: Einstellungen → Sprache & Video → **Eingabegerät = „CABLE Output (VB-Audio Virtual Cable)“**.
   Dort außerdem **Rauschunterdrückung, Echounterdrückung und automatische Verstärkung ausschalten**,
   sonst filtert Discord den Effekt teilweise wieder weg.
   Mit „Mikrofontest“ in Discord kannst du dich selbst hören.

## Bedienung

- **Tür ist ZU / OFFEN**: schaltet den Effekt weich ein und aus (offen = normale Stimme).
- **Vorlagen**: Holztür, Dicke Tür, Badezimmer, Nebenzimmer.
- **Regler**: Dumpfheit (Tiefpass), Raumhall, Raumgröße, Türklang, Lautstärke.
- **Mithören**: schickt den Effekt zusätzlich auf deine Lautsprecher/Kopfhörer.
- Knackt oder stottert es: oben einen anderen **Audio-Treiber** wählen (DirectSound, MME oder WASAPI).
- Einstellungen werden in `%APPDATA%\HinterDerTuer\settings.json` gespeichert.

## Updates

Die App prüft beim Start, ob es auf GitHub ein neueres Release gibt, und bietet dann „Jetzt aktualisieren“ an.

**Neue Version veröffentlichen:** `VERSION` in `app.py` erhöhen, pushen, dann unter
*Actions → Build & Release → Run workflow* starten. Der Workflow baut die EXE und legt das Release an.

## Aus dem Quellcode starten

```
pip install -r requirements.txt
python app.py
```
