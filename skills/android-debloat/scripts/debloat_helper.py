#!/usr/bin/env python3
"""Fetch bloatlists, identify Android device via ADB, filter/scan, serve panel, backup, and debloat."""

import argparse
import html
import json
import mimetypes
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
TEMPLATE_PATH = SKILL_DIR / "assets" / "panel_template.html"

CACHE_DIR = Path.home() / ".cache" / "android-debloat"
I18N_CACHE_DIR = CACHE_DIR / "i18n"
CACHE_TTL_SECONDS = 7 * 24 * 3600
MUNTASHIR_BASE = "https://raw.githubusercontent.com/MuntashirAkon/android-debloat-list/master"
MUNTASHIR_FILES = ("aosp.json", "carrier.json", "google.json", "misc.json", "oem.json")
ANDROID_DEBLOATER_URL = "https://androiddebloater.com/bloatware?lang=en"
REMOVAL_TIERS = ("delete", "replace", "caution", "unlisted", "unsafe")

PROP_KEYS = {
    "manufacturer": "ro.product.manufacturer",
    "brand": "ro.product.brand",
    "model": "ro.product.model",
    "marketname": "ro.product.marketname",
    "device": "ro.product.device",
    "product": "ro.product.name",
    "hardware": "ro.hardware",
    "platform": "ro.board.platform",
    "android_version": "ro.build.version.release",
    "sdk": "ro.build.version.sdk",
    "build_id": "ro.build.display.id",
    "miui": "ro.miui.ui.version.name",
    "hyperos": "ro.mi.os.version.name",
    "oneui": "ro.build.version.oneui",
    "coloros": "ro.build.version.oplusrom",
}

CRITICAL_PROTECTED = {
    "android",
    "com.miui.securitycenter",
    "com.miui.securitycore",
    "com.miui.securityadd",
    "com.android.updater",
    "com.xiaomi.finddevice",
    "com.miui.rom",
    "com.miui.system",
    "com.miui.core",
    "com.lbe.security.miui",
    "com.mi.android.globallauncher",
    "com.android.systemui",
    "com.android.settings",
    "com.android.phone",
    "com.android.shell",
    "com.google.android.gms",
    "com.google.android.gsf",
    "com.google.android.permissioncontroller",
    "com.google.android.packageinstaller",
    "com.miui.global.packageinstaller",
}


def run_cmd(args, check=False):
    return subprocess.run(args, capture_output=True, text=True, check=check)


def fetch_url_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        # Fallback to curl for hosts with >100 response headers (e.g. androiddebloater.com).
        res = run_cmd(["curl", "-sSL", "-m", "30", "-A", "Mozilla/5.0", url], check=True)
        return res.stdout


def parse_android_debloater_html(raw_html):
    entries = {}
    row_re = re.compile(r"<tr\b([^>]+)>", re.IGNORECASE)
    attr_re = re.compile(r'data-(name|package|brand|safety|status|votes)="([^"]*)"')
    for m in row_re.finditer(raw_html):
        attrs = {k: html.unescape(v) for k, v in attr_re.findall(m.group(1))}
        pkg = attrs.get("package", "").strip()
        if not pkg:
            continue
        entries[pkg] = {
            "id": pkg,
            "label": attrs.get("name", ""),
            "brand": attrs.get("brand", ""),
            "safety": attrs.get("safety", "unknown").lower(),
            "votes": attrs.get("votes", "0"),
            "source": "androiddebloater.com",
        }
    return entries


def cache_fresh(path):
    return path.exists() and (time.time() - path.stat().st_mtime) < CACHE_TTL_SECONDS


def load_bloatlists(refresh=False):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    muntashir_cache = CACHE_DIR / "muntashir.json"
    ad_cache = CACHE_DIR / "androiddebloater.json"

    if refresh or not cache_fresh(muntashir_cache):
        merged = {}
        for filename in MUNTASHIR_FILES:
            items = json.loads(fetch_url_text(f"{MUNTASHIR_BASE}/{filename}"))
            category = filename.removesuffix(".json")
            for item in items:
                pkg = item.get("id")
                if not pkg:
                    continue
                merged[pkg] = {
                    "id": pkg,
                    "label": item.get("label", ""),
                    "description": item.get("description", ""),
                    "removal": item.get("removal", "caution"),
                    "warning": item.get("warning", ""),
                    "dependencies": item.get("dependencies", []),
                    "required_by": item.get("required_by", []),
                    "suggestions": item.get("suggestions", ""),
                    "category": category,
                    "source": "MuntashirAkon/android-debloat-list",
                }
        muntashir_cache.write_text(json.dumps(merged, indent=2), encoding="utf-8")

    if refresh or not cache_fresh(ad_cache):
        try:
            ad_data = parse_android_debloater_html(fetch_url_text(ANDROID_DEBLOATER_URL))
        except Exception as exc:
            print(f"warn: androiddebloater.com fetch failed: {exc}", file=sys.stderr)
            ad_data = json.loads(ad_cache.read_text(encoding="utf-8")) if ad_cache.exists() else {}
        ad_cache.write_text(json.dumps(ad_data, indent=2), encoding="utf-8")

    muntashir = json.loads(muntashir_cache.read_text(encoding="utf-8"))
    ad_list = json.loads(ad_cache.read_text(encoding="utf-8"))
    return muntashir, ad_list


def ensure_adb_device():
    res = run_cmd(["adb", "devices"])
    if res.returncode != 0:
        raise RuntimeError(f"adb failed: {res.stderr.strip() or res.stdout.strip()}")
    devices = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    if not devices:
        raise RuntimeError(
            "No authorized ADB device found. Enable USB debugging and authorize this computer."
        )
    return devices


def compute_oem_tags(info):
    tags = []
    for key in ("manufacturer", "brand", "hardware", "platform"):
        val = (info.get(key) or "").strip().lower()
        if val and val not in tags:
            tags.append(val)
    if info.get("miui") and "miui" not in tags:
        tags.append("miui")
    if info.get("hyperos") and "hyperos" not in tags:
        tags.append("hyperos")
    if info.get("oneui") and "oneui" not in tags:
        tags.append("oneui")
    if info.get("coloros") and "coloros" not in tags:
        tags.append("coloros")
    if any(x.startswith("mt") for x in (info.get("hardware", "").lower(), info.get("platform", "").lower())):
        if "mediatek" not in tags:
            tags.append("mediatek")
    return tags


def get_device_info():
    devices = ensure_adb_device()
    info = {"serial": devices[0], "all_devices": devices}
    for key, prop in PROP_KEYS.items():
        res = run_cmd(["adb", "shell", "getprop", prop])
        info[key] = res.stdout.strip()
    model = info.get("model", "")
    marketname = info.get("marketname", "")
    info["unclear"] = (not marketname) or (marketname.strip().lower() == model.strip().lower())
    info["oem_tags"] = compute_oem_tags(info)
    info["search_query"] = " ".join(
        p for p in [info.get("manufacturer"), info.get("brand"), model, info.get("device")] if p
    ).strip()
    return info


def list_packages(extra_flags=()):
    res = run_cmd(["adb", "shell", "pm", "list", "packages", *extra_flags], check=True)
    return sorted(
        line.removeprefix("package:").strip()
        for line in res.stdout.splitlines()
        if line.startswith("package:")
    )


def sanitize_slug(text):
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", text).strip("-") or "device"


def derive_label(pkg):
    parts = [p for p in pkg.split(".") if p and p not in ("com", "android", "google", "org", "net", "apps")]
    tail = parts[-2:] if len(parts) >= 2 else parts[-1:] or [pkg]
    return " ".join(w.replace("_", " ").replace("-", " ").title() for w in tail)


def fallback_description(pkg, label, is_system, ad_meta):
    if ad_meta:
        brand = ad_meta.get("brand") or "Android"
        safety = ad_meta.get("safety") or "unknown"
        return f"Listed on androiddebloater.com ({brand}) with crowd safety rating: {safety}."
    if "overlay" in pkg or pkg.endswith("_rro") or ".rro." in pkg:
        return f"Runtime Resource Overlay (RRO) for {label}. Customizes UI layout, theme, or device configuration. Keep unless verified unused."
    if pkg.startswith("com.mediatek."):
        return f"MediaTek chipset/platform service ({label}). Usually supports hardware, modem, Wi-Fi, or driver functions. Verify before removing."
    if pkg.startswith(("com.qualcomm.", "com.qti.")):
        return f"Qualcomm chipset/platform service ({label}). Usually supports hardware, modem, or driver functions. Verify before removing."
    if is_system:
        return f"Unlisted system package ({label}). Not in curated bloatlists; keep until its purpose on this phone is confirmed."
    return f"Installed user/preloaded package ({label}). Not in curated bloatlists; review before removing."


def load_custom_descriptions(path):
    if not path or not Path(path).exists():
        return {}
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {}
    out = {}
    for pkg, val in raw.items():
        if isinstance(val, str):
            out[pkg] = {"description": val.strip()}
        elif isinstance(val, dict):
            out[pkg] = {k: v for k, v in val.items() if k in ("label", "description", "removal", "warning")}
    return out


def apply_custom_descriptions(report, custom_descs):
    if not custom_descs:
        return report
    needs = []
    for tier in REMOVAL_TIERS:
        for entry in report.get("packages", {}).get(tier, []):
            c = custom_descs.get(entry["id"])
            if c:
                if c.get("description"):
                    entry["description"] = c["description"].strip()
                    entry["desc_source"] = "custom"
                if c.get("label"):
                    entry["label"] = c["label"].strip()
                if c.get("warning") and not entry.get("warning"):
                    entry["warning"] = c["warning"].strip()
            if entry.get("desc_source") == "heuristic":
                needs.append(entry["id"])
    report["needs_ai_description"] = sorted(set(needs))
    return report


def load_decisions_file(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return {"mode": "uninstall", "delete": [str(x).strip() for x in raw if str(x).strip()], "keep": [], "ask": []}
    if not isinstance(raw, dict):
        raise ValueError("decisions JSON must be an object or array of package IDs")
    mode = raw.get("mode", "uninstall")
    if mode not in ("uninstall", "disable"):
        mode = "uninstall"
    return {
        "mode": mode,
        "delete": sorted({str(x).strip() for x in raw.get("delete", []) if str(x).strip()}),
        "keep": sorted({str(x).strip() for x in raw.get("keep", []) if str(x).strip()}),
        "ask": raw.get("ask", []),
    }


def parse_lang_arg(raw):
    if not raw:
        return []
    out = []
    for part in str(raw).split(","):
        lang = part.strip()
        if lang and lang.lower() != "en" and re.match(r"^[A-Za-z0-9_-]+$", lang) and lang not in out:
            out.append(lang)
    return out


def sync_and_load_i18n(run_dir=None, requested_langs=None):
    I18N_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    req_langs = parse_lang_arg(",".join(requested_langs)) if isinstance(requested_langs, (list, tuple, set)) else parse_lang_arg(requested_langs)
    langs = set(req_langs)

    # Discover cached languages
    for p in I18N_CACHE_DIR.glob("*.json"):
        lang = p.stem
        if lang and lang.lower() != "en" and re.match(r"^[A-Za-z0-9_-]+$", lang):
            langs.add(lang)

    # Discover run_dir drop-in descriptions.<lang>.json
    run_files = {}
    if run_dir:
        rd = Path(run_dir)
        for p in rd.glob("descriptions.*.json"):
            m = re.match(r"^descriptions\.([A-Za-z0-9_-]+)\.json$", p.name)
            if not m:
                continue
            lang = m.group(1)
            if lang.lower() == "en":
                continue
            langs.add(lang)
            run_files[lang] = p

    i18n_maps = {}
    for lang in sorted(langs):
        cache_path = I18N_CACHE_DIR / f"{lang}.json"
        cached = load_custom_descriptions(cache_path) if cache_path.exists() else {}
        local = load_custom_descriptions(run_files[lang]) if lang in run_files else {}
        merged = {**cached}
        if local:
            for pkg, entry in local.items():
                if pkg in merged:
                    merged[pkg] = {**merged[pkg], **{k: v for k, v in entry.items() if v}}
                else:
                    merged[pkg] = dict(entry)
            cache_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
        i18n_maps[lang] = merged
    return i18n_maps


def attach_i18n_to_report(report, i18n_maps, requested_langs=None):
    req_langs = parse_lang_arg(",".join(requested_langs)) if isinstance(requested_langs, (list, tuple, set)) else parse_lang_arg(requested_langs)
    active_langs = sorted(set(i18n_maps.keys()) | set(req_langs))
    untranslated_counts = {lang: 0 for lang in active_langs}
    has_any = {lang: False for lang in active_langs}

    for tier in REMOVAL_TIERS:
        for entry in report.get("packages", {}).get(tier, []):
            pkg = entry["id"]
            i18n_obj = {}
            for lang in active_langs:
                lmap = i18n_maps.get(lang, {})
                c = lmap.get(pkg)
                if c and (c.get("description") or "").strip():
                    i18n_obj[lang] = {
                        "label": (c.get("label") or entry["label"]).strip(),
                        "description": c["description"].strip(),
                        "warning": (c.get("warning") or "").strip(),
                    }
                    has_any[lang] = True
                else:
                    untranslated_counts[lang] += 1
            entry["i18n"] = i18n_obj

    available_langs = ["en"] + [lang for lang in active_langs if has_any.get(lang) or lang in req_langs]
    report["available_langs"] = available_langs
    report["untranslated_counts"] = {lang: untranslated_counts[lang] for lang in available_langs if lang != "en"}
    return report


def export_untranslated_files(run_dir, report, requested_langs):
    rd = Path(run_dir)
    untranslated_info = {}
    for lang in parse_lang_arg(requested_langs):
        missing = {}
        for tier in REMOVAL_TIERS:
            for entry in report.get("packages", {}).get(tier, []):
                if not entry.get("i18n", {}).get(lang, {}).get("description"):
                    rec = {
                        "label": entry["label"],
                        "description": entry["description"],
                    }
                    if entry.get("warning"):
                        rec["warning"] = entry["warning"]
                    missing[entry["id"]] = rec
        out_path = rd / f"untranslated.{lang}.json"
        if missing:
            out_path.write_text(json.dumps(missing, indent=2, ensure_ascii=False), encoding="utf-8")
            untranslated_info[lang] = {"count": len(missing), "path": str(out_path)}
        else:
            if out_path.exists():
                out_path.unlink()
            untranslated_info[lang] = {"count": 0, "path": None}
    return untranslated_info


def write_scan_bundle(run_dir, report):
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    (run_dir / "scan.json").write_text(text, encoding="utf-8")
    (run_dir / "scan.js").write_text(f"window.DEBLOAT_SCAN = {text};\n", encoding="utf-8")
    panel_dst = run_dir / "panel.html"
    if TEMPLATE_PATH.exists():
        shutil.copyfile(TEMPLATE_PATH, panel_dst)


def create_backup(out_dir, info=None, packages=None, mode="uninstall"):
    info = info or get_device_info()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    slug = sanitize_slug(info.get("model") or info.get("device") or "device")
    backup_dir = Path(out_dir) / f"backup-{slug}-{ts}"
    suffix = 1
    while backup_dir.exists():
        backup_dir = Path(out_dir) / f"backup-{slug}-{ts}-{suffix}"
        suffix += 1
    backup_dir.mkdir(parents=True, exist_ok=False)

    all_pkgs = list_packages(["--user", "0"])
    disabled_pkgs = list_packages(["-d", "--user", "0"])

    (backup_dir / "device_info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    (backup_dir / "packages_all.txt").write_text("\n".join(all_pkgs) + "\n", encoding="utf-8")
    (backup_dir / "packages_disabled.txt").write_text(
        "\n".join(disabled_pkgs) + ("\n" if disabled_pkgs else ""), encoding="utf-8"
    )
    if packages:
        (backup_dir / "packages_planned.txt").write_text("\n".join(packages) + "\n", encoding="utf-8")
        write_restore_script(backup_dir, packages, mode)
    return backup_dir, len(all_pkgs), len(disabled_pkgs)


def write_restore_script(backup_dir, packages, mode, mode_map=None):
    lines = ["#!/usr/bin/env bash", "set -u", ""]
    for pkg in packages:
        pkg_mode = (mode_map or {}).get(pkg, mode)
        if pkg_mode == "disable":
            lines.append(f"adb shell pm enable --user 0 {pkg}")
        else:
            lines.append(f"adb shell cmd package install-existing {pkg}")
    lines.append("")
    script = backup_dir / "restore.sh"
    script.write_text("\n".join(lines), encoding="utf-8")
    script.chmod(0o755)
    return script


def filter_protected(packages, unsafe_set=None):
    blocked_ref = set(CRITICAL_PROTECTED) | (set(unsafe_set) if unsafe_set else set())
    allowed, skipped = [], []
    for pkg in sorted(set(packages)):
        if pkg in blocked_ref:
            skipped.append(pkg)
        else:
            allowed.append(pkg)
    return allowed, skipped


def execute_apply(backup_dir, packages, mode="uninstall", unsafe_set=None, decisions_raw=None, on_event=None):
    backup_dir = Path(backup_dir)
    pkg_all_path = backup_dir / "packages_all.txt"
    if not pkg_all_path.exists():
        raise RuntimeError(f"Backup missing packages_all.txt in {backup_dir}. Run backup first.")
    ensure_adb_device()

    installed_set = {line.strip() for line in pkg_all_path.read_text(encoding="utf-8").splitlines() if line.strip()}
    allowed_raw, skipped = filter_protected(packages, unsafe_set=unsafe_set)
    allowed = [pkg for pkg in allowed_raw if pkg in installed_set]
    skipped_not_installed = [pkg for pkg in allowed_raw if pkg not in installed_set]
    if decisions_raw is not None:
        (backup_dir / "decisions_applied.json").write_text(
            json.dumps(decisions_raw, indent=2), encoding="utf-8"
        )
    (backup_dir / "packages_removed_this_run.txt").write_text(
        "\n".join(allowed) + ("\n" if allowed else ""), encoding="utf-8"
    )
    write_restore_script(backup_dir, allowed, mode)

    results = []
    applied_modes = {}
    total = len(allowed)
    for idx, pkg in enumerate(allowed, 1):
        if on_event:
            on_event({"stage": "progress", "index": idx, "total": total, "package": pkg, "status": "running"})
        pkg_mode = mode
        if pkg_mode == "disable":
            cmd = ["adb", "shell", "pm", "disable-user", "--user", "0", pkg]
        else:
            cmd = ["adb", "shell", "pm", "uninstall", "--user", "0", pkg]
        res = run_cmd(cmd)
        stdout = res.stdout.strip()
        stderr = res.stderr.strip()
        # HyperOS blocks uninstall on some OEM preloads with DELETE_FAILED_INTERNAL_ERROR (-1000).
        if res.returncode != 0 and pkg_mode == "uninstall" and "[-1000]" in f"{stdout} {stderr}":
            fb = run_cmd(["adb", "shell", "pm", "disable-user", "--user", "0", pkg])
            if fb.returncode == 0:
                res = fb
                pkg_mode = "disable"
                stdout = "disabled (uninstall blocked -1000)"
                stderr = ""
        applied_modes[pkg] = pkg_mode
        item = {
            "package": pkg,
            "mode": pkg_mode,
            "ok": res.returncode == 0,
            "stdout": stdout,
            "stderr": stderr,
        }
        results.append(item)
        if on_event:
            on_event(
                {
                    "stage": "progress",
                    "index": idx,
                    "total": total,
                    "package": pkg,
                    "status": "ok" if item["ok"] else "fail",
                    "detail": item["stdout"] or item["stderr"],
                }
            )

    # Regenerate restore.sh with per-package actual mode so -1000 fallbacks use pm enable.
    write_restore_script(backup_dir, [r["package"] for r in results if r["ok"]], mode, mode_map=applied_modes)
    (backup_dir / "run_log.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    ok_count = sum(1 for r in results if r["ok"])
    return {
        "backup_dir": str(backup_dir),
        "restore_script": str(backup_dir / "restore.sh"),
        "mode": mode,
        "ok": ok_count,
        "failed": len(results) - ok_count,
        "skipped_protected": skipped,
        "skipped_not_installed": skipped_not_installed,
        "results": results,
    }


def build_scan_report(info, muntashir, ad_list, user0, system, disabled, custom_descs):
    buckets = {tier: [] for tier in REMOVAL_TIERS}
    needs_ai_description = []

    for pkg in sorted(user0):
        meta = muntashir.get(pkg)
        ad_meta = ad_list.get(pkg)
        custom = custom_descs.get(pkg, {})
        is_system = pkg in system
        is_disabled = pkg in disabled

        if meta:
            tier = meta.get("removal", "caution")
            if tier not in ("delete", "replace", "caution", "unsafe"):
                tier = "caution"
            label = (custom.get("label") or meta.get("label") or derive_label(pkg)).strip()
            description = (meta.get("description") or "").strip()
            desc_source = "curated" if description else ""
            if custom.get("description"):
                description = custom["description"].strip()
                desc_source = "custom"
            if not description:
                description = fallback_description(pkg, label, is_system, ad_meta)
                desc_source = "heuristic"
            warning = (meta.get("warning") or custom.get("warning") or "").strip()
            category = meta.get("category", "oem")
            deps = meta.get("dependencies", [])
            req_by = meta.get("required_by", [])
            source = meta.get("source", "MuntashirAkon/android-debloat-list")
        else:
            if not is_system and not ad_meta and pkg not in CRITICAL_PROTECTED and pkg not in custom:
                continue
            tier = "unsafe" if pkg in CRITICAL_PROTECTED else "unlisted"
            label = (custom.get("label") or (ad_meta.get("label") if ad_meta else "") or derive_label(pkg)).strip()
            if custom.get("description"):
                description = custom["description"].strip()
                desc_source = "custom"
            elif ad_meta:
                description = fallback_description(pkg, label, is_system, ad_meta)
                desc_source = "curated"
            else:
                description = fallback_description(pkg, label, is_system, None)
                desc_source = "heuristic"
            warning = (custom.get("warning") or "").strip()
            category = "misc" if ad_meta else "system"
            deps = []
            req_by = []
            source = "androiddebloater.com" if ad_meta else "device"

        locked = (tier == "unsafe") or (pkg in CRITICAL_PROTECTED)
        lock_reason = ""
        if pkg in CRITICAL_PROTECTED:
            lock_reason = "Protected core OS / HyperOS package. Removing can cause bootloop or brick."
        elif tier == "unsafe":
            lock_reason = "Marked unsafe in MuntashirAkon/android-debloat-list."

        if desc_source == "heuristic":
            needs_ai_description.append(pkg)

        entry = {
            "id": pkg,
            "label": label,
            "description": description,
            "desc_source": desc_source,
            "removal": tier,
            "category": category,
            "warning": warning,
            "dependencies": deps,
            "required_by": req_by,
            "is_system": is_system,
            "is_disabled": is_disabled,
            "androiddebloater_safety": ad_meta["safety"] if ad_meta else None,
            "locked": locked,
            "lock_reason": lock_reason,
            "source": source,
        }
        assert entry["description"] and entry["label"], f"Missing label/description for {pkg}"
        buckets[tier].append(entry)

    summary = {tier: len(buckets[tier]) for tier in REMOVAL_TIERS}
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "device": info,
        "installed_count": len(user0),
        "system_count": len(system),
        "disabled_count": len(disabled),
        "summary": summary,
        "needs_ai_description": sorted(needs_ai_description),
        "packages": buckets,
    }


def cmd_fetch(args):
    muntashir, ad_list = load_bloatlists(refresh=args.refresh)
    print(
        json.dumps(
            {
                "cache_dir": str(CACHE_DIR),
                "muntashir_count": len(muntashir),
                "androiddebloater_count": len(ad_list),
            },
            indent=2,
        )
    )


def cmd_info(_args):
    print(json.dumps(get_device_info(), indent=2))


def cmd_scan(args):
    req_langs = parse_lang_arg(args.lang)
    desc_path = args.descriptions
    if not desc_path and args.dir:
        candidate = Path(args.dir) / "descriptions.json"
        if candidate.exists():
            desc_path = str(candidate)
    custom_descs = load_custom_descriptions(desc_path)

    if args.offline:
        src_scan = Path(args.dir) / "scan.json" if args.dir else (Path(args.out) if args.out else None)
        if not src_scan or not src_scan.exists():
            raise RuntimeError("Offline scan requires an existing scan.json in --dir or --out.")
        report = json.loads(src_scan.read_text(encoding="utf-8"))
        info = report.get("device", {})
        if custom_descs:
            apply_custom_descriptions(report, custom_descs)
    else:
        info = get_device_info()
        muntashir, ad_list = load_bloatlists(refresh=args.refresh)
        user0 = set(list_packages(["--user", "0"]))
        system = set(list_packages(["-s", "--user", "0"]))
        disabled = set(list_packages(["-d", "--user", "0"]))
        report = build_scan_report(info, muntashir, ad_list, user0, system, disabled, custom_descs)

    i18n_maps = sync_and_load_i18n(args.dir, req_langs)
    attach_i18n_to_report(report, i18n_maps, req_langs)

    scan_path = None
    untranslated_info = {}
    if args.dir:
        write_scan_bundle(args.dir, report)
        scan_path = str(Path(args.dir) / "scan.json")
        if req_langs:
            untranslated_info = export_untranslated_files(args.dir, report, ",".join(req_langs))
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        scan_path = scan_path or str(out_path)

    if args.full_stdout and not args.dir and not args.out:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return

    compact = {
        "device": {
            "marketname": info.get("marketname"),
            "model": info.get("model"),
            "device": info.get("device"),
            "android_version": info.get("android_version"),
            "hyperos": info.get("hyperos"),
            "oem_tags": info.get("oem_tags"),
            "unclear": info.get("unclear"),
        },
        "scan_path": scan_path,
        "panel_path": str(Path(args.dir) / "panel.html") if args.dir else None,
        "installed_count": report["installed_count"],
        "summary": report["summary"],
        "available_langs": report.get("available_langs", ["en"]),
        "untranslated": untranslated_info,
        "needs_ai_description": report["needs_ai_description"],
    }
    print(json.dumps(compact, indent=2, ensure_ascii=False))


def _normalize_lazy_entry(val):
    if isinstance(val, str):
        return {"reason": val.strip()}
    if isinstance(val, dict):
        return dict(val)
    return {"reason": str(val).strip()}


def cmd_lazy(args):
    run_dir = Path(args.dir).resolve()
    scan_file = run_dir / "scan.json"
    if not scan_file.exists():
        raise RuntimeError(f"scan.json not found in {run_dir}. Run `scan --dir {run_dir}` first.")
    report = json.loads(scan_file.read_text(encoding="utf-8"))
    raw_pkgs = report.get("packages", {})
    if isinstance(raw_pkgs, dict):
        pkgs = []
        for tier_name, tier_list in raw_pkgs.items():
            if isinstance(tier_list, list):
                for item in tier_list:
                    if isinstance(item, dict):
                        pkgs.append(item if item.get("removal") else {**item, "removal": tier_name})
    else:
        pkgs = [p for p in raw_pkgs if isinstance(p, dict)]
    by_id = {p["id"]: p for p in pkgs}

    if args.apply_plan:
        plan_path = Path(args.apply_plan)
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        mode = args.mode or plan.get("mode", "uninstall")
        if mode not in ("uninstall", "disable"):
            mode = "uninstall"

        worth_delete = plan.get("worth_delete", {}) or {}
        optional = plan.get("optional", {}) or {}
        keep = plan.get("keep", {}) or {}

        delete_ids = []
        keep_ids = []
        skipped_locked = []
        skipped_unknown = []
        reviews = {}

        def process_bucket(bucket, default_risk, target_list, recommend=None):
            for pkg_id, raw_val in bucket.items():
                pkg = by_id.get(pkg_id)
                if not pkg:
                    skipped_unknown.append(pkg_id)
                    continue
                if pkg.get("locked") or pkg.get("removal") == "unsafe":
                    if target_list is delete_ids:
                        skipped_locked.append(pkg_id)
                        continue
                entry = _normalize_lazy_entry(raw_val)
                rev = {
                    "risk": entry.get("risk", default_risk),
                    "reason": entry.get("reason", ""),
                }
                if recommend and "recommend" not in entry:
                    rev["recommend"] = recommend
                elif "recommend" in entry:
                    rev["recommend"] = entry["recommend"]
                if isinstance(entry.get("i18n"), dict):
                    rev["i18n"] = entry["i18n"]
                reviews[pkg_id] = rev
                if pkg_id not in target_list:
                    target_list.append(pkg_id)

        process_bucket(worth_delete, "safe", delete_ids, recommend="delete")
        process_bucket(optional, "caution", keep_ids)
        process_bucket(keep, "caution", keep_ids)

        # Ensure no overlap (keep wins if listed in both)
        keep_set = set(keep_ids)
        delete_ids = [pid for pid in delete_ids if pid not in keep_set]

        decisions_out = {
            "mode": mode,
            "generated_by": "lazy_mode",
            "delete": sorted(delete_ids),
            "keep": sorted(keep_ids),
        }
        review_out = {
            "mode": "lazy_mode",
            "summary": {
                "worth_delete": len(decisions_out["delete"]),
                "optional": len([pid for pid in optional if pid in by_id]),
                "keep": len([pid for pid in keep if pid in by_id]),
                "skipped_locked": len(skipped_locked),
                "skipped_unknown": len(skipped_unknown),
            },
            "reviews": reviews,
        }
        (run_dir / "decisions.json").write_text(
            json.dumps(decisions_out, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        (run_dir / "review.json").write_text(
            json.dumps(review_out, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "decisions_path": str(run_dir / "decisions.json"),
                    "review_path": str(run_dir / "review.json"),
                    "mode": mode,
                    "worth_delete": len(decisions_out["delete"]),
                    "optional": len([pid for pid in optional if pid in by_id]),
                    "keep": len([pid for pid in keep if pid in by_id]),
                    "skipped_locked": skipped_locked,
                    "skipped_unknown": skipped_unknown,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    wanted_tiers = [t.strip().lower() for t in (args.tier or "delete,replace,caution,unlisted").split(",") if t.strip()]
    groups = {t: [] for t in wanted_tiers}
    locked_count = 0
    for p in pkgs:
        if p.get("locked") or p.get("removal") == "unsafe":
            locked_count += 1
            continue
        tier = (p.get("removal") or "unlisted").lower()
        if tier not in groups:
            continue
        desc = (p.get("description") or "").replace("\n", " ").strip()
        if len(desc) > 120:
            desc = desc[:117] + "..."
        flag = " [disabled]" if p.get("disabled") else ""
        groups[tier].append(f"{p['id']} | {p.get('label', '')}{flag} | {desc}")

    info = report.get("device", {})
    out = {
        "device": {
            "marketname": info.get("marketname"),
            "model": info.get("model"),
            "android_version": info.get("android_version"),
            "hyperos": info.get("hyperos"),
        },
        "locked_skipped": locked_count,
        "tiers": groups,
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))


def cmd_backup(args):
    backup_dir, all_count, dis_count = create_backup(
        args.out_dir, packages=args.packages or None, mode=args.mode
    )
    print(
        json.dumps(
            {
                "backup_dir": str(backup_dir),
                "installed_count": all_count,
                "disabled_count": dis_count,
            },
            indent=2,
        )
    )


def cmd_apply(args):
    decisions_raw = None
    mode = args.mode
    packages = list(args.packages or [])
    if args.from_json:
        decisions = load_decisions_file(args.from_json)
        decisions_raw = json.loads(Path(args.from_json).read_text(encoding="utf-8"))
        packages.extend(decisions["delete"])
        if not args.mode_explicit:
            mode = decisions["mode"]

    if not packages:
        raise RuntimeError("No packages specified. Provide package IDs or --from-json.")

    unsafe_set = set()
    scan_json = None
    if args.from_json:
        candidate = Path(args.from_json).parent / "scan.json"
        if candidate.exists():
            scan_json = candidate
    if scan_json:
        try:
            sdata = json.loads(scan_json.read_text(encoding="utf-8"))
            for item in sdata.get("packages", {}).get("unsafe", []):
                unsafe_set.add(item["id"])
        except Exception:
            pass

    if args.backup_dir:
        backup_dir = Path(args.backup_dir)
    else:
        backup_dir, _, _ = create_backup(args.out_dir, packages=packages, mode=mode)

    result = execute_apply(
        backup_dir, packages, mode=mode, unsafe_set=unsafe_set, decisions_raw=decisions_raw
    )
    print(json.dumps(result, indent=2))


def make_panel_handler(run_dir: Path, backup_root: Path):
    class PanelHandler(BaseHTTPRequestHandler):
        def _send_json(self, payload, status=200):
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_body_json(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            return json.loads(raw.decode("utf-8"))

        def _load_merged_scan(self):
            scan_file = run_dir / "scan.json"
            if not scan_file.exists():
                return None
            report = json.loads(scan_file.read_text(encoding="utf-8"))
            descs = load_custom_descriptions(run_dir / "descriptions.json")
            if descs:
                apply_custom_descriptions(report, descs)
            i18n_maps = sync_and_load_i18n(run_dir, [])
            attach_i18n_to_report(report, i18n_maps, [])
            dec_file = run_dir / "decisions.json"
            if dec_file.exists():
                try:
                    report["saved_decisions"] = load_decisions_file(dec_file)
                except Exception:
                    pass
            rev_file = run_dir / "review.json"
            if rev_file.exists():
                try:
                    report["ai_review"] = json.loads(rev_file.read_text(encoding="utf-8"))
                except Exception:
                    pass
            ask_res_file = run_dir / "ask_results.json"
            if ask_res_file.exists():
                try:
                    report["ask_results"] = json.loads(ask_res_file.read_text(encoding="utf-8"))
                except Exception:
                    pass
            return report

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html", "/panel.html"):
                target = TEMPLATE_PATH if TEMPLATE_PATH.exists() else (run_dir / "panel.html")
                if not target.exists():
                    self.send_error(404, "panel_template.html not found")
                    return
                body = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/scan":
                report = self._load_merged_scan()
                if report is None:
                    self._send_json({"error": "scan.json not found in run directory"}, status=404)
                    return
                self._send_json(report)
                return

            name = path.lstrip("/")
            if path in ("/scan.json", "/scan.js", "/descriptions.json", "/decisions.json", "/questions.json", "/review.json", "/ask_results.json") or re.match(r"^descriptions\.[A-Za-z0-9_-]+\.json$", name):
                target = (run_dir / name).resolve()
                if target.parent != run_dir.resolve() or not target.exists():
                    self.send_error(404, "File not found")
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                body = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            self.send_error(404, "Not found")

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                data = self._read_body_json()
            except Exception as exc:
                self._send_json({"error": f"Invalid JSON: {exc}"}, status=400)
                return

            if path == "/api/questions":
                out = run_dir / "questions.json"
                out.write_text(json.dumps(data, indent=2), encoding="utf-8")
                self._send_json({"saved": str(out), "count": len(data.get("ask", []))})
                return

            if path == "/api/decisions":
                out = run_dir / "decisions.json"
                out.write_text(json.dumps(data, indent=2), encoding="utf-8")
                self._send_json(
                    {
                        "saved": str(out),
                        "delete_count": len(data.get("delete", [])),
                        "keep_count": len(data.get("keep", [])),
                        "ask_count": len(data.get("ask", [])),
                    }
                )
                return

            if path == "/api/rescan":
                try:
                    info = get_device_info()
                    muntashir, ad_list = load_bloatlists(refresh=False)
                    custom_descs = load_custom_descriptions(run_dir / "descriptions.json")
                    user0 = set(list_packages(["--user", "0"]))
                    system = set(list_packages(["-s", "--user", "0"]))
                    disabled = set(list_packages(["-d", "--user", "0"]))
                    report = build_scan_report(info, muntashir, ad_list, user0, system, disabled, custom_descs)
                    i18n_maps = sync_and_load_i18n(run_dir, [])
                    attach_i18n_to_report(report, i18n_maps, [])
                    write_scan_bundle(run_dir, report)
                    self._send_json(self._load_merged_scan())
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=500)
                return

            if path == "/api/reboot":
                try:
                    ensure_adb_device()
                    res = run_cmd(["adb", "reboot"])
                    self._send_json(
                        {"ok": res.returncode == 0, "detail": (res.stdout or res.stderr).strip()},
                        status=200 if res.returncode == 0 else 500,
                    )
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=500)
                return

            if path == "/api/execute-stream":
                dec_out = run_dir / "decisions.json"
                dec_out.write_text(json.dumps(data, indent=2), encoding="utf-8")
                mode = data.get("mode", "uninstall")
                if mode not in ("uninstall", "disable"):
                    mode = "uninstall"
                pkgs = data.get("delete", [])
                if not pkgs:
                    self._send_json({"error": "No packages selected for deletion"}, status=400)
                    return
                unsafe_set = set()
                report = self._load_merged_scan()
                if report:
                    for item in report.get("packages", {}).get("unsafe", []):
                        unsafe_set.add(item["id"])
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()

                def emit(obj):
                    line = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
                    self.wfile.write(line)
                    self.wfile.flush()

                try:
                    emit({"stage": "backup_start", "total": len(pkgs), "mode": mode})
                    backup_dir, all_count, _ = create_backup(backup_root, packages=pkgs, mode=mode)
                    emit({"stage": "backup_done", "backup_dir": str(backup_dir), "installed_count": all_count})
                    result = execute_apply(
                        backup_dir,
                        pkgs,
                        mode=mode,
                        unsafe_set=unsafe_set,
                        decisions_raw=data,
                        on_event=emit,
                    )
                    emit({"stage": "done", **result})
                except Exception as exc:
                    emit({"stage": "error", "error": str(exc)})
                return

            if path == "/api/execute":
                dec_out = run_dir / "decisions.json"
                dec_out.write_text(json.dumps(data, indent=2), encoding="utf-8")
                mode = data.get("mode", "uninstall")
                if mode not in ("uninstall", "disable"):
                    mode = "uninstall"
                pkgs = data.get("delete", [])
                if not pkgs:
                    self._send_json({"error": "No packages selected for deletion"}, status=400)
                    return
                unsafe_set = set()
                report = self._load_merged_scan()
                if report:
                    for item in report.get("packages", {}).get("unsafe", []):
                        unsafe_set.add(item["id"])
                try:
                    backup_dir, _, _ = create_backup(backup_root, packages=pkgs, mode=mode)
                    result = execute_apply(
                        backup_dir, pkgs, mode=mode, unsafe_set=unsafe_set, decisions_raw=data
                    )
                    self._send_json(result)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=500)
                return

            self.send_error(404, "Not found")

        def log_message(self, fmt, *args):
            sys.stderr.write(f"[panel] {self.address_string()} - {fmt % args}\n")

    return PanelHandler


def cmd_panel(args):
    run_dir = Path(args.dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    backup_root = Path(args.backup_root).resolve()
    handler = make_panel_handler(run_dir, backup_root)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    print(
        json.dumps(
            {
                "url": f"http://127.0.0.1:{args.port}",
                "run_dir": str(run_dir),
                "backup_root": str(backup_root),
            },
            indent=2,
        ),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description="Android debloat helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_fetch = sub.add_parser("fetch", help="Download/cache bloatlists")
    p_fetch.add_argument("--refresh", action="store_true")
    p_fetch.set_defaults(func=cmd_fetch)

    p_info = sub.add_parser("info", help="Read device info via ADB")
    p_info.set_defaults(func=cmd_info)

    p_scan = sub.add_parser("scan", help="Filter and match installed packages against bloatlists")
    p_scan.add_argument("--refresh", action="store_true")
    p_scan.add_argument("--dir", help="Run folder to write scan.json, scan.js, and panel.html")
    p_scan.add_argument("--out", help="Write full JSON report to path")
    p_scan.add_argument("--descriptions", help="JSON file mapping package IDs to descriptions")
    p_scan.add_argument("--lang", help="Target translation language code(s), e.g. zh-TW or zh-TW,zh-CN")
    p_scan.add_argument("--offline", action="store_true", help="Reuse existing scan.json instead of querying ADB")
    p_scan.add_argument("--full-stdout", action="store_true", help="Print full JSON report to stdout")
    p_scan.set_defaults(func=cmd_scan)

    p_lazy = sub.add_parser("lazy", help="Compact digest & plan writer for AI-categorized Lazy Mode")
    p_lazy.add_argument("--dir", required=True, help="Run directory containing scan.json")
    p_lazy.add_argument("--tier", default="delete,replace,caution,unlisted", help="Comma-separated tiers to digest")
    p_lazy.add_argument("--apply-plan", help="Path to lazy plan JSON to write decisions.json + review.json")
    p_lazy.add_argument("--mode", choices=("uninstall", "disable"), default=None)
    p_lazy.set_defaults(func=cmd_lazy)

    p_backup = sub.add_parser("backup", help="Create timestamped package backup")
    p_backup.add_argument("--out-dir", default="debloat-backups")
    p_backup.add_argument("--mode", choices=("uninstall", "disable"), default="uninstall")
    p_backup.add_argument("packages", nargs="*")
    p_backup.set_defaults(func=cmd_backup)

    p_apply = sub.add_parser("apply", help="Apply debloat with backup (supports --from-json)")
    p_apply.add_argument("--backup-dir", help="Existing backup dir (auto-created if omitted)")
    p_apply.add_argument("--out-dir", default="debloat-backups", help="Backup root when auto-creating")
    p_apply.add_argument("--from-json", help="decisions.json path exported from web panel")
    p_apply.add_argument("--mode", choices=("uninstall", "disable"), default=None)
    p_apply.add_argument("packages", nargs="*")
    p_apply.set_defaults(func=cmd_apply)

    p_panel = sub.add_parser("panel", help="Serve local review web panel for a run folder")
    p_panel.add_argument("--dir", required=True, help="Run directory containing scan.json")
    p_panel.add_argument("--port", type=int, default=8765)
    p_panel.add_argument("--backup-root", default="debloat-backups")
    p_panel.set_defaults(func=cmd_panel)

    args = parser.parse_args()
    if args.cmd == "apply":
        args.mode_explicit = args.mode is not None
        if args.mode is None:
            args.mode = "uninstall"
    try:
        args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
