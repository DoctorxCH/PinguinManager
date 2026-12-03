**English** · [Deutsch](README.de.md)

# PinguinManager

**Windows-inspired Task Manager, Performance Monitor & Logical Storage Analyzer for Linux (GTK4 + Libadwaita).**

Created by **Martin Kurka ([DoctorxCH](https://github.com/DoctorxCH/PinguinManager))**

---

## Features

- **Processes**: Sortable live table with Task Manager heat-map cells, app grouping, search, End Task (`SIGTERM`), Force Kill (`SIGKILL`), Process Tree termination, and Open File Location.
- **Performance**: Two-pane Task Manager layout with live sparklines (CPU, Memory, Disk, Network, optional GPU), 60-second scrolling grid charts, per-core bars, and stacked memory composition.
- **Storage ("This PC" & Where is space used?)**:
  - Clickable drive cards with capacity bars
  - **Folder Explorer**: TreeSize-style drill-down with breadcrumbs and inline share bars
  - **Largest Folders & Files**: Ranked biggest space hogs without redundant wrapper chains
  - **Logical Breakdown**: Categorizes Downloads, Media, Documents/Projects, Games/Apps, Caches, Containers/VMs, and Trash, with safe `gio trash` support.
- **Startup & System**: Manage XDG autostart entries and inspect hardware/OS specifications.

---

## Installation

```bash
./install.sh
```

Launch via your application menu or run `pinguin-manager` in a terminal. To uninstall: `./uninstall.sh`.
