#!/usr/bin/env python3
"""
easymon — a system monitor for humans
Run: python3 easymon.py
"""

import curses
import psutil
import time
import threading
import subprocess
import re
import platform
from collections import deque
from datetime import timedelta

IS_MACOS = platform.system() == "Darwin"

# ─── macOS-accurate helpers ───────────────────────────────────────────────────

def get_real_ram_bytes():
    """On macOS, sysctl hw.memsize gives physical unified memory bytes.
    M1/M2 chips report slightly more than the marketing number (e.g. 17.18 GB for a '16 GB' chip)
    because of unified memory addressing. We return raw bytes for math, but display the
    rounded marketing tier."""
    if IS_MACOS:
        try:
            out = subprocess.check_output(['sysctl', '-n', 'hw.memsize'],
                                          stderr=subprocess.DEVNULL).strip()
            return int(out)
        except Exception:
            pass
    return psutil.virtual_memory().total

def marketing_ram_gb(raw_bytes):
    """Round raw unified-memory bytes to nearest standard RAM tier for user-facing display."""
    gb = raw_bytes / 1e9
    for tier in [4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256]:
        if gb <= tier * 1.15:
            return tier
    return round(gb)

def get_real_disk():
    """
    Returns (used_bytes, total_bytes, hard_free_bytes, pct, purgeable_bytes).

    On macOS (10.15+ APFS):
      - 'diskutil info /System/Volumes/Data' gives all values accurately.
      - Volume Used Space  = what's actually used  (matches Finder / Activity Monitor)
      - Volume Free Space  = hard_free + purgeable  (what System Settings shows)
      - Volume Purgeable Space = caches macOS can evict on demand
      - Volume Available Space = hard free only (usable right now, per df)
    Fallback: df -k on the Data volume, then /.
    """
    if IS_MACOS:
        # Primary: diskutil info on the Data volume
        for vol in ['/System/Volumes/Data', '/']:
            try:
                out = subprocess.check_output(
                    ['diskutil', 'info', vol], stderr=subprocess.DEVNULL
                ).decode()

                def _bytes(label):
                    # Handles both "Label: 494,384,795,648 Bytes" (old)
                    # and "Label: 494.4 GB (494384795648 Bytes) ..." (new macOS format)
                    m = re.search(rf'{re.escape(label)}:[^\n]*?([\d,]+)\s*Bytes', out)
                    return int(m.group(1).replace(',', '')) if m else None

                # Try both Container-level (newer macOS) and Volume-level (older) labels
                total     = (_bytes('Container Total Space') or _bytes('Volume Total Space')
                             or _bytes('Disk Size'))
                hard_free = _bytes('Container Free Space') or _bytes('Volume Available Space')
                purgeable = _bytes('Volume Purgeable Space') or 0
                free_incl = _bytes('Volume Free Space') or (
                    (hard_free + purgeable) if hard_free is not None else None)

                if total and hard_free is not None and total > 50_000_000_000:
                    # Compute used at container level so it matches Activity Monitor
                    used = total - hard_free - purgeable
                    pct  = used / total * 100
                    return used, total, hard_free, pct, purgeable
            except Exception:
                pass

        # Fallback: df -k
        for mount in ['/System/Volumes/Data', '/']:
            try:
                out = subprocess.check_output(
                    ['df', '-k', mount], stderr=subprocess.DEVNULL
                ).decode().strip().splitlines()
                if len(out) >= 2:
                    p = out[1].split()
                    total = int(p[1]) * 1024
                    used  = int(p[2]) * 1024
                    free  = int(p[3]) * 1024
                    pct   = used / total * 100 if total else 0
                    if total > 50_000_000_000:
                        return used, total, free, pct, 0
            except Exception:
                pass

    # Linux / last resort
    d = psutil.disk_usage('/')
    return d.used, d.total, d.free, d.percent, 0


def get_vm_stat():
    """
    Parse macOS vm_stat for accurate memory pressure breakdown.
    Returns dict with keys: free, active, inactive, wired, compressed, page_size (all in bytes).
    """
    if not IS_MACOS:
        return None
    try:
        out = subprocess.check_output(['vm_stat'], stderr=subprocess.DEVNULL).decode()
        page_size = 4096
        m = re.search(r'page size of (\d+) bytes', out)
        if m:
            page_size = int(m.group(1))
        def pages(label):
            m2 = re.search(rf'{re.escape(label)}:\s+([\d]+)', out)
            return int(m2.group(1)) * page_size if m2 else 0
        return {
            'free':       pages('Pages free'),
            'active':     pages('Pages active'),
            'inactive':   pages('Pages inactive'),
            'wired':      pages('Pages wired down'),
            'compressed': pages('Pages occupied by compressor'),
            'page_size':  page_size,
        }
    except Exception:
        return None

def get_swap_bytes():
    try:
        sw = psutil.swap_memory()
        return sw.used
    except Exception:
        return 0


# ─── Background CPU sampler ───────────────────────────────────────────────────
# On Apple Silicon, cpu_percent(interval=None) returns near-zero.
# We sample in a background thread over a real 1-second window.
# Per-process CPU is also measured over a real interval using a persistent
# dict of Process objects — never re-created each cycle.

class CPUSampler:
    INTERVAL = 1.0

    def __init__(self):
        self.total   = 0.0
        self.percpu  = []
        self._procs  = {}   # pid -> psutil.Process (kept alive for accurate cpu_percent)
        self._lock   = threading.Lock()
        self._stop   = threading.Event()

        # Prime the counters
        psutil.cpu_percent(interval=None)
        psutil.cpu_percent(interval=None, percpu=True)

        # Pre-warm all process cpu counters
        for p in psutil.process_iter():
            try:
                p.cpu_percent()
                self._procs[p.pid] = p
            except Exception:
                pass

        t = threading.Thread(target=self._loop, daemon=True)
        t.start()

    def _loop(self):
        while not self._stop.is_set():
            # Pass 1: prime all counters (discard values)
            psutil.cpu_percent(interval=None)
            psutil.cpu_percent(interval=None, percpu=True)

            snapshot = {}
            for p in psutil.process_iter(['pid', 'name']):
                try:
                    p.cpu_percent()          # initialise counter, discard value
                    snapshot[p.pid] = p
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    pass

            time.sleep(self.INTERVAL)

            # Pass 2: read real deltas after the sleep window
            percpu = psutil.cpu_percent(interval=None, percpu=True)
            total  = sum(percpu) / len(percpu) if percpu else 0.0  # consistent with percpu

            proc_data = []
            for pid, p in snapshot.items():
                try:
                    cpu_p  = p.cpu_percent()
                    mem_mb = p.memory_info().rss / 1e6
                    proc_data.append({
                        'name':   p.name(),
                        'cpu':    cpu_p,
                        'mem_mb': mem_mb,
                    })
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    pass

            self._procs = snapshot   # keep for reference; cleaned implicitly next iteration

            proc_data.sort(key=lambda x: x['cpu'], reverse=True)

            with self._lock:
                self.total   = total
                self.percpu  = percpu
                self._proc_snapshot = proc_data[:10]

    def get(self):
        with self._lock:
            return (self.total,
                    list(self.percpu),
                    list(getattr(self, '_proc_snapshot', [])))

    def stop(self):
        self._stop.set()


# ─── Plain-English Helpers ────────────────────────────────────────────────────

def cpu_explain(pct):
    if pct < 10:   return "Near idle — processor is barely doing anything."
    elif pct < 25: return "Light work — browsing, music, background tasks. Snappy."
    elif pct < 50: return "Moderate load — something real running, like a video call or build."
    elif pct < 75: return "Working hard — juggling a lot. Things may feel slightly slower."
    elif pct < 90: return "Heavy load — something demanding. Check the process list."
    else:          return "Near maximum! CPU is maxed out. Close heavy apps immediately."

def cpu_label(pct):
    if pct < 25:   return "Relaxed",   "green"
    elif pct < 50: return "Moderate",  "green"
    elif pct < 75: return "Busy",      "yellow"
    elif pct < 90: return "Heavy",     "yellow"
    else:          return "Maxed Out", "red"

def mem_label_and_explain(app_gb, wire_gb, comp_gb, cached_gb, avail_gb, total_gb, swap_gb):
    avail_pct = avail_gb / total_gb * 100 if total_gb > 0 else 0
    if swap_gb > 0.05:
        lbl, clr = "Swapping", "red"
        expl = (f"macOS is using {swap_gb:.2f} GB of swap (disk as overflow) — "
                "things will feel sluggish. Close apps to free RAM.")
    elif comp_gb > 2.0:
        lbl, clr = "Compressed", "yellow"
        expl = (f"{comp_gb:.2f} GB compressed to save space. "
                f"{avail_gb:.2f} GB still free. Memory is getting tight.")
    elif avail_pct < 15:
        lbl, clr = "Tight", "yellow"
        expl = (f"Only {avail_gb:.2f} GB ({avail_pct:.1f}%) free. "
                "macOS is actively managing memory. Close unused apps.")
    elif avail_pct < 35:
        lbl, clr = "Moderate", "yellow"
        expl = (f"{avail_gb:.2f} GB free, {cached_gb:.2f} GB cached (reclaimable). "
                "Comfortable — macOS will reclaim cache if it needs to.")
    else:
        lbl, clr = "Comfortable", "green"
        expl = (f"{avail_gb:.2f} GB genuinely free. {cached_gb:.2f} GB cached (instantly recyclable). "
                "Plenty of headroom.")
    return lbl, clr, expl

def disk_label_and_explain(free_gb, purgeable_gb, total_gb, pct):
    # free_gb = hard free (usable right now, per df)
    # purgeable_gb = cache macOS can auto-evict (shown in System Settings as part of "available")
    effective_free = free_gb + purgeable_gb
    if pct < 50:
        lbl, clr = "Plenty", "green"
    elif pct < 70:
        lbl, clr = "Getting Full", "green"
    elif pct < 85:
        lbl, clr = "Low", "yellow"
    elif pct < 93:
        lbl, clr = "Very Low", "yellow"
    else:
        lbl, clr = "Critical", "red"

    if purgeable_gb > 1.0:
        expl = (f"{free_gb:.1f} GB immediately free + {purgeable_gb:.1f} GB purgeable "
                f"= {effective_free:.1f} GB recoverable. "
                f"(System Settings shows ~{effective_free:.0f} GB available.)")
    else:
        expl = f"{free_gb:.1f} GB free — " + (
            "storage is in great shape." if pct < 50 else
            "getting fuller, no immediate action needed." if pct < 70 else
            "consider clearing old files or downloads soon." if pct < 85 else
            "a full disk slows everything — clean up soon." if pct < 93 else
            "free space urgently!")
    return lbl, clr, expl

def net_explain(sent_mb, recv_mb):
    if recv_mb < 0.005 and sent_mb < 0.005:
        return "Network is quiet — just routine background chatter."
    elif recv_mb > 10:
        return f"Heavy download at {recv_mb:.2f} MB/s — large file, update, or stream."
    elif recv_mb > 1:
        return f"Active download at {recv_mb:.2f} MB/s — sync or stream in progress."
    elif sent_mb > 2:
        return f"Uploading at {sent_mb:.2f} MB/s — backup or file sync."
    else:
        return f"Light traffic  ↓{recv_mb:.3f}  ↑{sent_mb:.3f} MB/s. Normal background activity."

def proc_tag(name):
    n = name.lower()
    if n in {"chrome","firefox","safari","opera","brave","edge","chromium"}: return "browser"
    if n in {"python3","python","node","java","ruby","cargo","gcc","make",
             "nvim","vim","code","cursor","xcode","swiftc","clang"}:         return "dev"
    if n in {"kernel_task","launchd","systemd","kworker","init","sshd","cron",
             "windowserver","loginwindow","opendirectoryd","sysmond",
             "iconservicesagent","trustd","tccd","coreaudiod","talagentd",
             "dock","notificationcenter","usernoted","cfprefsd"}:             return "system"
    if n in {"spotify","vlc","mpv","music","itunes","rhythmbox"}:             return "media"
    if n in {"bash","zsh","sh","fish","terminal","iterm2","tmux",
             "alacritty","kitty"}:                                            return "terminal"
    return "app"

def overall_status(cpu_pct, mem_clr, disk_pct, swap_gb):
    issues = []
    if cpu_pct > 85:       issues.append(("CPU is maxed out", "red"))
    elif cpu_pct > 60:     issues.append(("CPU under heavy load", "yellow"))
    if swap_gb > 0.05:     issues.append(("system is using swap memory", "red"))
    if mem_clr == "red":   issues.append(("memory critically full", "red"))
    elif mem_clr == "yellow": issues.append(("memory getting tight", "yellow"))
    if disk_pct > 93:      issues.append(("disk critically full", "red"))
    elif disk_pct > 85:    issues.append(("disk getting full", "yellow"))
    if not issues:
        return "Everything looks healthy — no action needed.", "green"
    sev  = "red" if any(c == "red" for _, c in issues) else "yellow"
    desc = ", and ".join(t for t, _ in issues)
    return f"Heads up: {desc}. See details below.", sev

def format_uptime(s):
    td = timedelta(seconds=int(s))
    h, r = divmod(td.seconds, 3600)
    m = r // 60
    return f"{td.days}d {h}h {m}m" if td.days else f"{h}h {m}m"

def sparkline(history, width=20):
    blocks = " ▁▂▃▄▅▆▇█"
    if not history: return " " * width
    data = list(history)[-width:]
    mx   = max(data) if max(data) > 0 else 1
    return "".join(blocks[min(8, int(v / mx * 8))] for v in data)

def bar(pct, width=28):
    filled = max(0, min(width, int(pct / 100 * width)))
    return "█" * filled + "░" * (width - filled)

def core_color(pct):
    return "green" if pct < 40 else ("yellow" if pct < 75 else "red")


# ─── Color helpers ────────────────────────────────────────────────────────────

_CP = {}

def init_colors():
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_GREEN,  -1)
    curses.init_pair(2, curses.COLOR_YELLOW, -1)
    curses.init_pair(3, curses.COLOR_RED,    -1)
    curses.init_pair(4, curses.COLOR_CYAN,   -1)
    curses.init_pair(5, curses.COLOR_WHITE,  -1)
    curses.init_pair(6, 8,                   -1)
    _CP.update({"green":1,"yellow":2,"red":3,"cyan":4,"white":5,"dim":6})

def cp(name): return curses.color_pair(_CP.get(name, 5))


# ─── Draw helpers ─────────────────────────────────────────────────────────────

def sa(win, y, x, text, attr=0):
    H, W = win.getmaxyx()
    if y < 0 or y >= H or x < 0 or x >= W: return
    avail = W - x - 1
    if avail <= 0: return
    try: win.addstr(y, x, str(text)[:avail], attr)
    except curses.error: pass

def sec_hdr(win, y, x, icon, title, w):
    label = f" {icon}  {title} "
    sa(win, y, x, label, cp("cyan") | curses.A_BOLD)
    sa(win, y, x + len(label), "─" * max(0, w - len(label) - x), cp("dim"))

def bdg(win, y, x, label, color):
    b = f"[{label}]"
    sa(win, y, x, b, cp(color) | curses.A_BOLD)
    return x + len(b)

def draw_bar(win, y, x, pct, color, bw=28):
    sa(win, y, x, bar(pct, bw), cp(color))
    sa(win, y, x + bw, f" {pct:5.1f}%", cp(color) | curses.A_BOLD)

def wrap(text, width):
    words = text.split(); lines, cur = [], ""
    for w in words:
        if len(cur) + len(w) + 1 <= width: cur = (cur + " " + w).strip()
        else:
            if cur: lines.append(cur)
            cur = w
    if cur: lines.append(cur)
    return lines


# ─── Main draw loop ───────────────────────────────────────────────────────────

def draw(stdscr, sampler, cpu_hist, mem_hist):
    curses.curs_set(0)
    stdscr.nodelay(True)
    init_colors()

    net_prev = psutil.net_io_counters()
    last_t   = time.time()
    real_ram = get_real_ram_bytes()   # fetch once; doesn't change
    REFRESH  = 3.0

    while True:
        now = time.time()

        # ── CPU ───────────────────────────────────────────────────────────────
        cpu_pct, cpu_per_core, top_procs = sampler.get()
        num_cores = len(cpu_per_core) if cpu_per_core else psutil.cpu_count(logical=True)

        # ── Memory ────────────────────────────────────────────────────────────
        total_ram = real_ram / 1e9
        vms = get_vm_stat()
        if vms and IS_MACOS:
            # Use vm_stat for accurate macOS breakdown
            free_gb   = vms['free']       / 1e9
            active_gb = vms['active']     / 1e9
            inact_gb  = vms['inactive']   / 1e9
            wire_gb   = vms['wired']      / 1e9
            comp_gb   = vms['compressed'] / 1e9
            # macOS "available" = free + inactive (reclaimable cache)
            avail_gb  = (vms['free'] + vms['inactive']) / 1e9
            cached_gb = inact_gb
            app_gb    = active_gb
        else:
            vm        = psutil.virtual_memory()
            total_ram = vm.total / 1e9
            avail_gb  = vm.available / 1e9
            free_gb   = vm.free      / 1e9 if hasattr(vm, 'free') else avail_gb
            wire_gb   = getattr(vm, 'wired',  vm.used - vm.active if hasattr(vm,'active') else 0) / 1e9
            app_gb    = getattr(vm, 'active', vm.used) / 1e9
            comp_gb   = getattr(vm, 'compressed', 0) / 1e9
            cached_gb = getattr(vm, 'inactive', 0) / 1e9
        swap_gb   = get_swap_bytes() / 1e9
        used_gb   = total_ram - avail_gb
        used_pct  = used_gb / total_ram * 100 if total_ram > 0 else 0
        avail_pct = avail_gb / total_ram * 100 if total_ram > 0 else 0

        mem_lbl, mem_clr, mem_expl = mem_label_and_explain(
            app_gb, wire_gb, comp_gb, cached_gb, avail_gb, total_ram, swap_gb)

        # ── Disk ──────────────────────────────────────────────────────────────
        disk_used, disk_tot, disk_free_bytes, disk_pct, disk_purgeable = get_real_disk()
        disk_used_gb      = disk_used       / 1e9
        disk_tot_gb       = disk_tot        / 1e9
        disk_free_gb      = disk_free_bytes / 1e9
        disk_purgeable_gb = disk_purgeable  / 1e9
        disk_lbl, disk_clr, disk_expl = disk_label_and_explain(disk_free_gb, disk_purgeable_gb, disk_tot_gb, disk_pct)
        # ── Network ───────────────────────────────────────────────────────────
        net_cur  = psutil.net_io_counters()
        dt       = max(now - last_t, 0.1)
        net_recv = max(0.0, (net_cur.bytes_recv - net_prev.bytes_recv) / 1e6 / dt)
        net_sent = max(0.0, (net_cur.bytes_sent - net_prev.bytes_sent) / 1e6 / dt)
        net_prev = net_cur
        last_t   = now

        # ── Misc ──────────────────────────────────────────────────────────────
        uptime_s = time.time() - psutil.boot_time()
        try:
            batt = psutil.sensors_battery()
            batt_str = (f"{batt.percent:.1f}% {'(charging)' if batt.power_plugged else '(on battery)'}"
                        if batt else "N/A")
        except Exception:
            batt_str = "N/A"

        cpu_hist.append(cpu_pct)
        mem_hist.append(used_pct)

        # ── Render ────────────────────────────────────────────────────────────
        stdscr.erase()
        H, W   = stdscr.getmaxyx()
        col_w  = (W - 4) // 2
        expl_w = col_w - 4
        lx, rx = 2, 2 + col_w + 2

        now_str = time.strftime("%H:%M:%S")
        sa(stdscr, 0, lx, "easymon  —  system monitor for humans", cp("cyan") | curses.A_BOLD)
        sa(stdscr, 0, W - len(now_str) - 2, now_str, cp("dim"))
        sa(stdscr, 1, lx, "─" * (W - 4), cp("dim"))

        omsg, osev = overall_status(cpu_pct, mem_clr, disk_pct, swap_gb)
        sa(stdscr, 2, lx, "✓ " if osev == "green" else "! ", cp(osev) | curses.A_BOLD)
        sa(stdscr, 2, lx + 2, omsg, cp("white"))

        row = rrow = 4

        # ── CPU (left) ────────────────────────────────────────────────────────
        sec_hdr(stdscr, row, lx, "⚡", "CPU  ·  Processor", col_w)
        row += 1

        cpu_lbl, cpu_clr = cpu_label(cpu_pct)
        bdg(stdscr, row, lx, cpu_lbl, cpu_clr)
        sa(stdscr, row, lx + len(cpu_lbl) + 3, f"avg across {num_cores} cores", cp("dim"))
        sa(stdscr, row, lx + col_w - 22, sparkline(cpu_hist, 18), cp(cpu_clr))
        row += 1
        draw_bar(stdscr, row, lx, cpu_pct, cpu_clr)
        row += 1

        if cpu_per_core:
            cpr = 2
            cw  = (col_w - 2) // cpr
            for i, v in enumerate(cpu_per_core):
                cx = lx + (i % cpr) * cw
                cy = row + (i // cpr)
                cc = core_color(v)
                # compact bar: 8 chars wide
                filled = max(0, min(8, int(v / 100 * 8)))
                mini   = "█" * filled + "░" * (8 - filled)
                sa(stdscr, cy, cx,      f"C{i:<2}", cp("dim"))
                sa(stdscr, cy, cx + 3,  mini, cp(cc))
                sa(stdscr, cy, cx + 12, f"{v:5.1f}%", cp(cc) | curses.A_BOLD)
            row += (len(cpu_per_core) + cpr - 1) // cpr

        for line in wrap(cpu_explain(cpu_pct), expl_w):
            sa(stdscr, row, lx, line, cp("dim")); row += 1

        # ── Memory (right) ────────────────────────────────────────────────────
        sec_hdr(stdscr, rrow, rx, "🧠", "Memory  ·  RAM", col_w - 2)
        rrow += 1
        bdg(stdscr, rrow, rx, mem_lbl, mem_clr)
        display_ram_gb = marketing_ram_gb(real_ram)
        sa(stdscr, rrow, rx + len(mem_lbl) + 3,
           f"{used_gb:.2f} / {display_ram_gb} GB used", cp("dim"))
        sa(stdscr, rrow, rx + col_w - 22, sparkline(mem_hist, 18), cp(mem_clr))
        rrow += 1
        draw_bar(stdscr, rrow, rx, used_pct, mem_clr)
        rrow += 1

        # Breakdown row (matches Activity Monitor fields exactly)
        bd = (f"app {app_gb:.2f}  wired {wire_gb:.2f}  "
              f"compr {comp_gb:.2f}  cached {cached_gb:.2f}  swap {swap_gb:.2f}  [GB]")
        sa(stdscr, rrow, rx, bd, cp("dim"))
        rrow += 1

        # Pressure badge + free
        sa(stdscr, rrow, rx, "Pressure  ", cp("dim"))
        pres_lbl = ("Swapping"   if swap_gb > 0.05 else
                    "Compressed" if comp_gb  > 2.0  else
                    "High"       if avail_pct < 15   else
                    "Moderate"   if avail_pct < 35   else "Normal")
        pres_clr = ("red"    if swap_gb > 0.05 else
                    "yellow" if (comp_gb > 2.0 or avail_pct < 35) else "green")
        end_x = bdg(stdscr, rrow, rx + 10, pres_lbl, pres_clr)
        sa(stdscr, rrow, end_x + 2,
           f"avail {avail_gb:.2f} GB  ({avail_pct:.1f}%)", cp("dim"))
        rrow += 1
        for line in wrap(mem_expl, expl_w):
            sa(stdscr, rrow, rx, line, cp("dim")); rrow += 1

        row = max(row, rrow) + 1

        # ── Disk (left) ───────────────────────────────────────────────────────
        sec_hdr(stdscr, row, lx, "💾", "Storage  ·  Disk", col_w)
        row += 1
        bdg(stdscr, row, lx, disk_lbl, disk_clr)
        row += 1
        draw_bar(stdscr, row, lx, disk_pct, disk_clr)
        sa(stdscr, row, lx + 36,
           f"{disk_used_gb:.1f}/{disk_tot_gb:.1f} GB", cp("dim"))
        row += 1
        for line in wrap(disk_expl, expl_w):
            sa(stdscr, row, lx, line, cp("dim")); row += 1

        # ── Network (right) ───────────────────────────────────────────────────
        netrow = rrow
        sec_hdr(stdscr, netrow, rx, "📡", "Network", col_w - 2)
        netrow += 1
        sa(stdscr, netrow, rx, "↓ Download  ", cp("cyan"))
        sa(stdscr, netrow, rx+12, f"{net_recv:8.3f} MB/s", cp("white") | curses.A_BOLD)
        netrow += 1
        sa(stdscr, netrow, rx, "↑ Upload    ", cp("yellow"))
        sa(stdscr, netrow, rx+12, f"{net_sent:8.3f} MB/s", cp("white") | curses.A_BOLD)
        netrow += 1
        for line in wrap(net_explain(net_sent, net_recv), expl_w):
            sa(stdscr, netrow, rx, line, cp("dim")); netrow += 1

        row = max(row, netrow) + 1

        # ── Processes ─────────────────────────────────────────────────────────
        if row < H - 6:
            sec_hdr(stdscr, row, lx, "🔍",
                    "Top Processes  ·  what's using your resources", W - 6)
            row += 1
            sa(stdscr, row, lx,    f"{'NAME':<22}", cp("dim") | curses.A_BOLD)
            sa(stdscr, row, lx+22, f"{'TYPE':<10}", cp("dim") | curses.A_BOLD)
            sa(stdscr, row, lx+32, f"{'CPU':>7}",   cp("dim") | curses.A_BOLD)
            sa(stdscr, row, lx+40, f"{'MEM MB':>8}", cp("dim") | curses.A_BOLD)
            sa(stdscr, row, lx+49, "  BAR",          cp("dim") | curses.A_BOLD)
            row += 1
            for p in top_procs:
                if row >= H - 3: break
                name  = p['name'][:21]
                cpu_p = p['cpu']
                mem_m = p['mem_mb']
                tag   = proc_tag(name)
                pc    = "green" if cpu_p < 20 else ("yellow" if cpu_p < 60 else "red")
                sa(stdscr, row, lx,    f"{name:<22}", cp("white"))
                sa(stdscr, row, lx+22, f"{tag:<10}",  cp("dim"))
                sa(stdscr, row, lx+32, f"{cpu_p:6.1f}%", cp(pc) | curses.A_BOLD)
                sa(stdscr, row, lx+40, f"{mem_m:7.1f}",  cp("dim"))
                sa(stdscr, row, lx+49, f"  {bar(min(cpu_p,100),16)}", cp(pc))
                row += 1

        # ── Status bar ────────────────────────────────────────────────────────
        srow = H - 2
        sa(stdscr, srow-1, lx, "─" * (W - 4), cp("dim"))
        sa(stdscr, srow, lx, f"uptime {format_uptime(uptime_s)}   battery {batt_str}", cp("dim"))
        right = "q quit   r refresh"
        sa(stdscr, srow, W - len(right) - 2, right, cp("dim"))
        stdscr.refresh()

        deadline = time.time() + REFRESH
        while time.time() < deadline:
            k = stdscr.getch()
            if k in (ord('q'), ord('Q'), 27): return
            if k in (ord('r'), ord('R')): break
            time.sleep(0.05)


# ─── Entry point ─────────────────────────────────────────────────────────────

def main():
    print("\033[1;36measymon\033[0m — warming up (~1.5s)...", flush=True)
    sampler  = CPUSampler()
    time.sleep(1.5)

    cpu_hist = deque(maxlen=40)
    mem_hist = deque(maxlen=40)
    try:
        curses.wrapper(lambda s: draw(s, sampler, cpu_hist, mem_hist))
    except KeyboardInterrupt:
        pass
    finally:
        sampler.stop()
    print("\n\033[1;36measymon\033[0m — bye! 👋\n")

if __name__ == "__main__":
    main()