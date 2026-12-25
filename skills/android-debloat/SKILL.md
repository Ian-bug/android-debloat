---
name: android-debloat
description: Safely debloat an Android phone over ADB to improve speed, battery life, and privacy using curated bloatware lists (adl.muntashir.dev, MuntashirAkon/android-debloat-list, and androiddebloater.com). Make sure to use this skill whenever the user asks to debloat their Android phone, remove preinstalled bloatware or carrier apps, speed up a slow Android device by removing system apps, or clean up Android packages via ADB.
---

# Android Debloat

Safely inspect, back up, and debloat a connected Android phone over ADB using a token-saving filtered scan and a reusable web review panel.
Every removal is reversible for user `0`, every run creates a timestamped backup with an executable `restore.sh`, and no package is removed or disabled until the user explicitly approves the list (in chat or via `decisions.json` from the panel).

## Sources

Primary bloatlist:
- `https://github.com/MuntashirAkon/android-debloat-list` (JSON backend for `https://adl.muntashir.dev/`)

Secondary cross-check:
- `https://androiddebloater.com/bloatware?lang=en`

## Bundled Files

- `scripts/debloat_helper.py` — Python stdlib helper (+ `curl` fallback) with `fetch`, `info`, `scan`, `lazy`, `panel`, `backup`, and `apply`.
- `assets/panel_template.html` — self-contained single-file web panel template. Works both served by `debloat_helper.py panel` and standalone over `file://` (`scan.js` + drag-and-drop JSONs).

Lists are cached in `~/.cache/android-debloat/` (7-day TTL).

## Workflow

Follow these steps in order. Never skip backup or user approval.

### 1. Identify the phone via ADB

```bash
python3 <skill-dir>/scripts/debloat_helper.py info
```

If no authorized device is found, ask the user to enable **Developer Options -> USB Debugging**, connect the phone, and accept the RSA prompt.

Only search the web when `"unclear": true` (missing `marketname` or `marketname == model`). When clear, skip web search to save tokens.

### 2. Scan and filter to this phone (token-saving)

```bash
python3 <skill-dir>/scripts/debloat_helper.py scan --dir ./debloat-run
```

This writes `./debloat-run/scan.json`, `./debloat-run/scan.js`, and `./debloat-run/panel.html`, while printing only a compact summary (<2 KB) to stdout:
- `device`, `installed_count`, and counts for `delete`, `replace`, `caution`, `unlisted`, `unsafe`
- `needs_ai_description` — only package IDs that fell back to heuristic text

Critical core OS / HyperOS packages and `unsafe` entries are marked `locked: true` and refused by `apply`.

If `needs_ai_description` is non-empty, write concise, accurate descriptions for **only those package IDs** into `./debloat-run/descriptions.json`:

```json
{
  "com.example.pkg": {
    "label": "Example App",
    "description": "What this package does and whether removing it is safe."
  }
}
```

Then re-run `scan --dir ./debloat-run` so 100% of packages in the panel have specific descriptions and `needs_ai_description` becomes `[]`.

### Multi-language & Description Translation

The web panel ships built-in UI strings for `en`, `zh-TW`, `zh-CN`, `ja`, `ko`, `es`, `de`, and `fr`, and caches translated package descriptions globally in `~/.cache/android-debloat/i18n/<lang>.json` so future phones reuse them automatically.

To translate package `label`, `description`, and `warning` for a user's language (e.g. `zh-TW`, `zh-CN`, `ja`, `es`):

1. Run:
   ```bash
   python3 <skill-dir>/scripts/debloat_helper.py scan --dir ./debloat-run --lang zh-TW
   ```
   Pass `--offline` to reuse an existing `./debloat-run/scan.json` without needing the phone connected.
2. If `./debloat-run/untranslated.<lang>.json` is created, translate every entry's `label`, `description`, and `warning` into `./debloat-run/descriptions.<lang>.json` (keep technical terms like `ADB`, `WebView`, `RRO`, `VoLTE`, `Passkey`, `HyperOS` intact; for >50 packages, split into chunks and delegate to parallel `flash` subagents to keep main context lean).
3. Re-run `scan --dir ./debloat-run --lang <lang> --offline` to embed translations into `scan.json`/`scan.js`, delete the stale `untranslated.<lang>.json`, and update the global i18n cache.

### Lazy Mode (AI categorizes for you)

Use when the user wants **lazy mode**, clicks the **Lazy Mode** button in the web panel (which copies a language-aware prompt for the selected category), asks the AI to categorize packages, or asks *"what's worth deleting and what isn't?"* instead of reviewing one by one.

1. Generate a compact digest of unlocked packages (skips `CRITICAL_PROTECTED` and `unsafe`):
   ```bash
   python3 <skill-dir>/scripts/debloat_helper.py lazy --dir ./debloat-run
   ```
   Pass `--tier delete,replace` if the user wants only the safest quick wins.
2. Categorize every reviewed package for the identified phone and OS skin into 3 buckets:
   - `worth_delete` — telemetry, ads, duplicate/unused bloatware; safe and worthwhile to remove.
   - `optional` — depends on user habits (e.g. Android Auto, Mi Share, backup agents, cloud sync). Default is **keep**.
   - `keep` — useful features, zero-benefit removals, or anything risky (`"risk": "danger"` for break hazards).
3. Write `./debloat-run/lazy_plan.json` (each value is a short reason string or `{"reason": "...", "risk": "...", "i18n": {"<lang>": "..."}}`), then apply the plan to generate `decisions.json` and `review.json`:
   ```json
   {
     "mode": "uninstall",
     "worth_delete": {
       "com.example.ads": "Ad/telemetry daemon; safe and reduces background wakeups."
     },
     "optional": {
       "com.example.auto": "Keep if you use Android Auto."
     },
     "keep": {
       "com.example.camext": "Exposes HDR/Night/Bokeh to third-party camera apps."
     }
   }
   ```
   ```bash
   python3 <skill-dir>/scripts/debloat_helper.py lazy --dir ./debloat-run --apply-plan ./debloat-run/lazy_plan.json
   ```
4. **Always respond in the user's language** (matching the prompt's language or panel `lang`). Present a concise categorized summary table in chat (**Worth Deleting**, **Optional**, **Keep**) with one-line reasons, and include `i18n["<lang>"]` in `review.json` when non-English so the web panel badges match. Mention that the pre-filled choices and badges are also viewable in the web panel (`panel.html`).
5. **Wait for explicit user confirmation** before running `apply` (step 6). Let the user approve as-is (*"go ahead"*) or tweak (*"also delete X, keep Y"*).

### 3. Open the web review panel

Start the local panel server so the user can read each app one by one, flag apps to ask about, and send JSON back:

```bash
python3 <skill-dir>/scripts/debloat_helper.py panel --dir ./debloat-run --port 8765
```

Tell the user:
- Open `http://127.0.0.1:8765` (or `./debloat-run/panel.html` directly over `file://`).
- Drop/load `scan.json`, `descriptions.json`, or `decisions.json` anytime from the header or drag-and-drop.
- Use `K` (Keep), `D` (Delete), `A` (Ask AI), `ArrowLeft` / `ArrowRight` (navigate).
- Click **Review & Send JSON** to save `./debloat-run/decisions.json` (or click **Backup & Delete Selected Now** when using the local server).

### 4. Answer Ask AI questions (writes `ask_results.json`)

When the user asks about flagged packages (in chat or via `./debloat-run/questions.json`):
1. Explain clearly what each app does on the identified phone and whether it is safe to remove.
2. Write the answers into `./debloat-run/ask_results.json` so refreshing the web panel (or dropping the file) opens the **Ask AI Result** popup where the user can click **Keep** or **Delete** directly:
   ```json
   {
     "results": {
       "com.example.pkg": {
         "label": "Example App",
         "verdict": "keep",
         "answer": "What it does and why to keep/delete."
       }
     }
   }
   ```
   Use `"verdict": "delete"`, `"keep"`, or `"caution"`. Optional `"i18n": {"zh-TW": "..."}` provides localized popup text.
3. Also update `./debloat-run/descriptions.json` (or `descriptions.<lang>.json`) if the package lacked a good description.

### 5. Review `decisions.json` before applying (writes `review.json`)

When the user submits or shares `./debloat-run/decisions.json`:
1. **Always review every package in both `"delete"` and `"keep"`** for the identified phone model and OS skin before running `apply`:
   - For `"delete"`: check for bootloop hazards, broken core features (calls, banking/Play Integrity, Wi-Fi, camera extensions, keyboard/WebView), or packages that contradict what the user wants.
   - For `"keep"`: check for bloatware, telemetry, ads, or unused preloads the user may have kept out of misunderstanding — mark them `"risk": "safe", "recommend": "delete"` so the panel offers a one-click **Switch to Delete**.
2. Write `./debloat-run/review.json` with an explicit verdict for reviewed `"delete"` items (including confirmed safe ones) and any `"keep"` items that are actually good to remove:
   ```json
   {
     "reviews": {
       "com.example.safe": {
         "risk": "safe",
         "reason": "Actually safe to remove on this phone; no core dependency."
       },
       "com.example.risky": {
         "risk": "danger",
         "reason": "Why removing this package can break the phone or feature."
       }
     }
   }
   ```
   Use `"risk": "safe"` (green `SAFE` marker), `"caution"` (amber `WARN` marker), or `"danger"` (red `RISK` marker). Optional `"i18n": {"zh-TW": "..."}` localizes the callout.
3. Tell the user to refresh the panel (or drop `review.json`) to inspect the marked packages and switch risky ones to **Keep**. Do **not** run `apply` until the user confirms after review.

### 6. Back up and apply from `decisions.json`

Once the user submits or confirms `./debloat-run/decisions.json`:

```bash
python3 <skill-dir>/scripts/debloat_helper.py apply \
  --from-json ./debloat-run/decisions.json \
  --out-dir ./debloat-backups
```

`apply` automatically:
- Strips any package in `CRITICAL_PROTECTED` or `unsafe`.
- Creates a fresh timestamped backup directory (`device_info.json`, `packages_all.txt`, `packages_disabled.txt`) if `--backup-dir` is omitted.
- Writes `decisions_applied.json`, `packages_removed_this_run.txt`, and executable `restore.sh` **before** running `adb`.
- Runs `pm uninstall --user 0` (or `pm disable-user --user 0` if `mode` is `"disable"`).
- Logs per-package results to `run_log.json`.

### 7. Report results and recovery

Report:
- Succeeded, failed, and skipped-protected counts (with exact errors for any failures).
- Exact `<backup_dir>` and `<backup_dir>/restore.sh`.
- Undo command: `bash <backup_dir>/restore.sh` (or `adb shell cmd package install-existing <pkg>` / `adb shell pm enable --user 0 <pkg>`).
- Suggest rebooting the phone to verify everything works smoothly.
