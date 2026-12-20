import base64
import ctypes
from ctypes import wintypes
import json
import os
import threading
import time
from tkinter import messagebox
import urllib.parse

import customtkinter as ctk
import psutil
import requests

CONFIG_FILE = "accounts.json"
DEFAULT_RAM_LIMIT = 600
WIN_W, WIN_H = 320, 240

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("green")

# =========================
# WIN32 API: DPAPI, MUTEX, JOB OBJECT, WINDOW
# =========================
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)

JobObjectExtendedLimitInformation = 9
JOB_OBJECT_LIMIT_WORKINGSET = 0x00000001
PROCESS_ALL_ACCESS = 0x1F0FFF
CRYPTPROTECT_UI_FORBIDDEN = 0x01


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def dpapi_encrypt(plain_text: str) -> str:
    raw = plain_text.encode("utf-8")
    in_buf = (ctypes.c_byte * len(raw))(*raw)
    in_blob = DATA_BLOB(len(raw), in_buf)
    out_blob = DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "RobloxManagerCookie",
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        data = bytes(out_blob.pbData[: out_blob.cbData])
        return "dpapi:" + base64.b64encode(data).decode("ascii")
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_decrypt(cipher_text: str) -> str:
    if not cipher_text.startswith("dpapi:"):
        return cipher_text
    raw = base64.b64decode(cipher_text[6:])
    in_buf = (ctypes.c_byte * len(raw))(*raw)
    in_blob = DATA_BLOB(len(raw), in_buf)
    out_blob = DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob)
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return bytes(out_blob.pbData[: out_blob.cbData]).decode("utf-8")
    finally:
        kernel32.LocalFree(out_blob.pbData)


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def create_ram_limit_job(max_mb: int):
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_WORKINGSET
    info.BasicLimitInformation.MinimumWorkingSetSize = 10 * 1024 * 1024
    info.BasicLimitInformation.MaximumWorkingSetSize = max_mb * 1024 * 1024
    kernel32.SetInformationJobObject(
        job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
    )
    return job


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def get_hwnds_for_pid(pid: int):
    hwnds = []

    def callback(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            win_pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
            if win_pid.value == pid:
                hwnds.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return hwnds


def get_screen_size():
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


# =========================
# ROBLOX API & LAUNCH
# =========================
def fetch_user_info(cookie: str):
    try:
        r = requests.get(
            "https://users.roblox.com/v1/users/authenticated",
            cookies={".ROBLOSECURITY": cookie},
            timeout=10,
        )
        if r.status_code != 200:
            return None
        return r.json()
    except Exception:
        return None


def get_auth_ticket(cookie: str):
    session = requests.Session()
    session.cookies[".ROBLOSECURITY"] = cookie
    headers = {"Referer": "https://www.roblox.com/"}
    r1 = session.post("https://auth.roblox.com/v1/authentication-ticket", headers=headers, timeout=10)
    csrf = r1.headers.get("x-csrf-token")
    if not csrf:
        raise Exception("Phiên hết hạn hoặc cookie không hợp lệ.")
    headers["X-CSRF-TOKEN"] = csrf
    r2 = session.post("https://auth.roblox.com/v1/authentication-ticket", headers=headers, timeout=10)
    ticket = r2.headers.get("rbx-authentication-ticket")
    if not ticket:
        raise Exception("Không lấy được Auth Ticket.")
    return ticket


def launch_roblox(cookie: str, place_id: str, job_id: str = ""):
    ticket = get_auth_ticket(cookie)
    launch_time = int(time.time() * 1000)
    browser_tracker_id = str(int(time.time()))
    placelauncher = (
        f"https://assetgame.roblox.com/game/PlaceLauncher.ashx?"
        f"request=RequestGame&browserTrackerId={browser_tracker_id}"
        f"&placeId={place_id}&isPlayTogetherGame=false"
    )
    if job_id.strip():
        placelauncher = (
            f"https://assetgame.roblox.com/game/PlaceLauncher.ashx?"
            f"request=RequestGameJob&browserTrackerId={browser_tracker_id}"
            f"&placeId={place_id}&gameId={job_id.strip()}"
        )
    uri = (
        f"roblox-player:1+launchmode:play+gameinfo:{ticket}"
        f"+launchtime:{launch_time}"
        f"+placelauncherurl:{urllib.parse.quote(placelauncher)}"
        f"+browsertrackerid:{browser_tracker_id}+robloxLocale:en_us+gameLocale:en_us"
    )
    os.startfile(uri)



import socket, subprocess, websocket

def _find_browser():
    for exe in [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]:
        if os.path.exists(exe):
            return exe
    return None

def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

def cdp_login_roblox():
    exe = _find_browser()
    if not exe:
        raise Exception("Không tìm thấy Edge hoặc Chrome.")
    port = _free_port()
    prof = os.path.abspath(os.path.join("webview_profiles", f"cdp_{int(time.time())}"))
    proc = subprocess.Popen([
        exe, f"--remote-debugging-port={port}", f"--user-data-dir={prof}",
        "--app=https://www.roblox.com/login", "--window-size=520,700",
        "--no-first-run", "--no-default-browser-check",
    ])
    try:
        for _ in range(180):
            if proc.poll() is not None:
                return None, None
            time.sleep(1.5)
            try:
                tabs = requests.get(f"http://127.0.0.1:{port}/json", timeout=2).json()
                ws_url = next((t["webSocketDebuggerUrl"] for t in tabs if "roblox.com" in t.get("url", "")), None)
                if not ws_url:
                    continue
                ws = websocket.create_connection(ws_url, timeout=3)
                ws.send(json.dumps({"id": 1, "method": "Network.getCookies", "params": {"urls": ["https://www.roblox.com"]}}))
                res = json.loads(ws.recv())
                ws.close()
                for c in res.get("result", {}).get("cookies", []):
                    if c.get("name") == ".ROBLOSECURITY" and c.get("value"):
                        info = fetch_user_info(c["value"])
                        if info and info.get("name"):
                            return c["value"], info
            except Exception:
                continue
        return None, None
    finally:
        if proc.poll() is None:
            proc.terminate()

# =========================
# APP CHÍNH
# =========================
class RobloxManagerApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Roblox Account & RAM Manager")
        self.geometry("1080x680")
        self.minsize(980, 560)

        self.mutex = kernel32.CreateMutexW(None, True, "ROBLOX_singletonMutex")
        self.active_jobs = {}
        self.accounts = self.load_accounts()
        self.pid_to_account = {}
        self.account_start_ts = {}
        self.running_procs = []
        self.session_status = {}

        self.build_ui()
        self.start_monitor_thread()

    def load_accounts(self):
        if not os.path.exists(CONFIG_FILE):
            return []
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            changed = False
            for acc in data:
                c = acc.get("cookie", "")
                if c and not c.startswith("dpapi:"):
                    acc["cookie"] = dpapi_encrypt(c)
                    changed = True
            if changed:
                self.save_accounts(data)
            return data
        except Exception:
            return []

    def save_accounts(self, data=None):
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(data if data is not None else self.accounts, f, indent=2, ensure_ascii=False)

    def get_cookie(self, acc: dict) -> str:
        return dpapi_decrypt(acc["cookie"])

    def build_ui(self):
        stats = ctk.CTkFrame(self, fg_color="#1e2228", corner_radius=12)
        stats.pack(fill="x", padx=16, pady=(14, 8))

        self.lbl_running = ctk.CTkLabel(stats, text="Đang chạy: 0 tab", font=("Segoe UI", 16, "bold"))
        self.lbl_running.pack(side="left", padx=18, pady=12)

        self.lbl_total_ram = ctk.CTkLabel(
            stats, text="Tổng RAM: 0.0 MB (0.00 GB)", font=("Segoe UI", 16, "bold"), text_color="#38d39f"
        )
        self.lbl_total_ram.pack(side="left", padx=18, pady=12)

        self.entry_ram_limit = ctk.CTkEntry(stats, width=72)
        self.entry_ram_limit.insert(0, str(DEFAULT_RAM_LIMIT))
        self.entry_ram_limit.pack(side="right", padx=(0, 16), pady=12)
        ctk.CTkLabel(stats, text="Giới hạn RAM/tab (MB):").pack(side="right", padx=(6, 4))

        ctrl = ctk.CTkFrame(self, fg_color="transparent")
        ctrl.pack(fill="x", padx=16, pady=4)

        self.entry_place = ctk.CTkEntry(ctrl, placeholder_text="Place ID (VD: 2753915549)", width=155)
        self.entry_place.pack(side="left", padx=(0, 5))

        self.entry_job = ctk.CTkEntry(ctrl, placeholder_text="Job ID (tùy chọn)", width=150)
        self.entry_job.pack(side="left", padx=(0, 5))

        self.entry_search = ctk.CTkEntry(ctrl, placeholder_text="Tìm acc / nhóm...", width=130)
        self.entry_search.pack(side="left", padx=(0, 6))
        self.entry_search.bind("<KeyRelease>", lambda e: self.refresh_account_list())

        ctk.CTkButton(ctrl, text="▶ Mở tất cả", width=88, command=self.launch_all).pack(side="left", padx=3)
        ctk.CTkButton(
            ctrl, text="⏹ Dừng hết", width=86, fg_color="#c0392b", hover_color="#962d22", command=self.kill_all
        ).pack(side="left", padx=3)
        ctk.CTkButton(
            ctrl, text="⊞ Xếp tab", width=84, fg_color="#34495e", hover_color="#2c3e50", command=self.arrange_tabs
        ).pack(side="left", padx=3)
        ctk.CTkButton(
            ctrl,
            text="Kiểm tra phiên",
            width=102,
            fg_color="#2980b9",
            hover_color="#1f618d",
            command=self.check_all_sessions,
        ).pack(side="left", padx=3)
        ctk.CTkButton(ctrl, text="+ Log in", width=96, command=self.open_login_window).pack(side="right", padx=(4, 0))

        ctk.CTkLabel(self, text="Tài khoản (Cookie mã hóa DPAPI cục bộ)", font=("Segoe UI", 13, "bold")).pack(
            anchor="w", padx=20, pady=(8, 2)
        )
        self.acc_scroll = ctk.CTkScrollableFrame(self, height=230, fg_color="#181b20")
        self.acc_scroll.pack(fill="x", padx=16, pady=(0, 8))
        self.refresh_account_list()

        ctk.CTkLabel(self, text="Tiến trình Roblox & RAM (Map PID theo lượt mở)", font=("Segoe UI", 13, "bold")).pack(
            anchor="w", padx=20, pady=(4, 2)
        )
        self.proc_box = ctk.CTkTextbox(self, height=190, font=("Consolas", 12), fg_color="#111317")
        self.proc_box.pack(fill="both", expand=True, padx=16, pady=(0, 14))

    def refresh_account_list(self):
        for w in self.acc_scroll.winfo_children():
            w.destroy()

        q = self.entry_search.get().strip().lower() if hasattr(self, "entry_search") else ""
        filtered = [
            (i, a)
            for i, a in enumerate(self.accounts)
            if not q or q in a["name"].lower() or q in a.get("group", "").lower()
        ]

        if not filtered:
            ctk.CTkLabel(
                self.acc_scroll, text="Chưa có tài khoản phù hợp. Bấm '+ Log in' để thêm.", text_color="gray"
            ).pack(pady=24)
            return

        for idx, acc in filtered:
            row = ctk.CTkFrame(self.acc_scroll, fg_color="#23272f", corner_radius=8)
            row.pack(fill="x", pady=4, padx=6)

            ctk.CTkLabel(row, text=acc["name"], font=("Segoe UI", 13, "bold"), width=220, anchor="w").pack(
                side="left", padx=12, pady=8
            )
            ctk.CTkLabel(row, text=acc.get("group", "Mặc định"), text_color="#a0a8b7", width=110, anchor="w").pack(
                side="left", padx=6
            )

            status = self.session_status.get(acc["name"], "Đã lưu phiên")
            color = "#38d39f" if "Hợp lệ" in status else ("#e74c3c" if "Hết hạn" in status else "#95a5a6")
            ctk.CTkLabel(row, text=status, text_color=color, width=190, anchor="w").pack(side="left", padx=6)

            ctk.CTkButton(row, text="Join", width=80, command=lambda a=acc: self.launch_one(a)).pack(
                side="right", padx=6, pady=6
            )
            ctk.CTkButton(
                row,
                text="Xóa",
                width=60,
                fg_color="#7f2b2b",
                hover_color="#5e1f1f",
                command=lambda i=idx: self.delete_account(i),
            ).pack(side="right", padx=4, pady=6)

    def _upsert_account(self, name: str, group: str, cookie: str, user_id=None):
        enc = dpapi_encrypt(cookie)
        existing = next((a for a in self.accounts if a["name"].lower() == name.lower()), None)
        if existing:
            existing["cookie"] = enc
            existing["group"] = group or existing.get("group", "Mặc định")
            if user_id is not None:
                existing["user_id"] = user_id
        else:
            self.accounts.append({"name": name, "group": group or "Mặc định", "cookie": enc, "user_id": user_id})
        self.session_status[name] = f"Hợp lệ (@{name})"
        self.save_accounts()
        self.refresh_account_list()

    def open_login_window(self):
        win = ctk.CTkToplevel(self)
        win.title("Đăng nhập Roblox")
        win.geometry("470x260")
        win.grab_set()

        ctk.CTkLabel(win, text="Nhóm tài khoản:").pack(anchor="w", padx=20, pady=(16, 2))
        e_group = ctk.CTkEntry(win, width=430)
        e_group.insert(0, "Mặc định")
        e_group.pack(padx=20)

        lbl_state = ctk.CTkLabel(win, text="Bấm nút dưới để mở tab Log in. Xong sẽ tự đóng & lưu tên.", text_color="#a0a8b7")
        lbl_state.pack(pady=(12, 6))

        def start_webview_login():
            group = e_group.get().strip() or "Mặc định"
            win.withdraw()
            def worker():
                try:
                    cookie, info = cdp_login_roblox()
                except Exception as e:
                    self.after(0, lambda: (win.deiconify(), lbl_state.configure(text=str(e), text_color="#e74c3c")))
                    return
                def finish():
                    if cookie and info:
                        self._upsert_account(info["name"], group, cookie, info.get("id"))
                        win.destroy()
                    else:
                        win.deiconify()
                        lbl_state.configure(text="Đã đóng hoặc chưa đăng nhập xong.", text_color="#e67e22")
                self.after(0, finish)
            threading.Thread(target=worker, daemon=True).start()
        ctk.CTkButton(win, text="Mở tab Log in Roblox", height=36, command=start_webview_login).pack(pady=6)

        e_cookie = ctk.CTkEntry(win, width=430, placeholder_text="Hoặc dán cookie .ROBLOSECURITY thủ công...", show="*")
        e_cookie.pack(padx=20, pady=(10, 6))

        def save_manual():
            cookie = e_cookie.get().strip()
            if not cookie:
                messagebox.showwarning("Thiếu cookie", "Hãy dán cookie .ROBLOSECURITY.", parent=win)
                return
            info = fetch_user_info(cookie)
            if not info or not info.get("name"):
                messagebox.showerror("Không hợp lệ", "Cookie không hợp lệ hoặc đã hết hạn.", parent=win)
                return
            self._upsert_account(info["name"], e_group.get().strip() or "Mặc định", cookie, info.get("id"))
            win.destroy()

        ctk.CTkButton(win, text="Lưu bằng cookie", fg_color="#34495e", hover_color="#2c3e50", command=save_manual).pack(
            pady=4
        )

    def check_all_sessions(self):
        def worker():
            for acc in self.accounts:
                info = fetch_user_info(self.get_cookie(acc))
                self.session_status[acc["name"]] = f"Hợp lệ (@{info['name']})" if info else "Hết hạn"
            self.after(0, self.refresh_account_list)

        threading.Thread(target=worker, daemon=True).start()

    def delete_account(self, idx: int):
        acc = self.accounts[idx]
        self.session_status.pop(acc["name"], None)
        del self.accounts[idx]
        self.save_accounts()
        self.refresh_account_list()

    def launch_one(self, acc: dict):
        place_id = self.entry_place.get().strip()
        job_id = self.entry_job.get().strip()
        if not place_id:
            messagebox.showwarning("Thiếu Place ID", "Hãy nhập Place ID trước khi bấm Join.")
            return
        self.account_start_ts[acc["name"]] = time.time()
        threading.Thread(target=self._do_launch, args=(acc, place_id, job_id), daemon=True).start()

    def _do_launch(self, acc: dict, place_id: str, job_id: str):
        try:
            launch_roblox(self.get_cookie(acc), place_id, job_id)
        except Exception as e:
            self.after(0, lambda: messagebox.showerror("Lỗi Join", f"{acc['name']}: {e}"))

    def launch_all(self):
        if not self.entry_place.get().strip():
            messagebox.showwarning("Thiếu Place ID", "Hãy nhập Place ID trước.")
            return
        for i, acc in enumerate(self.accounts):
            threading.Timer(i * 4.0, self.launch_one, args=(acc,)).start()

    def kill_all(self):
        for proc in psutil.process_iter(["name"]):
            try:
                if (proc.info["name"] or "").lower() == "robloxplayerbeta.exe":
                    proc.kill()
            except Exception:
                pass

    def arrange_tabs(self):
        screen_w, screen_h = get_screen_size()
        x, y = 20, 20
        for p in sorted(self.running_procs, key=lambda item: item["pid"]):
            for hwnd in get_hwnds_for_pid(p["pid"]):
                user32.SetWindowPos(hwnd, 0, x, y, WIN_W, WIN_H, 0x0004)
                x += WIN_W + 10
                if x + WIN_W > screen_w - 20:
                    x = 20
                    y += WIN_H + 10
                    if y + WIN_H > screen_h - 40:
                        y = 20

    def start_monitor_thread(self):
        threading.Thread(target=self._monitor_loop, daemon=True).start()

    def _monitor_loop(self):
        while True:
            try:
                ram_limit = max(256, int(self.entry_ram_limit.get().strip()))
            except Exception:
                ram_limit = DEFAULT_RAM_LIMIT

            procs_info = []
            total_ram = 0.0
            alive_pids = set()

            for proc in psutil.process_iter(["pid", "name", "memory_info", "create_time"]):
                try:
                    if (proc.info["name"] or "").lower() == "robloxplayerbeta.exe":
                        pid = proc.info["pid"]
                        alive_pids.add(pid)
                        mem_mb = proc.info["memory_info"].rss / (1024 * 1024)
                        total_ram += mem_mb

                        if pid not in self.active_jobs:
                            h_proc = kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, pid)
                            if h_proc:
                                job = create_ram_limit_job(ram_limit)
                                if job and kernel32.AssignProcessToJobObject(job, h_proc):
                                    self.active_jobs[pid] = job
                                kernel32.CloseHandle(h_proc)

                        if pid not in self.pid_to_account:
                            mapped = set(self.pid_to_account.values())
                            candidates = [
                                (name, ts)
                                for name, ts in self.account_start_ts.items()
                                if name not in mapped and abs(proc.info["create_time"] - ts) < 45
                            ]
                            if candidates:
                                candidates.sort(key=lambda item: abs(proc.info["create_time"] - item[1]))
                                self.pid_to_account[pid] = candidates[0][0]

                        elapsed = int(time.time() - proc.info["create_time"])
                        procs_info.append(
                            {
                                "pid": pid,
                                "ram": mem_mb,
                                "account": self.pid_to_account.get(pid, "Chưa rõ"),
                                "elapsed": elapsed,
                            }
                        )
                except Exception:
                    continue

            for p in list(self.active_jobs.keys()):
                if p not in alive_pids:
                    kernel32.CloseHandle(self.active_jobs[p])
                    del self.active_jobs[p]
            for p in [k for k in self.pid_to_account if k not in alive_pids]:
                del self.pid_to_account[p]

            self.running_procs = procs_info
            self.after(0, lambda pi=procs_info, tr=total_ram, rl=ram_limit: self._update_ui_stats(pi, tr, rl))
            time.sleep(2)

    def _update_ui_stats(self, procs_info, total_ram, ram_limit):
        self.lbl_running.configure(text=f"Đang chạy: {len(procs_info)} tab")
        self.lbl_total_ram.configure(text=f"Tổng RAM: {total_ram:.1f} MB ({total_ram/1024:.2f} GB)")

        self.proc_box.delete("1.0", "end")
        if not procs_info:
            self.proc_box.insert("end", "Chưa phát hiện tiến trình RobloxPlayerBeta.exe nào.\n")
            return
        for item in sorted(procs_info, key=lambda x: x["pid"]):
            m, s = divmod(item["elapsed"], 60)
            h, m = divmod(m, 60)
            self.proc_box.insert(
                "end",
                f"{item['account']:<18} | PID {item['pid']:<7} | {h:02d}:{m:02d}:{s:02d} | {item['ram']:6.1f} / {ram_limit} MB\n",
            )

    def on_closing(self):
        for job in self.active_jobs.values():
            kernel32.CloseHandle(job)
        if self.mutex:
            kernel32.CloseHandle(self.mutex)
        self.destroy()


if __name__ == "__main__":
    app = RobloxManagerApp()
    app.protocol("WM_DELETE_WINDOW", app.on_closing)
    app.mainloop()
