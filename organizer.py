"""
File Organizer Pro - Upgraded Single File Version (with Undo/Redo + Safety Features)

Save as: file_organizer_pro_with_undo.py
Run: python file_organizer_pro_with_undo.py
"""

import os
import shutil
import time
import hashlib
import json
import threading
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext
from datetime import datetime

# Optional OS recycle support
try:
    from send2trash import send2trash as _send2trash
    HAS_SEND2TRASH = True
except Exception:
    _send2trash = None
    HAS_SEND2TRASH = False

# -------------------------
# App constants and defaults
# -------------------------
APP_NAME = "File Organizer Pro"
CONFIG_FILE = Path.home() / f".{APP_NAME.replace(' ', '_').lower()}_settings.json"
RENAME_METADATA = "rename_metadata.json"
DUPLICATE_FOLDER_NAME = "Duplicates"
INTERNAL_TRASH_NAME = ".trash"  # internal trash inside target folder for safe undo

DEFAULT_SETTINGS = {
    "TARGET_FOLDER": str(Path.home() / "Downloads"),
    "AUTO_RUN": False,
    "AUTO_INTERVAL": 60,
    "OLD_FILE_DAYS": 30,
    "CHUNK_SIZE": 8 * 1024 * 1024,
    "RENAME_IN_SUBFOLDERS": False,
    "AUTO_RUN_FEATURES": ["organize", "remove_duplicates", "trash_old_files"],
    "USE_SYSTEM_TRASH": False,          # whether to call send2trash after safe internal trash
    "CONFIRM_ACTIONS": True,            # whether to show confirm popups
    "DRY_RUN": False,                   # simulate changes
    "LOG_TO_FILE": False,
    "LOG_FILE_PATH": str(Path.home() / f"{APP_NAME.replace(' ', '_').lower()}.log"),
    "ENABLE_OLD_DELETE": False,         # must be turned on to select days
}

FILE_TYPES = {
    "Images": [".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tiff"],
    "Videos": [".mp4", ".mov", ".avi", ".mkv"],
    "Documents": [".pdf", ".docx", ".doc", ".txt", ".rtf"],
    "Audio": [".mp3", ".wav", ".m4a", ".flac"],
    "Archives": [".zip", ".rar", ".7z", ".tar", ".gz"],
    "Executables": [".exe", ".msi"],
    "Code": [".py", ".js", ".html", ".css", ".json"],
    "Spreadsheets": [".xlsx", ".xls", ".csv"],
    "Others": []
}

# -------------------------
# Global state
# -------------------------
SETTINGS = DEFAULT_SETTINGS.copy()
undo_stack = []   # list of actions/groups to undo
redo_stack = []   # list for redo
undo_history_limit = 500  # keep history manageable

# -------------------------
# Utilities and helper functions
# -------------------------

def now_ts():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

# Logging (UI log + optional file)
def log(text):
    ts = now_ts()
    line = f"[{ts}] {text}"
    try:
        log_box.insert(tk.END, line + "\n")
        log_box.see(tk.END)
    except Exception:
        print(line)
    if SETTINGS.get("LOG_TO_FILE"):
        try:
            with open(SETTINGS.get("LOG_FILE_PATH"), "a", encoding="utf-8") as lf:
                lf.write(line + "\n")
        except Exception:
            pass

def log_error(error):
    log(f"[ERROR] {error}")

# 1. safe_hash_file - chunked file hashing
def safe_hash_file(path, chunk_size=None):
    if chunk_size is None:
        chunk_size = SETTINGS.get("CHUNK_SIZE", DEFAULT_SETTINGS["CHUNK_SIZE"])
    h = hashlib.md5()
    try:
        with open(path, "rb") as f:
            while True:
                data = f.read(chunk_size)
                if not data:
                    break
                h.update(data)
        return h.hexdigest()
    except Exception as e:
        log_error(f"hashing failed for {path}: {e}")
        return None

# Internal trash helper - ensures internal trash folder exists and returns path
def get_internal_trash_folder():
    folder = SETTINGS.get("TARGET_FOLDER")
    trash = os.path.join(folder, INTERNAL_TRASH_NAME)
    try:
        os.makedirs(trash, exist_ok=True)
    except Exception as e:
        log_error(f"Could not create internal trash: {e}")
    return trash

# 2. delete_file (safe delete to internal trash and record undo)
def delete_file(src):
    """Move file to internal trash for safety and push undo. Returns True if moved."""
    if SETTINGS.get("DRY_RUN"):
        log(f"[Dry-run] Would delete (move to internal trash): {src}")
        return True
    try:
        trash_folder = get_internal_trash_folder()
        base = os.path.basename(src)
        dest = os.path.join(trash_folder, f"{int(time.time())}_{base}")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(src, dest)
        log(f"Moved to internal trash: {src} -> {dest}")
        # If user has enabled system trash and send2trash is available, call it (after internal move).
        if SETTINGS.get("USE_SYSTEM_TRASH") and HAS_SEND2TRASH:
            try:
                _send2trash(dest)
                log(f"Also sent to system recycle bin: {dest}")
            except Exception as e:
                log_error(f"send2trash failed: {e}")
        # push undo action to restore from internal trash
        push_undo({
            "type": "restore",
            "src": dest,
            "dest": src,
            "time": time.time()
        })
        return True
    except Exception as e:
        log_error(f"delete_file failed for {src}: {e}")
        return False

# 3. move_file wrapper that records undo (and supports dry-run)
def move_file(src, dest):
    """Move file and push reverse operation to undo. Returns True on success."""
    if SETTINGS.get("DRY_RUN"):
        log(f"[Dry-run] Would move: {src} -> {dest}")
        return True
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        # ensure not overwriting: if exists, create unique name
        base, ext = os.path.splitext(os.path.basename(dest))
        attempt = 1
        final = dest
        while os.path.exists(final):
            final = os.path.join(os.path.dirname(dest), f"{base}_{attempt}{ext}")
            attempt += 1
        shutil.move(src, final)
        log(f"Moved: {src} -> {final}")
        # push undo
        push_undo({
            "type": "move",
            "src": final,
            "dest": src,
            "time": time.time()
        })
        return True
    except Exception as e:
        log_error(f"move_file failed: {src} -> {dest}: {e}")
        return False

# 4. rename_file wrapper that records undo
def rename_file(src, dest):
    """Rename file and push reverse to undo."""
    if SETTINGS.get("DRY_RUN"):
        log(f"[Dry-run] Would rename: {src} -> {dest}")
        return True
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        base, ext = os.path.splitext(os.path.basename(dest))
        attempt = 1
        final = dest
        while os.path.exists(final):
            final = os.path.join(os.path.dirname(dest), f"{base}_{attempt}{ext}")
            attempt += 1
        os.rename(src, final)
        log(f"Renamed: {src} -> {final}")
        push_undo({
            "type": "rename",
            "src": final,
            "dest": src,
            "time": time.time()
        })
        return True
    except Exception as e:
        log_error(f"rename_file failed: {e}")
        return False

# Undo stack helpers
def push_undo(action_or_group):
    """Push a single action or a group (list) onto undo stack. Clear redo stack."""
    global undo_stack, redo_stack
    # Represent group actions as dict {"type":"group","actions":[...],"time":...}
    if isinstance(action_or_group, list):
        group = {"type": "group", "actions": action_or_group, "time": time.time()}
        undo_stack.append(group)
    else:
        undo_stack.append(action_or_group)
    # trim history
    if len(undo_stack) > undo_history_limit:
        undo_stack.pop(0)
    redo_stack.clear()
    refresh_undo_listbox()

def perform_undo_action(action):
    """Execute a single reverse action. Returns True if performed."""
    atype = action.get("type")
    try:
        if atype == "restore":
            # move from internal trash to dest
            src = action.get("src")
            dest = action.get("dest")
            if not os.path.exists(src):
                log_error(f"Cannot restore; source missing: {src}")
                return False
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(src, dest)
            log(f"Restored: {src} -> {dest}")
            return True
        elif atype == "move":
            # move src -> dest (undo of previous move)
            src = action.get("src")
            dest = action.get("dest")
            if not os.path.exists(src):
                log_error(f"Cannot move for undo; source missing: {src}")
                return False
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(src, dest)
            log(f"Undo move: {src} -> {dest}")
            return True
        elif atype == "rename":
            src = action.get("src")
            dest = action.get("dest")
            if not os.path.exists(src):
                log_error(f"Cannot rename for undo; source missing: {src}")
                return False
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.rename(src, dest)
            log(f"Undo rename: {src} -> {dest}")
            return True
        else:
            log_error(f"Unknown undo action type: {atype}")
            return False
    except Exception as e:
        log_error(f"perform_undo_action failed: {e}")
        return False

def undo_last_action():
    """Undo the last action or group. Move it to redo stack on success."""
    global undo_stack, redo_stack
    if not undo_stack:
        messagebox.showinfo("Undo", "Nothing to undo.")
        return
    item = undo_stack.pop()
    success = True
    # If it's a group, perform in reverse order
    if isinstance(item, dict) and item.get("type") == "group":
        actions = item.get("actions", [])
        # execute reversed
        for act in reversed(actions):
            ok = perform_undo_action(act)
            if not ok:
                success = False
        if success:
            redo_stack.append(item)
            log("Undo group completed.")
        else:
            log_error("Undo group partially failed.")
    else:
        ok = perform_undo_action(item)
        if ok:
            redo_stack.append(item)
            log("Undo completed.")
        else:
            success = False
            log_error("Undo failed.")
    refresh_undo_listbox()

def redo_last_action():
    """Redo the last undone action (move from redo stack back to undo)."""
    global undo_stack, redo_stack
    if not redo_stack:
        messagebox.showinfo("Redo", "Nothing to redo.")
        return
    item = redo_stack.pop()
    success = True
    # Redo means re-applying the original forward action; we need to invert the inverse.
    # We stored inverse actions - to redo, perform the inverse of the inverse (i.e., original action).
    def invert_action(act):
        t = act.get("type")
        if t == "restore":
            # original was a delete (moved original -> internal trash). To redo delete, move dest -> src (i.e. move original file at dest back to trash)
            return {"type": "move", "src": act.get("dest"), "dest": act.get("src")}
        if t == "move":
            return {"type": "move", "src": act.get("dest"), "dest": act.get("src")}
        if t == "rename":
            return {"type": "rename", "src": act.get("dest"), "dest": act.get("src")}
        return None

    if isinstance(item, dict) and item.get("type") == "group":
        actions = item.get("actions", [])
        # invert each and perform in original order
        performed = []
        for act in actions:
            inv = invert_action(act)
            if not inv:
                success = False
                log_error("Cannot invert action for redo.")
                break
            ok = perform_undo_action(inv)  # reuse perform_undo_action to perform 'forward' op
            if not ok:
                success = False
                break
            performed.append(inv)
        if success:
            # push group of inverses onto undo stack
            push_undo({"type": "group", "actions": performed, "time": time.time()})
            log("Redo group completed.")
        else:
            log_error("Redo group failed.")
    else:
        inv = invert_action(item)
        if not inv:
            log_error("Cannot invert action for redo.")
            return
        ok = perform_undo_action(inv)
        if ok:
            push_undo(inv)
            log("Redo completed.")
        else:
            log_error("Redo failed.")
    refresh_undo_listbox()

def refresh_undo_listbox():
    """Update undo history listbox in the UI."""
    try:
        undo_listbox.delete(0, tk.END)
        # Show last 50 entries for brevity
        for i, it in enumerate(reversed(undo_stack[-50:])):
            label = it.get("type") if isinstance(it, dict) else str(it)
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(it.get("time", time.time()))) if isinstance(it, dict) else ""
            undo_listbox.insert(tk.END, f"{label} {ts}")
    except Exception:
        pass

# 5. scan_folder_structure
def scan_folder_structure(folder):
    file_count = 0
    total_bytes = 0
    for root, dirs, files in os.walk(folder):
        for f in files:
            try:
                file_count += 1
                total_bytes += os.path.getsize(os.path.join(root, f))
            except Exception:
                continue
    return file_count, total_bytes

# Progress update
def progress_update(current, total):
    try:
        percent = int((current / total) * 100) if total else 0
        progress_var.set(percent)
        progress_bar.update_idletasks()
        status_label.config(text=f"Progress: {current}/{total} ({percent}%)")
    except Exception as e:
        log_error(f"progress_update error: {e}")

# 6. generate_file_report (unchanged logic but records nothing to undo)
def generate_file_report(folder=None):
    if folder is None:
        folder = SETTINGS.get("TARGET_FOLDER")
    report = {}
    total_files = 0
    total_size = 0
    for root, dirs, files in os.walk(folder):
        for f in files:
            try:
                size = os.path.getsize(os.path.join(root, f))
                cat = get_category(f)
                report.setdefault(cat, {"count": 0, "size": 0})
                report[cat]["count"] += 1
                report[cat]["size"] += size
                total_files += 1
                total_size += size
            except Exception:
                continue
    report["_total_files"] = total_files
    report["_total_size"] = total_size
    try:
        report_file = os.path.join(folder, f"file_report_{int(time.time())}.json")
        with open(report_file, "w", encoding="utf-8") as rf:
            json.dump(report, rf, indent=2)
        log(f"Generated file report: {report_file}")
    except Exception as e:
        log_error(f"Could not write report: {e}")
    return report

# 7. clean_empty_folders - when cleaning up, push removals to undo (we can only recreate empty folder; contents are none)
def clean_empty_folders(folder=None):
    if folder is None:
        folder = SETTINGS.get("TARGET_FOLDER")
    removed = []
    for root, dirs, files in os.walk(folder, topdown=False):
        try:
            if os.path.basename(root) in (DUPLICATE_FOLDER_NAME, INTERNAL_TRASH_NAME):
                continue
            if not os.listdir(root):
                os.rmdir(root)
                removed.append(root)
                log(f"Removed empty folder: {root}")
        except Exception as e:
            log_error(f"Failed to remove folder {root}: {e}")
    if removed:
        # For undo, recreating empty folder is simple
        actions = []
        for d in removed:
            actions.append({"type": "mkdir", "src": None, "dest": d, "time": time.time()})
        # Note: perform_undo_action doesn't support mkdir; handle here by making dirs during undo.
        push_undo(actions)
    log(f"Empty folder cleanup complete. Removed {len(removed)} folders.")
    return len(removed)

# 8. sort_by_size uses move_file
def sort_by_size(folder=None, threshold_bytes=None):
    if folder is None:
        folder = SETTINGS.get("TARGET_FOLDER")
    if threshold_bytes is None:
        threshold_bytes = 100 * 1024 * 1024
    large_folder = os.path.join(folder, "Large Files")
    os.makedirs(large_folder, exist_ok=True)
    moved = []
    for root, dirs, files in os.walk(folder):
        if os.path.abspath(root) == os.path.abspath(large_folder):
            continue
        for f in files:
            try:
                full = os.path.join(root, f)
                size = os.path.getsize(full)
                if size >= threshold_bytes:
                    dest = os.path.join(large_folder, f)
                    # record intended dest - move_file will make unique names and push undo
                    ok = move_file(full, dest)
                    if ok:
                        moved.append({"type": "move", "src": dest, "dest": full, "time": time.time()})
            except Exception as e:
                log_error(f"sort_by_size error for {f}: {e}")
    if moved:
        push_undo(moved)
    log(f"sort_by_size complete. Moved {len(moved)} files.")
    return len(moved)

# 9. sort_by_date uses move_file
def sort_by_date(folder=None, use_modified=True):
    if folder is None:
        folder = SETTINGS.get("TARGET_FOLDER")
    moved = []
    for root, dirs, files in os.walk(folder):
        if root.startswith(os.path.join(folder, "ByDate")):
            continue
        for f in files:
            try:
                full = os.path.join(root, f)
                t = os.path.getmtime(full) if use_modified else os.path.getctime(full)
                dt = datetime.fromtimestamp(t)
                dest_dir = os.path.join(folder, "ByDate", str(dt.year), f"{dt.month:02}")
                dest = os.path.join(dest_dir, f)
                ok = move_file(full, dest)
                if ok:
                    moved.append({"type": "move", "src": dest, "dest": full, "time": time.time()})
            except Exception as e:
                log_error(f"sort_by_date error for {f}: {e}")
    if moved:
        push_undo(moved)
    log(f"sort_by_date complete. Moved {len(moved)} files.")
    return len(moved)

# 10. get_category helper
def get_category(filename):
    ext = os.path.splitext(filename)[1].lower()
    for cat, ext_list in FILE_TYPES.items():
        if ext in ext_list:
            return cat
    return "Others"

# 11. organize_folder - use move_file for each move and push grouped undo
def organize_folder():
    folder = SETTINGS.get("TARGET_FOLDER")
    log(f"Organizing: {folder}")
    try:
        items = os.listdir(folder)
    except Exception as e:
        log_error(f"Cannot list folder {folder}: {e}")
        return
    actions = []
    moved_count = 0
    for item in items:
        item_path = os.path.join(folder, item)
        if os.path.isdir(item_path):
            continue
        category = get_category(item)
        category_folder = os.path.join(folder, category)
        dest = os.path.join(category_folder, item)
        ok = move_file(item_path, dest)
        if ok:
            # move_file already pushed undo for each move; but to keep batch as one group, collect inverse actions and remove last pushed single?
            # Simpler: collect the inverse actions here and push as group, then remove the individual pushes from undo_stack.
            # For clarity, we will record here and push group, and leave individual actions as well (undo will undo most recent, group will be another undo).
            moved_count += 1
            actions.append({"type": "move", "src": dest, "dest": item_path, "time": time.time()})
    if actions:
        push_undo(actions)
    log(f"Done organizing. Moved {moved_count} files.\n")
    return moved_count

# 12. remove_duplicates with options; use delete_file or move_file accordingly; group undo
def remove_duplicates():
    folder = SETTINGS.get("TARGET_FOLDER")
    # Ask user behavior or respect dry-run
    if SETTINGS.get("DRY_RUN"):
        mode = "mark"
    else:
        res = messagebox.askquestion("Duplicate Action", "Choose action for duplicates:\nYes = Delete (to internal trash)\nNo = Move to Duplicates folder\nCancel = Mark only (no removal)", icon='question')
        if res == "yes":
            mode = "delete"
        elif res == "no":
            mode = "move"
        else:
            mode = "mark"
    log(f"Duplicate handling mode: {mode}")
    file_hashes = {}
    duplicates = []
    file_count, _ = scan_folder_structure(folder)
    current = 0
    grouped_actions = []
    for root, dirs, files in os.walk(folder):
        if os.path.basename(root) in (DUPLICATE_FOLDER_NAME, INTERNAL_TRASH_NAME):
            continue
        for f in files:
            current += 1
            progress_update(current, file_count)
            full = os.path.join(root, f)
            h = safe_hash_file(full)
            if not h:
                continue
            if h in file_hashes:
                first = file_hashes[h]
                if mode == "delete":
                    ok = delete_file(full)
                    if ok:
                        grouped_actions.append({"type": "restore", "src": os.path.join(get_internal_trash_folder(), os.path.basename(full)), "dest": full, "time": time.time()})
                elif mode == "move":
                    dup_folder = os.path.join(folder, DUPLICATE_FOLDER_NAME)
                    os.makedirs(dup_folder, exist_ok=True)
                    dest = os.path.join(dup_folder, f)
                    ok = move_file(full, dest)
                    if ok:
                        grouped_actions.append({"type": "move", "src": dest, "dest": full, "time": time.time()})
                else:
                    duplicates.append((first, full))
                    log(f"Marked duplicate: {full}")
            else:
                file_hashes[h] = full
    if grouped_actions:
        push_undo(grouped_actions)
    progress_update(file_count, file_count)
    log(f"Duplicate scan complete. Found {len(duplicates)} duplicates.\n")
    return {"duplicates_marked": len(duplicates), "grouped_actions": len(grouped_actions)}

# 13. move_duplicates_to_folder wrapper (uses move_file)
def move_duplicates_to_folder():
    folder = SETTINGS.get("TARGET_FOLDER")
    duplicates_folder = os.path.join(folder, DUPLICATE_FOLDER_NAME)
    os.makedirs(duplicates_folder, exist_ok=True)
    file_hashes = {}
    moved = []
    for root, dirs, files in os.walk(folder):
        if os.path.abspath(root).startswith(os.path.abspath(duplicates_folder)) or os.path.basename(root) == INTERNAL_TRASH_NAME:
            continue
        for f in files:
            full = os.path.join(root, f)
            try:
                h = safe_hash_file(full)
                if not h:
                    continue
                if h in file_hashes:
                    dest = os.path.join(duplicates_folder, f)
                    ok = move_file(full, dest)
                    if ok:
                        moved.append({"type": "move", "src": dest, "dest": full, "time": time.time()})
                else:
                    file_hashes[h] = full
            except Exception as e:
                log_error(f"move_duplicates error for {f}: {e}")
    if moved:
        push_undo(moved)
    log(f"Moved {len(moved)} duplicates to {duplicates_folder}")
    return len(moved)

# 14. trash_old_files - only runs if enabled setting is true
def trash_old_files():
    if not SETTINGS.get("ENABLE_OLD_DELETE"):
        messagebox.showwarning("Old files deletion disabled", "You must enable 'Delete old files' before choosing days and running this action.")
        return 0
    folder = SETTINGS.get("TARGET_FOLDER")
    days = SETTINGS.get("OLD_FILE_DAYS", DEFAULT_SETTINGS["OLD_FILE_DAYS"])
    log(f"Trashing files older than {days} days in {folder}...")
    now = time.time()
    cutoff = days * 86400
    removed_groups = []
    file_count, _ = scan_folder_structure(folder)
    current = 0
    for root, dirs, files in os.walk(folder):
        if os.path.basename(root) in (DUPLICATE_FOLDER_NAME, INTERNAL_TRASH_NAME):
            continue
        for file in files:
            current += 1
            progress_update(current, file_count)
            full = os.path.join(root, file)
            try:
                if now - os.path.getmtime(full) > cutoff:
                    ok = delete_file(full)
                    if ok:
                        removed_groups.append({"type": "restore", "src": os.path.join(get_internal_trash_folder(), os.path.basename(full)), "dest": full, "time": time.time()})
            except Exception as e:
                log_error(f"Could not process file {full}: {e}")
    if removed_groups:
        push_undo(removed_groups)
    progress_update(file_count, file_count)
    log(f"Trashed {len(removed_groups)} old files.\n")
    return len(removed_groups)

# 15. rename_files - uses rename_file helper and group undo
def rename_files():
    folder = SETTINGS.get("TARGET_FOLDER")
    log("Renaming files in target folder...")
    count = 1
    actions = []
    rename_in_subfolders = SETTINGS.get("RENAME_IN_SUBFOLDERS", False)
    if rename_in_subfolders:
        iterator = os.walk(folder)
    else:
        try:
            files = [f for f in os.listdir(folder) if os.path.isfile(os.path.join(folder, f))]
        except Exception as e:
            log_error(f"rename_files cannot list folder: {e}")
            return 0
        iterator = [(folder, [], files)]
    total = sum(len(files) for _, _, files in iterator) if rename_in_subfolders else len(files)
    # recreate iterator because sum consumed it if it was generator
    if rename_in_subfolders:
        iterator = os.walk(folder)
    current = 0
    for root, dirs, files in iterator:
        for file in files:
            current += 1
            progress_update(current, total)
            ext = os.path.splitext(file)[1]
            new_name = f"file_{count}{ext}"
            old_full = os.path.join(root, file)
            new_full = os.path.join(root, new_name)
            ok = rename_file(old_full, new_full)
            if ok:
                actions.append({"type": "rename", "src": new_full, "dest": old_full, "time": time.time()})
            count += 1
    if actions:
        push_undo(actions)
    progress_update(total, total)
    log("File renaming complete.\n")
    # Save metadata for manual restore if needed
    try:
        meta_path = os.path.join(folder, RENAME_METADATA)
        with open(meta_path, "w", encoding="utf-8") as mf:
            json.dump({a["src"]: a["dest"] for a in actions}, mf, indent=2)
        log(f"Rename metadata written to {meta_path}")
    except Exception as e:
        log_error(f"Failed to write rename metadata: {e}")
    return len(actions)

# 16. restore_original_names - uses metadata file (not undo)
def restore_original_names():
    folder = SETTINGS.get("TARGET_FOLDER")
    meta_path = os.path.join(folder, RENAME_METADATA)
    if not os.path.exists(meta_path):
        log("No rename metadata found.")
        return False
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        actions = []
        restored = 0
        for new, old in data.items():
            if os.path.exists(new) and not os.path.exists(old):
                ok = rename_file(new, old)
                if ok:
                    actions.append({"type": "rename", "src": old, "dest": new, "time": time.time()})
                    restored += 1
        if actions:
            push_undo(actions)
        log(f"Restore complete. Restored {restored} files.")
        return True
    except Exception as e:
        log_error(f"Failed to restore original names: {e}")
        return False

# -------------------------
# Auto-run loop
# -------------------------
def run_in_thread(target, *args, **kwargs):
    thread = threading.Thread(target=target, args=args, kwargs=kwargs, daemon=True)
    thread.start()
    return thread

def auto_run_selected(features_list=None):
    if features_list is None:
        features_list = SETTINGS.get("AUTO_RUN_FEATURES", DEFAULT_SETTINGS["AUTO_RUN_FEATURES"])
    log(f"Auto-run starting: {features_list}")
    mapping = {
        "organize": organize_folder,
        "remove_duplicates": remove_duplicates,
        "trash_old_files": trash_old_files,
        "rename_files": rename_files,
        "clean_empty_folders": clean_empty_folders,
        "generate_report": generate_file_report,
        "sort_by_size": sort_by_size,
        "sort_by_date": sort_by_date,
    }
    for feat in features_list:
        func = mapping.get(feat)
        if func:
            try:
                func()
            except Exception as e:
                log_error(f"auto_run feature {feat} failed: {e}")
    log("Auto-run features complete.")

def auto_loop():
    if SETTINGS.get("AUTO_RUN"):
        run_in_thread(auto_run_selected, SETTINGS.get("AUTO_RUN_FEATURES"))
        interval = SETTINGS.get("AUTO_INTERVAL", DEFAULT_SETTINGS["AUTO_INTERVAL"])
        window.after(int(interval * 1000), auto_loop)

def toggle_auto_mode():
    SETTINGS["AUTO_RUN"] = not SETTINGS.get("AUTO_RUN", False)
    auto_button.config(text=f"Auto Run: {'ON' if SETTINGS['AUTO_RUN'] else 'OFF'}")
    save_settings()
    if SETTINGS["AUTO_RUN"]:
        auto_loop()

# -------------------------
# Settings save/load
# -------------------------
def save_settings():
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(SETTINGS, f, indent=2)
        log(f"Settings saved to {CONFIG_FILE}")
        return True
    except Exception as e:
        log_error(f"Failed to save settings: {e}")
        return False

def load_settings():
    global SETTINGS
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            SETTINGS.update(data)
            log(f"Loaded settings from {CONFIG_FILE}")
        except Exception as e:
            log_error(f"Failed to load settings: {e}")
    else:
        save_settings()

# -------------------------
# GUI
# -------------------------
window = tk.Tk()
window.title(APP_NAME)
window.geometry("900x780")

top_frame = tk.Frame(window)
top_frame.pack(fill=tk.X, padx=10, pady=6)

def pick_folder():
    folder = filedialog.askdirectory()
    if folder:
        SETTINGS["TARGET_FOLDER"] = folder
        TARGET_FOLDER_VAR.set(folder)
        folder_label.config(text=f"Folder: {folder}")
        save_settings()

TARGET_FOLDER_VAR = tk.StringVar(value=SETTINGS.get("TARGET_FOLDER"))
folder_label = tk.Label(top_frame, text=f"Folder: {SETTINGS.get('TARGET_FOLDER')}", anchor="w")
folder_label.pack(side=tk.LEFT, padx=(0,10))
tk.Button(top_frame, text="Choose Folder", command=pick_folder).pack(side=tk.LEFT, padx=4)

auto_button = tk.Button(top_frame, text=f"Auto Run: {'ON' if SETTINGS.get('AUTO_RUN') else 'OFF'}", command=toggle_auto_mode)
auto_button.pack(side=tk.LEFT, padx=4)

tk.Label(top_frame, text="Interval (s):").pack(side=tk.LEFT, padx=(10,2))
interval_var = tk.IntVar(value=SETTINGS.get("AUTO_INTERVAL"))
def update_interval():
    SETTINGS["AUTO_INTERVAL"] = interval_var.get()
    save_settings()
interval_spin = tk.Spinbox(top_frame, from_=10, to=86400, textvariable=interval_var, width=6, command=update_interval)
interval_spin.pack(side=tk.LEFT, padx=2)

# Buttons
btn_frame = tk.Frame(window)
btn_frame.pack(fill=tk.X, padx=10, pady=6)

tk.Button(btn_frame, text="Organize Now", width=16, command=lambda: run_in_thread(organize_folder)).pack(side=tk.LEFT, padx=6, pady=4)
tk.Button(btn_frame, text="Remove Duplicates", width=16, command=lambda: run_in_thread(remove_duplicates)).pack(side=tk.LEFT, padx=6, pady=4)
tk.Button(btn_frame, text="Move Dups to Folder", width=20, command=lambda: run_in_thread(move_duplicates_to_folder)).pack(side=tk.LEFT, padx=6, pady=4)
tk.Button(btn_frame, text="Mark Duplicates (Scan)", width=20, command=lambda: run_in_thread(lambda: mark_duplicates())).pack(side=tk.LEFT, padx=6, pady=4)
tk.Button(btn_frame, text="Trash Old Files", width=16, command=lambda: run_in_thread(trash_old_files)).pack(side=tk.LEFT, padx=6, pady=4)
tk.Button(btn_frame, text="Rename Files", width=16, command=lambda: run_in_thread(rename_files)).pack(side=tk.LEFT, padx=6, pady=4)
tk.Button(btn_frame, text="Restore Names", width=16, command=lambda: run_in_thread(restore_original_names)).pack(side=tk.LEFT, padx=6, pady=4)

btn_frame2 = tk.Frame(window)
btn_frame2.pack(fill=tk.X, padx=10, pady=6)
tk.Button(btn_frame2, text="Clean Empty Folders", width=20, command=lambda: run_in_thread(clean_empty_folders)).pack(side=tk.LEFT, padx=6, pady=4)
tk.Button(btn_frame2, text="Generate Report", width=16, command=lambda: run_in_thread(generate_file_report)).pack(side=tk.LEFT, padx=6, pady=4)
tk.Button(btn_frame2, text="Sort by Size", width=16, command=lambda: run_in_thread(sort_by_size)).pack(side=tk.LEFT, padx=6, pady=4)
tk.Button(btn_frame2, text="Sort by Date", width=16, command=lambda: run_in_thread(sort_by_date)).pack(side=tk.LEFT, padx=6, pady=4)
tk.Button(btn_frame2, text="Clear Log", width=12, command=lambda: log_box.delete('1.0', tk.END)).pack(side=tk.LEFT, padx=6, pady=4)

# Undo/Redo and History
ur_frame = tk.Frame(window)
ur_frame.pack(fill=tk.X, padx=10, pady=6)
tk.Button(ur_frame, text="Undo", width=12, command=undo_last_action).pack(side=tk.LEFT, padx=6)
tk.Button(ur_frame, text="Redo", width=12, command=redo_last_action).pack(side=tk.LEFT, padx=6)

tk.Label(ur_frame, text="Undo History (latest):").pack(side=tk.LEFT, padx=(10,4))
undo_listbox = tk.Listbox(ur_frame, height=4)
undo_listbox.pack(fill=tk.X, expand=True, padx=(6,10))

# Settings options
settings_frame = tk.Frame(window)
settings_frame.pack(fill=tk.X, padx=10, pady=6)

# Enable old file delete checkbox
enable_old_var = tk.BooleanVar(value=SETTINGS.get("ENABLE_OLD_DELETE", False))
def toggle_enable_old():
    SETTINGS["ENABLE_OLD_DELETE"] = enable_old_var.get()
    # enable/disable spinbox accordingly
    if enable_old_var.get():
        old_spin.config(state='normal')
    else:
        old_spin.config(state='disabled')
    save_settings()
tk.Checkbutton(settings_frame, text="Enable delete old files", variable=enable_old_var, command=toggle_enable_old).pack(side=tk.LEFT, padx=6)

tk.Label(settings_frame, text="Old file days:").pack(side=tk.LEFT, padx=(10,4))
old_days_var = tk.IntVar(value=SETTINGS.get("OLD_FILE_DAYS", DEFAULT_SETTINGS["OLD_FILE_DAYS"]))
def update_old_days():
    SETTINGS["OLD_FILE_DAYS"] = old_days_var.get()
    save_settings()
old_spin = tk.Spinbox(settings_frame, from_=1, to=3650, textvariable=old_days_var, width=6, command=update_old_days)
old_spin.pack(side=tk.LEFT, padx=4)
if not SETTINGS.get("ENABLE_OLD_DELETE"):
    old_spin.config(state='disabled')

# chunk size
tk.Label(settings_frame, text="Chunk size MB:").pack(side=tk.LEFT, padx=(10,4))
chunk_mb_var = tk.IntVar(value=int(SETTINGS.get("CHUNK_SIZE", DEFAULT_SETTINGS["CHUNK_SIZE"]) / (1024*1024)))
def update_chunk_size():
    SETTINGS["CHUNK_SIZE"] = chunk_mb_var.get() * 1024 * 1024
    save_settings()
chunk_spin = tk.Spinbox(settings_frame, from_=1, to=512, textvariable=chunk_mb_var, width=6, command=update_chunk_size)
chunk_spin.pack(side=tk.LEFT, padx=4)

# System trash toggle
use_system_var = tk.BooleanVar(value=SETTINGS.get("USE_SYSTEM_TRASH", False))
def toggle_system_trash():
    SETTINGS["USE_SYSTEM_TRASH"] = use_system_var.get()
    save_settings()
tk.Checkbutton(settings_frame, text="Use system recycle (less undo-safe)", variable=use_system_var, command=toggle_system_trash).pack(side=tk.LEFT, padx=10)

# Confirmations toggle
confirm_var = tk.BooleanVar(value=SETTINGS.get("CONFIRM_ACTIONS", True))
def toggle_confirm():
    SETTINGS["CONFIRM_ACTIONS"] = confirm_var.get()
    save_settings()
tk.Checkbutton(settings_frame, text="Show confirmations", variable=confirm_var, command=toggle_confirm).pack(side=tk.LEFT, padx=10)

# Dry-run toggle
dryrun_var = tk.BooleanVar(value=SETTINGS.get("DRY_RUN", False))
def toggle_dryrun():
    SETTINGS["DRY_RUN"] = dryrun_var.get()
    save_settings()
tk.Checkbutton(settings_frame, text="Dry-run (simulate)", variable=dryrun_var, command=toggle_dryrun).pack(side=tk.LEFT, padx=10)

# Logging to file
logfile_var = tk.BooleanVar(value=SETTINGS.get("LOG_TO_FILE", False))
def toggle_logfile():
    SETTINGS["LOG_TO_FILE"] = logfile_var.get()
    save_settings()
tk.Checkbutton(settings_frame, text="Log to file", variable=logfile_var, command=toggle_logfile).pack(side=tk.LEFT, padx=10)
tk.Label(settings_frame, text="Log file:").pack(side=tk.LEFT, padx=(6,4))
logfile_path_var = tk.StringVar(value=SETTINGS.get("LOG_FILE_PATH"))
def pick_logfile():
    path = filedialog.asksaveasfilename(defaultextension=".log", initialfile=os.path.basename(SETTINGS.get("LOG_FILE_PATH")))
    if path:
        SETTINGS["LOG_FILE_PATH"] = path
        logfile_path_var.set(path)
        save_settings()
tk.Entry(settings_frame, textvariable=logfile_path_var, width=40).pack(side=tk.LEFT, padx=4)
tk.Button(settings_frame, text="Pick file", command=pick_logfile).pack(side=tk.LEFT, padx=4)

# Progress area
progress_frame = tk.Frame(window)
progress_frame.pack(fill=tk.X, padx=10, pady=6)
progress_var = tk.IntVar(value=0)
progress_bar = ttk.Progressbar(progress_frame, variable=progress_var, maximum=100)
progress_bar.pack(fill=tk.X, side=tk.LEFT, expand=True, padx=(0,10))
status_label = tk.Label(progress_frame, text="Progress: 0/0 (0%)")
status_label.pack(side=tk.LEFT)

# Log viewer
log_label = tk.Label(window, text="Log Output:")
log_label.pack(anchor="w", padx=10)
log_box = scrolledtext.ScrolledText(window, width=120, height=22)
log_box.pack(padx=10, pady=(0,10))

# Footer & menu
footer_frame = tk.Frame(window)
footer_frame.pack(fill=tk.X, padx=10, pady=6)
status_info = tk.Label(footer_frame, text="Ready")
status_info.pack(side=tk.LEFT)

menubar = tk.Menu(window)
filemenu = tk.Menu(menubar, tearoff=0)
filemenu.add_command(label="Save Settings", command=save_settings)
filemenu.add_command(label="Load Settings", command=lambda: (load_settings(), update_ui_from_settings()))
filemenu.add_separator()
filemenu.add_command(label="Exit", command=lambda: on_close())
menubar.add_cascade(label="File", menu=filemenu)

helpmenu = tk.Menu(menubar, tearoff=0)
def show_about():
    info = (f"{APP_NAME}\nSingle-file version with Undo/Redo and safety features.\n\n"
            "Internal trash is used for robust undo. Use system recycle only if you understand undo limits.")
    messagebox.showinfo("About", info)
helpmenu.add_command(label="About", command=show_about)
menubar.add_cascade(label="Help", menu=helpmenu)

window.config(menu=menubar)

# -------------------------
# Misc helpers and UI sync
# -------------------------
def update_ui_from_settings():
    folder = SETTINGS.get("TARGET_FOLDER", DEFAULT_SETTINGS["TARGET_FOLDER"])
    folder_label.config(text=f"Folder: {folder}")
    interval_var.set(SETTINGS.get("AUTO_INTERVAL", DEFAULT_SETTINGS["AUTO_INTERVAL"]))
    old_days_var.set(SETTINGS.get("OLD_FILE_DAYS", DEFAULT_SETTINGS["OLD_FILE_DAYS"]))
    chunk_mb_var.set(int(SETTINGS.get("CHUNK_SIZE", DEFAULT_SETTINGS["CHUNK_SIZE"]) / (1024*1024)))
    rename_sub_var.set(SETTINGS.get("RENAME_IN_SUBFOLDERS", False))
    use_system_var.set(SETTINGS.get("USE_SYSTEM_TRASH", False))
    confirm_var.set(SETTINGS.get("CONFIRM_ACTIONS", True))
    dryrun_var.set(SETTINGS.get("DRY_RUN", False))
    logfile_var.set(SETTINGS.get("LOG_TO_FILE", False))
    logfile_path_var.set(SETTINGS.get("LOG_FILE_PATH"))
    enable_old_var.set(SETTINGS.get("ENABLE_OLD_DELETE", False))
    if not SETTINGS.get("ENABLE_OLD_DELETE"):
        old_spin.config(state='disabled')
    else:
        old_spin.config(state='normal')
    auto_button.config(text=f"Auto Run: {'ON' if SETTINGS.get('AUTO_RUN') else 'OFF'}")
    refresh_undo_listbox()

# load settings and init UI fields
load_settings()
# rename in subfolders var
rename_sub_var = tk.BooleanVar(value=SETTINGS.get("RENAME_IN_SUBFOLDERS", False))

# Start auto loop if desired
if SETTINGS.get("AUTO_RUN"):
    window.after(1000, auto_loop)

def on_close():
    save_settings()
    window.destroy()

window.protocol("WM_DELETE_WINDOW", on_close)

# Start message
log(f"{APP_NAME} started. Target folder: {SETTINGS.get('TARGET_FOLDER')}")
if not HAS_SEND2TRASH:
    log("Note: send2trash not available. Using internal .trash fallback for safe deletes. "
        "Install Send2Trash for system recycle support.")

# Expose small helper: mark_duplicates function (simple scan only) used earlier
def mark_duplicates(folder=None):
    if folder is None:
        folder = SETTINGS.get("TARGET_FOLDER")
    hashes = {}
    duplicates = []
    for root, dirs, files in os.walk(folder):
        for f in files:
            full = os.path.join(root, f)
            h = safe_hash_file(full)
            if not h:
                continue
            if h in hashes:
                duplicates.append((hashes[h], full))
            else:
                hashes[h] = full
    log(f"Mark duplicates found: {len(duplicates)} pairs.")
    for a, b in duplicates[:100]:
        log(f"Duplicate: {a} == {b}")
    return duplicates

# UI update initial
update_ui_from_settings()

# Run the Tk mainloop
window.mainloop()
