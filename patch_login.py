import pathlib, re

p = pathlib.Path("roblox_app.py")
src = p.read_text(encoding="utf-8")

src = re.sub(r"try:\s*import webview.*?HAS_WEBVIEW = False\s*", "", src, flags=re.S)

cdp_block = """
import socket, subprocess, websocket

def _find_browser():
    for exe in [
        r"C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
        r"C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
        r"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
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
"""

if "def cdp_login_roblox" not in src:
    src = src.replace("# =========================\n# APP CHÍNH", cdp_block + "\n# =========================\n# APP CHÍNH")

new_handler = """        def start_webview_login():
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
            threading.Thread(target=worker, daemon=True).start()"""

src = re.sub(r"        def start_webview_login\(\):.*?(?=\n        ctk\.CTkButton\(win, text=\"Mở tab Log in Roblox\")", new_handler, src, flags=re.S)
p.write_text(src, encoding="utf-8")
print("Patched OK")
