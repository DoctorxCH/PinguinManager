[English](README.md) · **Deutsch**

# PinguinManager

**Task-Manager, Leistungsmonitor & logische Speicheranalyse für Linux — mit gewohntem Windows-Feeling.**

PinguinManager ist eine moderne **GTK4 + Libadwaita**-Desktop-App, die Windows-Task-Manager-Ergonomie (Prozesse, Live-Leistungsdiagramme, Autostart) mit einer TreeSize-/Dieser-PC-artigen Speicheranalyse verbindet.

Erstellt von **Martin Kurka ([DoctorxCH](https://github.com/DoctorxCH/PinguinManager))**

---

## Funktionen

- **Prozesse (Task-Manager-Stil)**
  - Sortierbare Live-Tabelle mit farblich hervorgehobener CPU- & RAM-Last (Heat-Map)
  - Suche nach Name, PID, Benutzer oder Befehl + Umschalter „Nach App gruppieren“ & „Systemprozesse“
  - **Task beenden** (`SIGTERM`), **Sofort beenden** (`SIGKILL`), **Prozessbaum beenden**, Dateipfad öffnen & Details
- **Leistung (Live-Diagramme)**
  - Zweigeteilte Ansicht mit Live-Sparklines links (CPU, Arbeitsspeicher, Datenträger, Netzwerk, optional GPU)
  - Scrollende 60-Sekunden-Verlaufsdiagramme mit Raster, Auslastung pro logischem Kern, RAM-Zusammensetzung und Telemetrie-Karten
- **Speicherplatz („Dieser PC“ + Wo steckt was?)**
  - Laufwerke & Partitionen oben mit farbigen Füllbalken — Klick startet den Scan
  - **Ordner-Explorer**: Hierarchisches Drill-Down mit Breadcrumb-Navigation und Balkenanteil
  - **Größte Ordner & Dateien (nacheinander)**: Sortierte Rangliste der größten Speicherfresser ohne verschachtelte Duplikate
  - **Wo steckt was? (Logisch)**: Automatische Aufteilung in Spiele/Apps, Downloads, Medien, Dokumente/Projekte, Caches, Container/VMs und Papierkorb
  - Sicher in den Papierkorb verschieben (`gio trash`) oder direkt im Dateimanager öffnen
- **Autostart & System**
  - XDG-Autostart-Apps ein-/ausschalten und Systemübersicht (CPU, RAM, Kernel, Desktop)

---

## Installation

```bash
./install.sh
```

Danach kannst du **PinguinManager** direkt über das Anwendungsmenü oder per Terminal (`pinguin-manager`) starten.
Zum Entfernen:

```bash
./uninstall.sh
```
