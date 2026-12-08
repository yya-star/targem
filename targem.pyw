# -*- coding: utf-8 -*-
"""
Targem (תרגם) - מתרגם מסך לעברית ל-Windows, עובד גם בנטפרי.
- בוחרים טקסט בכל תוכנה -> קופץ אייקון -> לחיצה פותחת בועה עם תרגום לעברית.
- Ctrl+Alt+T -> מסמנים קטע מהמסך (תמונה / PDF סרוק) -> חילוץ טקסט ותרגום.
יציאה: קליק ימני על האייקון או על הבועה -> יציאה.
https://github.com/yya-star/targem  |  רישיון MIT
"""
import ctypes
import html
import re
import ctypes.wintypes as wt
import json
import os
import queue
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import urllib.parse
import urllib.request
import webbrowser

# ---------------- הגדרות ----------------
TARGET_LANG = "iw"          # עברית
AUTO_SHOW = False           # True = הבועה קופצת מיד עם התרגום, בלי ללחוץ על האייקון
BUTTON_TIMEOUT_MS = 4000    # כמה זמן האייקון נשאר לפני שנעלם
MIN_DRAG_PX = 8             # מרחק גרירה מינימלי שנחשב בחירה
BUBBLE_WIDTH = 380          # רוחב הבועה בפיקסלים
# -----------------------------------------

LANG_NAMES = {
    "en": "אנגלית", "ar": "ערבית", "ru": "רוסית", "fr": "צרפתית", "de": "גרמנית",
    "es": "ספרדית", "it": "איטלקית", "pt": "פורטוגזית", "yi": "יידיש", "zh-CN": "סינית",
    "zh-TW": "סינית", "ja": "יפנית", "ko": "קוריאנית", "tr": "טורקית", "uk": "אוקראינית",
    "pl": "פולנית", "nl": "הולנדית", "hu": "הונגרית", "ro": "רומנית", "am": "אמהרית",
    "fa": "פרסית", "hi": "הינדית", "el": "יוונית", "cs": "צ'כית", "sv": "שוודית",
    "iw": "עברית", "he": "עברית",
}

KEY = "#ff00fe"  # צבע שקוף לחלונות בצורת בועה
G_COLORS = ["#4285F4", "#EA4335", "#FBBC05", "#4285F4", "#34A853", "#EA4335"]

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_MOUSE_LL = 14
WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN = 0x0201, 0x0202, 0x0204
VK_CONTROL, VK_C, KEYEVENTF_KEYUP = 0x11, 0x43, 0x0002


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = wt.HHOOK
user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetClipboardSequenceNumber.restype = wt.DWORD
user32.GetDoubleClickTime.restype = wt.UINT
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
kernel32.GetModuleHandleW.restype = wt.HMODULE
user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
user32.MsgWaitForMultipleObjects.argtypes = [wt.DWORD, ctypes.c_void_p, wt.BOOL, wt.DWORD, wt.DWORD]
user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]

events = queue.Queue()


# ---------- האזנה גלובלית לעכבר ----------
def mouse_hook_thread():
    state = {"down": None, "last_up_time": 0, "last_up_pos": (0, 0)}
    dbl = user32.GetDoubleClickTime() / 1000.0

    def proc(nCode, wParam, lParam):
        if nCode == 0:
            info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            x, y = info.pt.x, info.pt.y
            now = time.time()
            if wParam == WM_LBUTTONDOWN:
                state["down"] = (x, y)
                events.put(("down", x, y))
            elif wParam == WM_RBUTTONDOWN:
                events.put(("rdown", x, y))
            elif wParam == WM_LBUTTONUP and state["down"]:
                dx = abs(x - state["down"][0]); dy = abs(y - state["down"][1])
                lx, ly = state["last_up_pos"]
                is_double = (now - state["last_up_time"] < dbl
                             and abs(x - lx) < 5 and abs(y - ly) < 5)
                if dx > MIN_DRAG_PX or dy > MIN_DRAG_PX or is_double:
                    events.put(("select", x, y))
                state["last_up_time"] = now
                state["last_up_pos"] = (x, y)
                state["down"] = None
        return user32.CallNextHookEx(None, nCode, wParam, lParam)

    cb = HOOKPROC(proc)
    hmod = kernel32.GetModuleHandleW(None)
    hook = user32.SetWindowsHookExW(WH_MOUSE_LL, cb, hmod, 0)
    if not hook:
        events.put(("error", "לא ניתן להפעיל האזנה לעכבר", 0))
        return
    # קיצור מקשים לחיתוך קטע מהמסך: Ctrl+Alt+T
    if not user32.RegisterHotKey(None, 1, 0x0001 | 0x0002 | 0x4000, ord("T")):
        events.put(("error", "קיצור המקשים Ctrl+Alt+T תפוס על ידי תוכנה אחרת", 0))
    # Windows לפעמים מנתק את ההאזנה בשקט - לכן מחברים אותה מחדש כל 30 שניות
    msg = wt.MSG()
    last_rehook = time.time()
    while True:
        user32.MsgWaitForMultipleObjects(0, None, False, 1000, 0x04FF)  # QS_ALLINPUT
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):    # PM_REMOVE
            if msg.message == 0x0312:  # WM_HOTKEY
                events.put(("snip", 0, 0))
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        if time.time() - last_rehook > 30:
            new_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, cb, hmod, 0)
            if new_hook:
                user32.UnhookWindowsHookEx(hook)
                hook = new_hook
            last_rehook = time.time()


# ---------- תרגום ----------
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def _get_wininet(url):
    """הורדה דרך רכיב האינטרנט של Windows - אותן הגדרות ותעודות כמו הדפדפן (מתאים לנטפרי)"""
    wi = ctypes.WinDLL("wininet", use_last_error=True)
    HI = ctypes.c_void_p
    wi.InternetOpenW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD]
    wi.InternetOpenW.restype = HI
    wi.InternetOpenUrlW.argtypes = [HI, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_size_t]
    wi.InternetOpenUrlW.restype = HI
    wi.InternetReadFile.argtypes = [HI, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    wi.InternetReadFile.restype = wt.BOOL
    wi.HttpQueryInfoW.argtypes = [HI, wt.DWORD, ctypes.c_void_p, ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD)]
    wi.HttpQueryInfoW.restype = wt.BOOL
    wi.InternetCloseHandle.argtypes = [HI]
    h = wi.InternetOpenW(UA, 0, None, None, 0)  # 0 = הגדרות המערכת (כולל פרוקסי)
    if not h:
        raise OSError("InternetOpen failed %d" % ctypes.get_last_error())
    try:
        flags = 0x80000000 | 0x04000000  # RELOAD | NO_CACHE_WRITE
        hu = wi.InternetOpenUrlW(h, url, None, 0, flags, 0)
        if not hu:
            raise OSError("WinINet error %d" % ctypes.get_last_error())
        try:
            code = wt.DWORD(0); size = wt.DWORD(4)
            if wi.HttpQueryInfoW(hu, 19 | 0x20000000, ctypes.byref(code), ctypes.byref(size), None):
                if code.value == 418:
                    raise OSError("HTTP 418 - הכתובת חסומה בנטפרי")
                if code.value >= 400:
                    raise OSError("HTTP %d" % code.value)
            chunks = []
            buf = ctypes.create_string_buffer(16384)
            n = wt.DWORD(0)
            while wi.InternetReadFile(hu, buf, 16384, ctypes.byref(n)) and n.value:
                chunks.append(buf.raw[:n.value])
            return b"".join(chunks).decode("utf-8", "replace")
        finally:
            wi.InternetCloseHandle(hu)
    finally:
        wi.InternetCloseHandle(h)


def _get_urllib(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=8) as r:
        return r.read().decode("utf-8", "replace")


def _get(url):
    try:
        return _get_wininet(url)
    except Exception as e1:
        try:
            return _get_urllib(url)
        except Exception as e2:
            raise OSError(f"[Windows] {e1} | [Python] {type(e2).__name__}: {e2}")


def _parse_gtx(raw):
    data = json.loads(raw)
    result = "".join(part[0] for part in data[0] if part and part[0])
    src = data[2] if len(data) > 2 and isinstance(data[2], str) else ""
    return result, src


def _parse_dict(raw):
    data = json.loads(raw)
    item = data[0] if isinstance(data, list) else data
    if isinstance(item, list):
        return item[0], (item[1] if len(item) > 1 else "")
    return str(item), ""


def _parse_mobile(raw):
    m = re.search(r'class="result-container">(.*?)</div>', raw, re.S)
    if not m:
        raise ValueError("no result in page")
    return html.unescape(m.group(1)).strip(), ""


def translate(text):
    """מחזיר (תרגום, קוד שפת מקור). מנסה כמה כתובות של גוגל לפי הסדר."""
    q = urllib.parse.quote(text[:4500])
    tl = TARGET_LANG
    attempts = [
        ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=%s&dt=t&q=%s", _parse_gtx),
        ("https://translate.google.com/m?sl=auto&tl=%s&hl=iw&q=%s", _parse_mobile),
        ("https://translate.google.com/translate_a/single?client=gtx&sl=auto&tl=%s&dt=t&q=%s", _parse_gtx),
        ("https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl=auto&tl=%s&q=%s", _parse_dict),
    ]
    errors = []
    for tpl, parser in attempts:
        try:
            res, src = parser(_get(tpl % (tl, q)))
            if res:
                return res, src
        except Exception as e:
            errors.append(f"{urllib.parse.urlparse(tpl).netloc}: {type(e).__name__}: {e}")
    raise RuntimeError("\n".join(errors))


def is_mostly_hebrew(text):
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return True
    heb = sum(1 for c in letters if "֐" <= c <= "׿")
    return heb / len(letters) > 0.6


# ---------- חילוץ טקסט מהמסך (OCR מובנה של Windows) ----------
OCR_PS = r"""
param([int]$x,[int]$y,[int]$w,[int]$h)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -TypeDefinition 'using System.Runtime.InteropServices; public class DpiFix { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }'
[DpiFix]::SetProcessDPIAware() | Out-Null
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$bmp = New-Object System.Drawing.Bitmap $w, $h
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($x, $y, 0, 0, $bmp.Size)
$g.Dispose()
# הגדלה פי 2 משפרת זיהוי של טקסט קטן
$big = New-Object System.Drawing.Bitmap ($w * 2), ($h * 2)
$g2 = [System.Drawing.Graphics]::FromImage($big)
$g2.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
$g2.DrawImage($bmp, 0, 0, $w * 2, $h * 2)
$g2.Dispose()
$path = Join-Path $env:TEMP ("snip_" + [guid]::NewGuid().ToString() + ".png")
$big.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose(); $big.Dispose()

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) {
    $t = $asTaskGeneric.MakeGenericMethod($type).Invoke($null, @($op))
    $t.Wait(-1) | Out-Null
    $t.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime] | Out-Null

try {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $sbmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])

    # מעדיפים אנגלית (רוב הטקסטים לתרגום), אחרת שפות המשתמש
    $engine = $null
    $en = New-Object Windows.Globalization.Language 'en-US'
    if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($en)) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($en)
    }
    if (-not $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
    if (-not $engine) { Write-Output "__NO_OCR_LANG__"; exit 0 }

    $res = Await ($engine.RecognizeAsync($sbmp)) ([Windows.Media.Ocr.OcrResult])
    $res.Lines | ForEach-Object { $_.Text }
    $stream.Dispose()
} finally {
    Remove-Item $path -ErrorAction SilentlyContinue
}
"""

_ocr_script_path = os.path.join(tempfile.gettempdir(), "selection_translator_ocr.ps1")


def ocr_region(x, y, w, h):
    with open(_ocr_script_path, "w", encoding="utf-8-sig") as f:
        f.write(OCR_PS)
    r = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", _ocr_script_path,
         str(x), str(y), str(w), str(h)],
        capture_output=True, timeout=40, creationflags=0x08000000)  # בלי חלון שחור
    out = r.stdout.decode("utf-8", "replace").strip()
    if "__NO_OCR_LANG__" in out:
        raise RuntimeError("לא מותקנת שפת זיהוי טקסט ב-Windows (הגדרות ← שפה ← הוספת אנגלית)")
    if r.returncode != 0 and not out:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip()[-300:] or "OCR failed")
    return out


def rounded_rect(cv, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, **kw)


# ---------- ממשק ----------
class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.button_win = None
        self.bubble = None
        self.hide_job = None
        self.selected = ""
        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="תרגום קטע מהמסך (Ctrl+Alt+T)", command=self.start_snip)
        self.menu.add_separator()
        self.menu.add_command(label="יציאה מתרגם", command=self.root.destroy)
        self.snip_win = None
        self.snip_until = 0
        self.root.after(50, self.poll)
        self.toast("תרגם פועל ✓  בחרו טקסט כדי לתרגם\nCtrl+Alt+T = תרגום קטע מהמסך\n(קליק ימני על האייקון ← יציאה)")

    # --- עזרים ---
    def inside(self, win, x, y):
        if not win or not win.winfo_exists():
            return False
        wx, wy = win.winfo_rootx(), win.winfo_rooty()
        return wx <= x <= wx + win.winfo_width() and wy <= y <= wy + win.winfo_height()

    def close(self, attr):
        w = getattr(self, attr)
        if w and w.winfo_exists():
            w.destroy()
        setattr(self, attr, None)

    def popup_window(self):
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg=KEY)
        try:
            w.attributes("-transparentcolor", KEY)
        except tk.TclError:
            pass
        return w

    def toast(self, text):
        t = tk.Toplevel(self.root)
        t.overrideredirect(True); t.attributes("-topmost", True)
        tk.Label(t, text=text, bg="#323232", fg="white", font=("Segoe UI", 10),
                 padx=14, pady=10, justify="right").pack()
        t.update_idletasks()
        sw, sh = t.winfo_screenwidth(), t.winfo_screenheight()
        t.geometry(f"+{sw - t.winfo_width() - 20}+{sh - t.winfo_height() - 70}")
        t.after(3500, t.destroy)

    # --- לולאת אירועים ---
    def poll(self):
        try:
            while True:
                kind, x, y = events.get_nowait()
                if kind == "down" and self.inside(self.button_win, x, y):
                    # לחיצה על האייקון -> פתיחת הבועה
                    self.do_translate(*self.button_anchor)
                elif kind in ("down", "rdown"):
                    if not self.inside(self.button_win, x, y):
                        self.close("button_win")
                    if not self.inside(self.bubble, x, y):
                        self.close("bubble")
                elif kind == "select" and (self.snip_win or time.time() < self.snip_until):
                    pass  # גרירה של חיתוך מסך - לא בחירת טקסט
                elif kind == "select":
                    if not (self.inside(self.bubble, x, y) or self.inside(self.button_win, x, y)):
                        self.root.after(60, lambda x=x, y=y: self.grab_selection(x, y))
                elif kind == "snip":
                    self.start_snip()
                elif kind == "error":
                    self.toast(x)
        except queue.Empty:
            pass
        self.root.after(50, self.poll)

    # --- העתקת הטקסט הנבחר ---
    def grab_selection(self, x, y):
        try:
            old = self.root.clipboard_get()
        except tk.TclError:
            old = None
        seq_before = user32.GetClipboardSequenceNumber()
        ctrl_was_down = user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
        if not ctrl_was_down:
            user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.keybd_event(VK_C, 0, 0, 0)
        user32.keybd_event(VK_C, 0, KEYEVENTF_KEYUP, 0)
        if not ctrl_was_down:
            user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
        self.root.after(120, lambda: self.after_copy(x, y, old, seq_before, 0))

    def after_copy(self, x, y, old, seq_before, tries):
        if user32.GetClipboardSequenceNumber() == seq_before:
            if tries < 4:  # תוכנות איטיות - מחכים עוד קצת (עד כחצי שנייה)
                self.root.after(100, lambda: self.after_copy(x, y, old, seq_before, tries + 1))
            return
        time.sleep(0.03)
        try:
            text = self.root.clipboard_get().strip()
        except tk.TclError:
            text = ""
        if old is not None:
            self.root.clipboard_clear(); self.root.clipboard_append(old)
        if not text or is_mostly_hebrew(text):
            return
        self.selected = text
        if AUTO_SHOW:
            self.do_translate(x, y)
        else:
            self.show_button(x, y)

    # --- אייקון גוגל תרגום עגול ---
    def show_button(self, x, y):
        self.close("button_win")
        w = self.popup_window()
        size = 34
        cv = tk.Canvas(w, width=size, height=size, bg=KEY, highlightthickness=0, cursor="hand2")
        cv.pack()
        cv.create_oval(1, 1, size - 1, size - 1, fill="white", outline="#dadce0")
        cv.create_oval(4, 4, size - 4, size - 4, fill="#1a73e8", outline="")
        cv.create_text(size / 2, size / 2, text="ת", fill="white", font=("Segoe UI", 13, "bold"))
        cv.bind("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root))
        w.geometry(f"+{x + 10}+{y + 12}")
        w.update_idletasks()
        self.button_win = w
        self.button_anchor = (x, y)
        if self.hide_job:
            self.root.after_cancel(self.hide_job)
        self.hide_job = self.root.after(BUTTON_TIMEOUT_MS, lambda: self.close("button_win"))

    # --- תרגום ---
    def do_translate(self, x, y):
        self.close("button_win")
        text = self.selected
        self.show_bubble(x, y, text)

        def work():
            try:
                res, src = translate(text)
            except Exception as e:
                print("Translation error:\n" + str(e), flush=True)
                res, src = "שגיאה בתרגום:\n" + str(e)[:400], ""
            self.root.after(0, lambda: self.update_bubble(res, src))
        threading.Thread(target=work, daemon=True).start()

    # --- הבועה ---
    def show_bubble(self, x, y, original):
        self.close("bubble")
        self.anchor = (x, y)
        self.original = original
        w = self.popup_window()
        self.bubble = w
        self.cv = tk.Canvas(w, bg=KEY, highlightthickness=0)
        self.cv.pack()

        inner = tk.Frame(self.cv, bg="white")
        self.inner = inner

        # כותרת: לוגו Google Translate
        head = tk.Frame(inner, bg="white")
        head.pack(fill="x", pady=(0, 6))
        tk.Label(head, text="תרגם", fg="#1a73e8", bg="white",
                 font=("Segoe UI", 12, "bold")).pack(side="left")
        x_btn = tk.Label(head, text="✕", fg="#5f6368", bg="white", cursor="hand2",
                         font=("Segoe UI", 10))
        x_btn.pack(side="right")
        x_btn.bind("<Button-1>", lambda e: self.close("bubble"))

        self.lang_lbl = tk.Label(inner, text="מזהה שפה...", fg="#1a73e8", bg="white",
                                 font=("Segoe UI", 9), anchor="e")
        self.lang_lbl.pack(fill="x")

        tk.Frame(inner, bg="#e8eaed", height=1).pack(fill="x", pady=6)

        self.res_lbl = tk.Label(inner, text="מתרגם...", fg="#202124", bg="white",
                                font=("Segoe UI", 12), wraplength=BUBBLE_WIDTH - 40,
                                justify="right", anchor="e")
        self.res_lbl.pack(fill="x")

        foot = tk.Frame(inner, bg="white")
        foot.pack(fill="x", pady=(10, 0))
        link = lambda t, c: self._link(foot, t, c)
        link("פתח בגוגל תרגום", self.open_google).pack(side="right")
        link("העתק", self.copy_result).pack(side="right", padx=12)
        tk.Label(foot, text="תרגום: Google", fg="#9aa0a6", bg="white",
                 font=("Segoe UI", 8)).pack(side="left")

        for wdg in (self.cv, inner):
            wdg.bind("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root))

        self.inner_id = self.cv.create_window(0, 0, window=inner, anchor="nw")
        self.layout()
        w.update_idletasks()

    def _link(self, parent, text, cmd):
        l = tk.Label(parent, text=text, fg="#1a73e8", bg="white", cursor="hand2",
                     font=("Segoe UI", 9, "underline"))
        l.bind("<Button-1>", lambda e: cmd())
        return l

    def layout(self):
        """מצייר את הבועה עם החץ ומציב אותה ליד העכבר"""
        x, y = self.anchor
        pad, arrow, r = 16, 10, 14
        self.inner.update_idletasks()
        iw = max(self.inner.winfo_reqwidth(), BUBBLE_WIDTH - 2 * pad)
        self.cv.itemconfigure(self.inner_id, width=iw)
        self.inner.update_idletasks()
        ih = self.inner.winfo_reqheight()
        bw, bh = iw + 2 * pad, ih + 2 * pad
        total_h = bh + arrow

        sw, sh = self.bubble.winfo_screenwidth(), self.bubble.winfo_screenheight()
        wx = max(5, min(x - 40, sw - bw - 5))
        below = y + 14 + total_h < sh - 50
        wy = y + 8 if below else y - total_h - 8

        cv = self.cv
        cv.delete("shape")
        cv.configure(width=bw + 4, height=total_h + 4)
        top = arrow if below else 0
        # צל עדין
        rounded_rect(cv, 3, top + 3, bw + 2, top + bh + 2, r, fill="#d0d0d0", outline="", tags="shape")
        rounded_rect(cv, 1, top + 1, bw, top + bh, r, fill="white", outline="#dadce0", tags="shape")
        ax = max(r + 10, min(x - wx, bw - r - 10))
        if below:
            cv.create_polygon(ax - arrow, top + 2, ax, 1, ax + arrow, top + 2,
                              fill="white", outline="#dadce0", tags="shape")
            cv.create_line(ax - arrow + 1, top + 1, ax + arrow - 1, top + 1, fill="white", width=2, tags="shape")
        else:
            cv.create_polygon(ax - arrow, bh - 1, ax, bh + arrow - 1, ax + arrow, bh - 1,
                              fill="white", outline="#dadce0", tags="shape")
            cv.create_line(ax - arrow + 1, bh, ax + arrow - 1, bh, fill="white", width=2, tags="shape")
        cv.tag_lower("shape")
        cv.coords(self.inner_id, 1 + pad, top + 1 + pad)
        self.bubble.geometry(f"+{wx}+{wy}")

    def update_bubble(self, res, src):
        if not (self.bubble and self.bubble.winfo_exists()):
            return
        self.result = res
        self.res_lbl.configure(text=res)
        if src:
            self.lang_lbl.configure(text=f"מ{LANG_NAMES.get(src, src)} לעברית")
        else:
            self.lang_lbl.configure(text="לעברית")
        self.layout()

    def open_google(self):
        webbrowser.open("https://translate.google.com/?sl=auto&tl=" + TARGET_LANG
                        + "&op=translate&text=" + urllib.parse.quote(self.original[:4500]))

    def copy_result(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(getattr(self, "result", ""))

    # --- חיתוך קטע מהמסך ---
    def start_snip(self):
        if self.snip_win and self.snip_win.winfo_exists():
            return
        self.close("button_win"); self.close("bubble")
        vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-alpha", 0.30)
        w.configure(bg="black", cursor="crosshair")
        w.geometry(f"{vw}x{vh}+{vx}+{vy}")
        cv = tk.Canvas(w, bg="black", highlightthickness=0, cursor="crosshair")
        cv.pack(fill="both", expand=True)
        cv.create_text(-vx + user32.GetSystemMetrics(0) // 2, -vy + 40, fill="white",
                       font=("Segoe UI", 16, "bold"),
                       text="סמנו בגרירה את הקטע לתרגום   (Esc לביטול)")
        st = {"x0": 0, "y0": 0, "rect": None}

        def press(e):
            st["x0"], st["y0"] = e.x_root, e.y_root
            st["rect"] = cv.create_rectangle(e.x, e.y, e.x, e.y, outline="#4da3ff", width=3,
                                             fill="white", stipple="gray25")

        def drag(e):
            if st["rect"]:
                cv.coords(st["rect"], st["x0"] - vx, st["y0"] - vy, e.x_root - vx, e.y_root - vy)

        def release(e):
            x1, y1 = min(st["x0"], e.x_root), min(st["y0"], e.y_root)
            x2, y2 = max(st["x0"], e.x_root), max(st["y0"], e.y_root)
            cancel()
            if x2 - x1 > 8 and y2 - y1 > 8:
                # מחכים שהשכבה הכהה תיעלם לפני הצילום
                self.root.after(200, lambda: self.translate_region(x1, y1, x2 - x1, y2 - y1))

        def cancel(e=None):
            self.snip_until = time.time() + 1.0
            if w.winfo_exists():
                w.destroy()
            self.snip_win = None

        cv.bind("<ButtonPress-1>", press)
        cv.bind("<B1-Motion>", drag)
        cv.bind("<ButtonRelease-1>", release)
        w.bind("<Escape>", cancel)
        cv.bind("<Button-3>", cancel)
        self.snip_win = w
        w.focus_force()

    def translate_region(self, x, y, w, h):
        self.selected = ""
        self.show_bubble(x, y + h, "")
        self.res_lbl.configure(text="מחלץ טקסט מהקטע...")
        self.lang_lbl.configure(text="")
        self.layout()

        def work():
            try:
                text = ocr_region(x, y, w, h)
            except Exception as e:
                msg = "שגיאה בחילוץ טקסט:\n" + str(e)[:300]
                self.root.after(0, lambda: self.update_bubble(msg, ""))
                return
            if not text.strip():
                self.root.after(0, lambda: self.update_bubble("לא נמצא טקסט בקטע שנבחר.", ""))
                return
            self.original = text
            self.root.after(0, lambda: self.res_lbl.configure(text="מתרגם...") if self.bubble else None)
            try:
                res, src = translate(text.replace("\r", " ").replace("\n", " "))
            except Exception as e:
                res, src = "שגיאה בתרגום:\n" + str(e)[:400], ""
            self.root.after(0, lambda: self.update_bubble(res, src))
        threading.Thread(target=work, daemon=True).start()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    threading.Thread(target=mouse_hook_thread, daemon=True).start()
    App().run()
