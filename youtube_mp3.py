"""YouTube MP3 추출기 - 검색 후 상위 3개 결과 중 선택하여 MP3로 저장."""
import io
import json
import os
import queue
import re
import sys
import threading
import urllib.request
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import yt_dlp
import imageio_ffmpeg

try:
    from PIL import Image, ImageTk
except ImportError:  # 썸네일 없이도 동작
    Image = ImageTk = None

APP_NAME = "YouTube MP3 추출기"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "YouTubeMP3")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
THUMB_SIZE = (192, 108)
RESULT_COUNT = 3


def default_save_dir():
    for name in ("Music", "Downloads"):
        p = os.path.join(os.path.expanduser("~"), name)
        if os.path.isdir(p):
            return p
    return os.path.expanduser("~")


def load_config():
    cfg = {"save_dir": default_save_dir(), "quality": "192"}
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    if not os.path.isdir(cfg["save_dir"]):
        cfg["save_dir"] = default_save_dir()
    return cfg


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def fmt_duration(sec):
    if not sec:
        return "--:--"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_views(n):
    if not n:
        return ""
    if n >= 100_000_000:
        return f"조회수 {n / 100_000_000:.1f}억회"
    if n >= 10_000:
        return f"조회수 {n / 10_000:.1f}만회"
    return f"조회수 {n:,}회"


class QuietLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.events = queue.Queue()
        self.results = []
        self.thumb_refs = []
        self.busy = False

        root.title(APP_NAME)
        root.geometry("760x620")
        root.minsize(640, 560)

        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Title.TLabel", font=("맑은 고딕", 11, "bold"))
        style.configure("Sub.TLabel", font=("맑은 고딕", 9), foreground="#666")
        style.configure("Header.TLabel", font=("맑은 고딕", 16, "bold"))
        style.configure("Big.TButton", font=("맑은 고딕", 10))

        main = ttk.Frame(root, padding=14)
        main.pack(fill="both", expand=True)

        ttk.Label(main, text="🎵 YouTube MP3 추출기", style="Header.TLabel").pack(anchor="w")

        # --- 검색창 ---
        sf = ttk.Frame(main)
        sf.pack(fill="x", pady=(10, 8))
        self.query_var = tk.StringVar()
        self.entry = ttk.Entry(sf, textvariable=self.query_var, font=("맑은 고딕", 12))
        self.entry.pack(side="left", fill="x", expand=True, ipady=4)
        self.entry.bind("<Return>", lambda e: self.search())
        self.search_btn = ttk.Button(sf, text="검색", style="Big.TButton", command=self.search)
        self.search_btn.pack(side="left", padx=(8, 0), ipady=3)
        self.entry.focus_set()

        # --- 결과 영역 ---
        self.results_frame = ttk.Frame(main)
        self.results_frame.pack(fill="both", expand=True)
        self.show_placeholder("검색어를 입력하고 Enter를 누르세요.")

        # --- 저장 설정 ---
        opt = ttk.LabelFrame(main, text="저장 설정", padding=10)
        opt.pack(fill="x", pady=(8, 6))

        row1 = ttk.Frame(opt)
        row1.pack(fill="x")
        ttk.Label(row1, text="저장 폴더:").pack(side="left")
        self.dir_var = tk.StringVar(value=self.cfg["save_dir"])
        ttk.Entry(row1, textvariable=self.dir_var, state="readonly").pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Button(row1, text="변경...", command=self.choose_dir).pack(side="left")
        ttk.Button(row1, text="폴더 열기", command=self.open_dir).pack(side="left", padx=(6, 0))

        row2 = ttk.Frame(opt)
        row2.pack(fill="x", pady=(8, 0))
        ttk.Label(row2, text="음질:").pack(side="left")
        self.quality_var = tk.StringVar(value=self.cfg.get("quality", "192"))
        q = ttk.Combobox(row2, textvariable=self.quality_var, width=8, state="readonly",
                         values=["128", "192", "256", "320"])
        q.pack(side="left", padx=6)
        q.bind("<<ComboboxSelected>>", lambda e: self.persist())
        ttk.Label(row2, text="kbps").pack(side="left")
        ttk.Label(row2, text="바로가기:").pack(side="left", padx=(20, 4))
        for label, sub in (("바탕화면", "Desktop"), ("음악", "Music"), ("다운로드", "Downloads")):
            p = os.path.join(os.path.expanduser("~"), sub)
            if os.path.isdir(p):
                ttk.Button(row2, text=label, width=8,
                           command=lambda p=p: self.set_dir(p)).pack(side="left", padx=2)

        # --- 진행 상태 ---
        self.progress = ttk.Progressbar(main, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(4, 2))
        self.status_var = tk.StringVar(value="준비됨")
        ttk.Label(main, textvariable=self.status_var, style="Sub.TLabel").pack(anchor="w")

        root.after(100, self.poll_events)

    # ---------- 설정 ----------
    def persist(self):
        self.cfg["save_dir"] = self.dir_var.get()
        self.cfg["quality"] = self.quality_var.get()
        save_config(self.cfg)

    def set_dir(self, path):
        self.dir_var.set(os.path.normpath(path))
        self.persist()
        self.status_var.set(f"저장 폴더: {self.dir_var.get()}")

    def choose_dir(self):
        d = filedialog.askdirectory(initialdir=self.dir_var.get(), title="MP3 저장 폴더 선택")
        if d:
            self.set_dir(d)

    def open_dir(self):
        d = self.dir_var.get()
        os.makedirs(d, exist_ok=True)
        os.startfile(d)

    # ---------- 결과 표시 ----------
    def clear_results(self):
        for w in self.results_frame.winfo_children():
            w.destroy()
        self.thumb_refs.clear()

    def show_placeholder(self, text):
        self.clear_results()
        ttk.Label(self.results_frame, text=text, style="Sub.TLabel").pack(expand=True)

    def set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.search_btn.config(state=state)
        for btn in getattr(self, "dl_buttons", []):
            try:
                btn.config(state=state)
            except tk.TclError:
                pass

    def search(self):
        query = self.query_var.get().strip()
        if not query or self.busy:
            return
        self.set_busy(True)
        self.results = []
        self.show_placeholder(f"'{query}' 검색 중...")
        self.status_var.set("검색 중...")
        self.progress.config(mode="indeterminate")
        self.progress.start(12)
        threading.Thread(target=self.search_worker, args=(query,), daemon=True).start()

    def search_worker(self, query):
        try:
            opts = {"quiet": True, "no_warnings": True, "extract_flat": True,
                    "skip_download": True, "logger": QuietLogger()}
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{RESULT_COUNT}:{query}", download=False)
            entries = [e for e in (info.get("entries") or []) if e][:RESULT_COUNT]
            results = []
            for e in entries:
                vid = e.get("id")
                results.append({
                    "id": vid,
                    "title": e.get("title") or "(제목 없음)",
                    "channel": e.get("channel") or e.get("uploader") or "",
                    "duration": e.get("duration"),
                    "views": e.get("view_count"),
                    "url": e.get("url") or f"https://www.youtube.com/watch?v={vid}",
                    "thumb": self.fetch_thumb(vid),
                })
            self.events.put(("results", results))
        except Exception as ex:
            self.events.put(("error", f"검색 실패: {ex}"))

    @staticmethod
    def fetch_thumb(vid):
        if Image is None or not vid:
            return None
        try:
            url = f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            data = urllib.request.urlopen(req, timeout=10).read()
            img = Image.open(io.BytesIO(data)).convert("RGB")
            img.thumbnail(THUMB_SIZE)
            return img
        except Exception:
            return None

    def show_results(self, results):
        self.clear_results()
        self.results = results
        self.dl_buttons = []
        if not results:
            self.show_placeholder("검색 결과가 없습니다.")
            return
        for i, r in enumerate(results):
            card = ttk.Frame(self.results_frame, padding=6, relief="groove", borderwidth=1)
            card.pack(fill="x", pady=4)

            if r["thumb"] is not None:
                photo = ImageTk.PhotoImage(r["thumb"])
                self.thumb_refs.append(photo)
                ttk.Label(card, image=photo).pack(side="left")
            else:
                tk.Frame(card, width=THUMB_SIZE[0], height=THUMB_SIZE[1], bg="#ddd").pack(side="left")

            info = ttk.Frame(card, padding=(10, 0))
            info.pack(side="left", fill="both", expand=True)
            ttk.Label(info, text=f"{i + 1}. {r['title']}", style="Title.TLabel",
                      wraplength=330, justify="left").pack(anchor="w")
            meta = "  ·  ".join(x for x in (r["channel"], fmt_duration(r["duration"]),
                                             fmt_views(r["views"])) if x)
            ttk.Label(info, text=meta, style="Sub.TLabel").pack(anchor="w", pady=(4, 0))

            btn = ttk.Button(card, text="MP3 추출", style="Big.TButton",
                             command=lambda r=r: self.download(r))
            btn.pack(side="right", padx=6, ipady=6)
            self.dl_buttons.append(btn)

    # ---------- 다운로드 ----------
    def download(self, r):
        if self.busy:
            return
        save_dir = self.dir_var.get()
        try:
            os.makedirs(save_dir, exist_ok=True)
        except OSError as ex:
            messagebox.showerror(APP_NAME, f"저장 폴더를 만들 수 없습니다:\n{ex}")
            return
        self.set_busy(True)
        self.progress.stop()
        self.progress.config(mode="determinate", value=0)
        self.status_var.set(f"다운로드 준비 중: {r['title']}")
        threading.Thread(target=self.download_worker,
                         args=(r, save_dir, self.quality_var.get()), daemon=True).start()

    def download_worker(self, r, save_dir, quality):
        def hook(d):
            if d["status"] == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                done = d.get("downloaded_bytes") or 0
                pct = done * 100 / total if total else 0
                self.events.put(("progress", pct, f"다운로드 중... {pct:.0f}%"))
            elif d["status"] == "finished":
                self.events.put(("progress", 100, "MP3로 변환 중..."))

        result = {}

        def pp_hook(d):
            if d["status"] == "finished" and d.get("postprocessor") == "MoveFiles":
                result["path"] = d["info_dict"].get("filepath")

        opts = {
            "format": "bestaudio/best",
            "outtmpl": os.path.join(save_dir, "%(title)s.%(ext)s"),
            "windowsfilenames": True,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "logger": QuietLogger(),
            "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
            "progress_hooks": [hook],
            "postprocessor_hooks": [pp_hook],
            "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                 "preferredquality": quality},
                {"key": "FFmpegMetadata"},
            ],
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([r["url"]])
            path = result.get("path") or save_dir
            self.events.put(("done", path))
        except Exception as ex:
            msg = re.sub(r"\x1b\[[0-9;]*m", "", str(ex))
            self.events.put(("error", f"추출 실패: {msg}"))

    # ---------- 이벤트 루프 ----------
    def poll_events(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]
                if kind == "results":
                    self.progress.stop()
                    self.progress.config(mode="determinate", value=0)
                    self.set_busy(False)
                    self.show_results(ev[1])
                    self.status_var.set(f"검색 결과 {len(ev[1])}개 - 추출할 곡을 선택하세요.")
                elif kind == "progress":
                    self.progress.config(value=ev[1])
                    self.status_var.set(ev[2])
                elif kind == "done":
                    self.progress.config(value=100)
                    self.set_busy(False)
                    name = os.path.basename(ev[1])
                    self.status_var.set(f"완료: {name}")
                    if messagebox.askyesno(APP_NAME, f"MP3 저장 완료!\n\n{ev[1]}\n\n폴더를 여시겠습니까?"):
                        self.open_dir()
                elif kind == "error":
                    self.progress.stop()
                    self.progress.config(mode="determinate", value=0)
                    self.set_busy(False)
                    if not self.results:
                        self.show_placeholder("검색 결과를 불러오지 못했습니다.")
                    self.status_var.set(ev[1][:150])
                    messagebox.showerror(APP_NAME, ev[1])
        except queue.Empty:
            pass
        self.root.after(100, self.poll_events)


def selftest(out_dir):
    """빌드 검증용: python youtube_mp3.py --selftest <폴더>  (검색 + 1번 결과 MP3 추출)"""
    root = tk.Tk()
    root.withdraw()
    app = App(root)
    log = []
    app.search_worker("lofi hip hop short")
    kind, payload = app.events.get()
    log.append(f"search: {kind} {len(payload) if kind == 'results' else payload}")
    if kind == "results" and payload:
        app.show_results(payload)
        root.update()
        app.download_worker(payload[0], out_dir, "192")
        while not app.events.empty():
            ev = app.events.get()
            if ev[0] != "progress":
                log.append(f"{ev[0]}: {ev[1]}")
    with open(os.path.join(out_dir, "selftest.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(log))
    root.destroy()


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        selftest(sys.argv[2])
        return
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
