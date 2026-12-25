<div align="center">

# android-debloat

**Safely debloat Android phones over ADB — with an agent skill, local web review panel, and automatic backups.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/Dependencies-stdlib%20only-2ea44f)](#requirements)
[![npx skills](https://img.shields.io/badge/npx-skills-000000?logo=npm&logoColor=white)](#install)
[![Tested On](https://img.shields.io/badge/Tested-POCO%20X6%20Pro%205G-FF6900?logo=xiaomi&logoColor=white)](#tested-on)

[Features](#features) • [Workflow](#workflow) • [Install](#install) • [CLI Usage](#cli-usage) • [Safety & Restore](#safety--restore) • [Languages](#languages)

</div>

---

## Features

| Feature | What it does |
| :--- | :--- |
| **Token-saving scan** | Filters bloatware lists to only packages installed on your phone and prints a compact summary (<2 KB). |
| **Zero-dependency web panel** | Single-file Material 3 Expressive HTML template (`assets/panel_template.html`) with Light/Dark themes (`light-dark()`), native `<dialog>` & `popover` snackbars, served locally or opened over `file://` with drag-and-drop JSONs. |
| **Lazy Mode** | Pick any category tab in the web panel and hit **Lazy Mode** to copy a language-aware AI review prompt, or run `debloat_helper.py lazy` directly. AI groups packages into **Worth Deleting**, **Optional**, and **Keep**, writes `decisions.json` + `review.json` (with `i18n`), and replies in your language. |
| **Ask AI & Review loop** | Queue questions into `questions.json`, review answers in the **Ask AI Result** popup (`ask_results.json`), and get a pre-apply AI review (`review.json`) covering **both** `delete` and `keep`. |
| **Reversible & backed up** | Creates a timestamped backup with an executable `restore.sh` before every run. Uses `pm uninstall --user 0` with automatic `pm disable-user --user 0` fallback when an OS blocks uninstall (`[-1000]`). |
| **Live progress & rescan** | Animated NDJSON streaming popup (`/api/execute-stream`), in-panel **↻ Refresh** rescan, and post-run reboot button (`/api/reboot`). |
| **Multi-language UI** | Built-in interface translations for 8 languages plus globally cached description translations. |

## Bloatware Sources

- **[MuntashirAkon/android-debloat-list](https://github.com/MuntashirAkon/android-debloat-list)** — JSON backend for [adl.muntashir.dev](https://adl.muntashir.dev/)
- **[androiddebloater.com](https://androiddebloater.com/bloatware?lang=en)** — secondary cross-check

Lists are cached in `~/.cache/android-debloat/` with a 7-day TTL.

## Workflow

```mermaid
flowchart LR
  A["1. ADB Info"] --> B["2. Filtered Scan"]
  B --> C["3. Web Review Panel"]
  C -->|"Ask AI"| D["questions.json → ask_results.json"]
  D --> C
  C -->|"Send Result"| E["AI Review (review.json)"]
  E --> F["4. Backup + restore.sh"]
  F --> G["5. Apply & Optional Reboot"]
```

## Tested On

| Device | Android | OS |
| :--- | :--- | :--- |
| **POCO X6 Pro 5G** | Android 16 | HyperOS OS3.0 |

## Requirements

- **Python 3.8+** (standard library only)
- **`adb`** (Android Platform Tools) with **USB Debugging** enabled on the phone
- **`curl`** *(optional fallback for sources with strict HTTP headers)*

## Install

### Using `npx skills` *(recommended)*

```bash
npx skills add Ian-bug/android-debloat
```

Or install the skill directly:

```bash
npx skills add Ian-bug/android-debloat --skill android-debloat
```

### Manual Install

```bash
git clone https://github.com/Ian-bug/android-debloat.git
ln -s "$(pwd)/android-debloat/skills/android-debloat" ~/.gemini/config/skills/android-debloat
```

Then ask your agent: *"debloat my Android phone"*.

## CLI Usage

```bash
# 1. Identify connected phone
python3 skills/android-debloat/scripts/debloat_helper.py info

# 2. Scan & filter packages (writes scan.json, scan.js, panel.html)
python3 skills/android-debloat/scripts/debloat_helper.py scan --dir ./debloat-run

# Optional: localize package descriptions offline
python3 skills/android-debloat/scripts/debloat_helper.py scan --dir ./debloat-run --lang zh-TW --offline

# Optional: Lazy Mode digest for AI categorization (Worth Deleting / Optional / Keep)
python3 skills/android-debloat/scripts/debloat_helper.py lazy --dir ./debloat-run
python3 skills/android-debloat/scripts/debloat_helper.py lazy --dir ./debloat-run --apply-plan ./debloat-run/lazy_plan.json

# 3. Launch local review panel
python3 skills/android-debloat/scripts/debloat_helper.py panel --dir ./debloat-run --port 8765

# 4. Back up and apply approved decisions.json
python3 skills/android-debloat/scripts/debloat_helper.py apply \
  --from-json ./debloat-run/decisions.json \
  --out-dir ./debloat-backups
```

### Panel Keyboard Shortcuts

| Key | Action |
| :---: | :--- |
| `K` | Mark **Keep** |
| `D` | Mark **Delete** |
| `A` | Flag **Ask AI** |
| `←` / `→` | Previous / next package |

## Safety & Restore

> [!IMPORTANT]
> Core OS / HyperOS packages (`CRITICAL_PROTECTED`) and `unsafe` entries are locked in the panel and stripped automatically by `apply`. No package is removed until you approve it.

Every run creates a timestamped backup directory containing `device_info.json`, `packages_all.txt`, `packages_disabled.txt`, `run_log.json`, and an executable `restore.sh`:

```bash
# Restore everything removed/disabled in a run
bash ./debloat-backups/backup-<model>-<timestamp>/restore.sh
```

Or restore individual packages manually:

```bash
adb shell cmd package install-existing <package-name>   # if uninstalled
adb shell pm enable --user 0 <package-name>             # if disabled
```

## Languages

Built-in panel UI translations:

`en` • `zh-TW` • `zh-CN` • `ja` • `ko` • `es` • `de` • `fr`

Translated package descriptions are cached in `~/.cache/android-debloat/i18n/<lang>.json` so future scans reuse them automatically.

## Project Structure

```text
skills/
└── android-debloat/
    ├── SKILL.md                     # Agent skill instructions
    ├── scripts/
    │   └── debloat_helper.py        # ADB scan, backup, apply, and panel server
    └── assets/
        └── panel_template.html      # Standalone web review panel template
```

Local run outputs (`runs/`, `debloat-run/`) and device backups (`debloat-backups/`) are gitignored so personal device IDs and package dumps are never committed.

## Credits

- [MuntashirAkon/android-debloat-list](https://github.com/MuntashirAkon/android-debloat-list)
- [androiddebloater.com](https://androiddebloater.com/bloatware?lang=en)

## License

Released under the [MIT License](LICENSE).
