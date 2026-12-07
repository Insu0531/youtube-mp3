"""YouTube MP3 추출기 - 검색 후 상위 3개 결과 중 선택하여 MP3로 저장 / 플레이리스트별 폴더 일괄 저장."""
import json
import os
import re
import sys
import threading
import urllib.request

import imageio_ffmpeg
import yt_dlp
from PySide6.QtCore import QObject, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QFrame,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

APP_NAME = "YouTube MP3 추출기"
CONFIG_VERSION = 3
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "YouTubeMP3")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
THUMB_W, THUMB_H = 176, 99
RESULT_COUNT = 3
WIN_W, WIN_H = 1100, 760
QUALITIES = ["128", "192", "256", "320"]
DEFAULT_PL_NAME = "새 플레이리스트"
SONG_KEYS = ("id", "title", "name", "channel", "duration", "url")


# ------------------------------------------------------------------ 설정
def default_save_dir():
    for name in ("Music", "Downloads"):
        p = os.path.join(os.path.expanduser("~"), name)
        if os.path.isdir(p):
            return p
    return os.path.expanduser("~")


def load_config():
    cfg = {"version": CONFIG_VERSION, "save_dir": default_save_dir(), "quality": "320",
           "numbering": True, "playlists": [], "current": 0}
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            saved = json.load(f)
        if saved.get("version", 1) < 2:
            saved.pop("quality", None)  # 구버전 기본값(192) 대신 320 사용
        old = saved.pop("playlist", None)  # v2: 단일 플레이리스트 → 목록으로 이전
        if old and not saved.get("playlists") and (old.get("items") or old.get("name")):
            saved["playlists"] = [{"name": old.get("name") or "내 플레이리스트",
                                   "items": old.get("items", [])}]
        cfg.update(saved)
    except (OSError, ValueError, AttributeError):
        pass
    cfg["version"] = CONFIG_VERSION
    if not os.path.isdir(cfg.get("save_dir", "")):
        cfg["save_dir"] = default_save_dir()
    if cfg.get("quality") not in QUALITIES:
        cfg["quality"] = "320"
    pls = [p for p in cfg.get("playlists") or [] if isinstance(p, dict)]
    for p in pls:
        p["name"] = str(p.get("name") or DEFAULT_PL_NAME)
        p["items"] = [song_record(s) for s in p.get("items") or [] if isinstance(s, dict)]
    if not pls:
        pls = [{"name": "내 플레이리스트", "items": []}]
    cfg["playlists"] = pls
    if not isinstance(cfg.get("current"), int) or not 0 <= cfg["current"] < len(pls):
        cfg["current"] = 0
    return cfg


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


# ------------------------------------------------------------------ 유틸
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


def safe_name(name, fallback):
    """Windows 파일/폴더 이름으로 쓸 수 없는 문자를 정리."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name)).strip().rstrip(". ")
    if name.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?i)(COM|LPT)\d", name):
        name = "_" + name
    return name[:120] or fallback


def song_record(item):
    rec = {k: item.get(k) for k in SONG_KEYS}
    rec["title"] = rec["title"] or "(제목 없음)"
    rec["name"] = (rec["name"] or rec["title"]).strip() or rec["title"]
    if not rec["url"] and rec["id"]:
        rec["url"] = f"https://www.youtube.com/watch?v={rec['id']}"
    return rec


def clean_error(ex):
    return re.sub(r"\x1b\[[0-9;]*m", "", str(ex)).replace("ERROR: ", "")


class QuietLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


# ------------------------------------------------------------------ 검색 / 다운로드 (GUI 비의존)
def fetch_thumb_bytes(vid):
    try:
        req = urllib.request.Request(f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                                     headers={"User-Agent": "Mozilla/5.0"})
        return urllib.request.urlopen(req, timeout=10).read()
    except Exception:
        return None


def search_youtube(query, count=RESULT_COUNT):
    opts = {"quiet": True, "no_warnings": True, "extract_flat": True,
            "skip_download": True, "logger": QuietLogger()}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{count}:{query}", download=False)
    results = []
    for e in [e for e in (info.get("entries") or []) if e][:count]:
        vid = e.get("id")
        results.append({
            "id": vid,
            "title": e.get("title") or "(제목 없음)",
            "channel": e.get("channel") or e.get("uploader") or "",
            "duration": e.get("duration"),
            "views": e.get("view_count"),
            "url": e.get("url") or f"https://www.youtube.com/watch?v={vid}",
            "thumb": fetch_thumb_bytes(vid) if vid else None,
        })
    return results


def download_mp3(item, folder, quality, prefix="", on_progress=None):
    """item 하나를 folder에 MP3로 저장하고 최종 파일 경로를 반환.
    item["name"]이 있으면 그 이름을 파일명으로 사용."""
    def hook(d):
        if not on_progress:
            return
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            on_progress(done * 100 / total if total else 0, "다운로드 중")
        elif d["status"] == "finished":
            on_progress(100, "MP3 변환 중")

    result = {}

    def pp_hook(d):
        if d["status"] == "finished" and d.get("postprocessor") == "MoveFiles":
            result["path"] = d["info_dict"].get("filepath")

    if item.get("name"):
        base = safe_name(item["name"], "track").replace("%", "%%")
    else:
        base = "%(title)s"
    opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(folder, prefix.replace("%", "%%") + base + ".%(ext)s"),
        "windowsfilenames": True,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "logger": QuietLogger(),
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
        "progress_hooks": [hook],
        "postprocessor_hooks": [pp_hook],
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": quality},
            {"key": "FFmpegMetadata"},
        ],
    }
    os.makedirs(folder, exist_ok=True)
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([item["url"]])
    return result.get("path") or folder


def download_batch(items, folder, quality, numbering, on_progress=None):
    """여러 곡을 순서대로 저장. (성공 경로 목록, [(이름, 오류)]) 반환."""
    ok, failed = [], []
    n = len(items)
    width = max(2, len(str(n)))
    for i, item in enumerate(items):
        prefix = f"{i + 1:0{width}d}. " if numbering and n > 1 else ""
        label = item.get("name") or item["title"]

        def prog(pct, stage, i=i, label=label):
            if on_progress:
                overall = (i + pct / 100) / n * 100
                head = f"[{i + 1}/{n}] " if n > 1 else ""
                on_progress(overall, f"{head}{stage} {pct:.0f}% - {label}")

        try:
            ok.append(download_mp3(item, folder, quality, prefix, prog))
        except Exception as ex:
            failed.append((label, clean_error(ex)))
    return ok, failed


# ------------------------------------------------------------------ GUI
class Bridge(QObject):
    search_done = Signal(list)
    search_failed = Signal(str)
    progress = Signal(float, str)
    job_done = Signal(list, list, str)


STYLE = """
QWidget { font-family: '맑은 고딕'; font-size: 10pt; }
QLabel#header { font-size: 17pt; font-weight: bold; }
QLabel#title { font-size: 10.5pt; font-weight: bold; }
QLabel#sub, QLabel#status { color: #666; }
QLabel#section { font-weight: bold; }
QLineEdit#search { font-size: 12.5pt; padding: 6px 8px; }
QFrame#card { border: 1px solid #ddd; border-radius: 8px; background: #fff; }
QPushButton { padding: 6px 12px; }
QPushButton#small { padding: 4px 8px; }
QPushButton#primary { background: #e53935; color: white; border: none; border-radius: 5px; font-weight: bold; }
QPushButton#primary:hover { background: #c62828; }
QPushButton#primary:disabled { background: #e8a5a3; }
QListWidget { font-size: 9.5pt; }
QListWidget#playlists::item { padding: 3px 2px; }
QListWidget#playlists::item:selected { background: #e53935; color: white; }
"""


class ResultCard(QFrame):
    def __init__(self, idx, item, on_download, on_add):
        super().__init__()
        self.setObjectName("card")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)

        thumb = QLabel()
        thumb.setFixedSize(THUMB_W, THUMB_H)
        thumb.setStyleSheet("background:#ddd; border-radius:4px;")
        pm = QPixmap()
        if item.get("thumb") and pm.loadFromData(item["thumb"]):
            thumb.setPixmap(pm.scaled(THUMB_W, THUMB_H, Qt.KeepAspectRatioByExpanding,
                                      Qt.SmoothTransformation))
        lay.addWidget(thumb)

        info = QVBoxLayout()
        title = QLabel(f"{idx}. {item['title']}")
        title.setObjectName("title")
        title.setWordWrap(True)
        meta = QLabel("  ·  ".join(x for x in (item["channel"], fmt_duration(item["duration"]),
                                               fmt_views(item["views"])) if x))
        meta.setObjectName("sub")
        info.addWidget(title)
        info.addWidget(meta)
        info.addStretch()
        lay.addLayout(info, 1)

        btns = QVBoxLayout()
        self.dl_btn = QPushButton("MP3 받기")
        self.dl_btn.setFixedWidth(130)
        self.dl_btn.setObjectName("primary")
        self.dl_btn.clicked.connect(lambda: on_download(item))
        self.add_btn = QPushButton("+ 플레이리스트")
        self.add_btn.setFixedWidth(130)
        self.add_btn.clicked.connect(lambda: on_add(item))
        btns.addStretch()
        btns.addWidget(self.dl_btn)
        btns.addWidget(self.add_btn)
        btns.addStretch()
        lay.addLayout(btns)

    def mark_added(self, added, pl_name):
        self.add_btn.setText("✓ 담김" if added else "+ 플레이리스트")
        self.add_btn.setEnabled(not added)
        self.add_btn.setToolTip(f"'{pl_name}'에 {'담겨 있음' if added else '담기'}")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.playlists = self.cfg["playlists"]   # [{"name", "items": [song]}]
        self.cur = self.cfg["current"]
        self.busy = False
        self.loading = False
        self.cards = []
        self.last_results = []
        self.bridge = Bridge()
        self.bridge.search_done.connect(self.on_search_done)
        self.bridge.search_failed.connect(self.on_search_failed)
        self.bridge.progress.connect(self.on_progress)
        self.bridge.job_done.connect(self.on_job_done)
        self.sync_timer = QTimer(self, singleShot=True, interval=0)
        self.sync_timer.timeout.connect(self.sync_songs_from_list)

        self.setWindowTitle(APP_NAME)
        self.setFixedSize(WIN_W, WIN_H)
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 12, 16, 12)

        header = QLabel("🎵 YouTube MP3 추출기")
        header.setObjectName("header")
        root.addWidget(header)

        # 검색창
        srow = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("search")
        self.search_edit.setPlaceholderText("노래 제목, 가수 이름 등을 입력하고 Enter")
        self.search_edit.returnPressed.connect(self.search)
        self.search_btn = QPushButton("검색")
        self.search_btn.setObjectName("primary")
        self.search_btn.setMinimumHeight(36)
        self.search_btn.clicked.connect(self.search)
        srow.addWidget(self.search_edit, 1)
        srow.addWidget(self.search_btn)
        root.addLayout(srow)

        # 본문: 검색 결과(좌) + 플레이리스트(우)
        body = QHBoxLayout()
        root.addLayout(body, 1)

        self.results_box = QVBoxLayout()
        self.results_holder = QWidget()
        self.results_holder.setLayout(self.results_box)
        body.addWidget(self.results_holder, 3)
        self.show_placeholder("검색어를 입력하고 Enter를 누르세요.")

        body.addWidget(self.build_playlist_panel(), 2)

        # 저장 설정
        opt = QGroupBox("저장 설정")
        ol = QVBoxLayout(opt)
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("저장 폴더:"))
        self.dir_edit = QLineEdit(self.cfg["save_dir"])
        self.dir_edit.setReadOnly(True)
        r1.addWidget(self.dir_edit, 1)
        b = QPushButton("변경...")
        b.clicked.connect(self.choose_dir)
        r1.addWidget(b)
        b = QPushButton("폴더 열기")
        b.clicked.connect(lambda: self.open_folder(self.dir_edit.text()))
        r1.addWidget(b)
        ol.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("음질:"))
        self.quality = QComboBox()
        self.quality.addItems([f"{q} kbps" for q in QUALITIES])
        self.quality.setCurrentIndex(QUALITIES.index(self.cfg["quality"]))
        self.quality.currentIndexChanged.connect(self.persist)
        r2.addWidget(self.quality)
        r2.addSpacing(24)
        r2.addWidget(QLabel("바로가기:"))
        for label, loc in (("바탕화면", QStandardPaths.DesktopLocation),
                           ("음악", QStandardPaths.MusicLocation),
                           ("다운로드", QStandardPaths.DownloadLocation)):
            p = QStandardPaths.writableLocation(loc)
            if p and os.path.isdir(p):
                b = QPushButton(label)
                b.clicked.connect(lambda _=False, p=p: self.set_dir(p))
                r2.addWidget(b)
        r2.addStretch()
        ol.addLayout(r2)
        root.addWidget(opt)

        # 진행 상태
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(10)
        root.addWidget(self.progress)
        self.status = QLabel("준비됨")
        self.status.setObjectName("status")
        root.addWidget(self.status)

        self.reload_playlist_list()
        self.search_edit.setFocus()

    # ---------------- 플레이리스트 패널 구성
    def build_playlist_panel(self):
        box = QGroupBox("플레이리스트")
        lay = QVBoxLayout(box)

        top = QHBoxLayout()
        lbl = QLabel("내 플레이리스트")
        lbl.setObjectName("section")
        top.addWidget(lbl)
        top.addStretch()
        b = QPushButton("+ 새 플레이리스트")
        b.setObjectName("small")
        b.clicked.connect(self.new_playlist)
        top.addWidget(b)
        b = QPushButton("삭제")
        b.setObjectName("small")
        b.clicked.connect(self.delete_playlist)
        top.addWidget(b)
        lay.addLayout(top)

        self.pl_names = QListWidget()
        self.pl_names.setObjectName("playlists")
        self.pl_names.setFixedHeight(118)
        self.pl_names.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.pl_names.currentRowChanged.connect(self.on_playlist_selected)
        self.pl_names.itemChanged.connect(self.on_playlist_renamed)
        lay.addWidget(self.pl_names)

        self.songs_label = QLabel()
        self.songs_label.setObjectName("section")
        lay.addWidget(self.songs_label)

        self.songs = QListWidget()
        self.songs.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.songs.setTextElideMode(Qt.ElideRight)
        self.songs.setDragDropMode(QAbstractItemView.InternalMove)
        self.songs.setDefaultDropAction(Qt.MoveAction)
        self.songs.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.songs.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.songs.itemChanged.connect(self.on_song_renamed)
        m = self.songs.model()
        for sig in (m.rowsMoved, m.rowsInserted, m.rowsRemoved):
            sig.connect(lambda *_: None if self.loading else self.sync_timer.start())
        lay.addWidget(self.songs, 1)

        hint = QLabel("더블클릭: 이름 변경(=파일명) · 드래그: 순서 변경 · Delete: 삭제")
        hint.setObjectName("sub")
        lay.addWidget(hint)
        QShortcut(QKeySequence.Delete, self.songs, activated=self.remove_selected_songs,
                  context=Qt.WidgetShortcut)
        QShortcut(QKeySequence.Delete, self.pl_names, activated=self.delete_playlist,
                  context=Qt.WidgetShortcut)

        row = QHBoxLayout()
        b = QPushButton("선택 곡 삭제")
        b.clicked.connect(self.remove_selected_songs)
        row.addWidget(b)
        self.numbering = QCheckBox("파일명 앞 순서 번호 (01. 02. ...)")
        self.numbering.setChecked(bool(self.cfg.get("numbering", True)))
        self.numbering.toggled.connect(self.persist)
        row.addWidget(self.numbering)
        lay.addLayout(row)

        self.pl_dl_btn = QPushButton()
        self.pl_dl_btn.setObjectName("primary")
        self.pl_dl_btn.setMinimumHeight(38)
        self.pl_dl_btn.clicked.connect(self.download_playlist)
        lay.addWidget(self.pl_dl_btn)
        return box

    # ---------------- 설정
    def persist(self, *_):
        self.cfg["save_dir"] = self.dir_edit.text()
        self.cfg["quality"] = QUALITIES[self.quality.currentIndex()]
        self.cfg["numbering"] = self.numbering.isChecked()
        self.cfg["playlists"] = self.playlists
        self.cfg["current"] = self.cur
        save_config(self.cfg)

    def set_dir(self, path):
        self.dir_edit.setText(os.path.normpath(path))
        self.persist()
        self.status.setText(f"저장 폴더: {self.dir_edit.text()}")

    def choose_dir(self):
        d = QFileDialog.getExistingDirectory(self, "MP3 저장 폴더 선택", self.dir_edit.text())
        if d:
            self.set_dir(d)

    def open_folder(self, path):
        os.makedirs(path, exist_ok=True)
        os.startfile(path)

    # ---------------- 검색 결과
    def clear_results(self):
        self.cards = []
        while self.results_box.count():
            w = self.results_box.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()

    def show_placeholder(self, text):
        self.clear_results()
        lbl = QLabel(text)
        lbl.setObjectName("sub")
        lbl.setAlignment(Qt.AlignCenter)
        self.results_box.addWidget(lbl)

    def set_busy(self, busy):
        self.busy = busy
        self.search_btn.setEnabled(not busy)
        self.pl_dl_btn.setEnabled(not busy)
        for c in self.cards:
            c.dl_btn.setEnabled(not busy)

    def search(self):
        query = self.search_edit.text().strip()
        if not query or self.busy:
            return
        self.set_busy(True)
        self.last_results = []
        self.show_placeholder(f"'{query}' 검색 중...")
        self.status.setText("검색 중...")
        self.progress.setRange(0, 0)

        def work():
            try:
                self.bridge.search_done.emit(search_youtube(query))
            except Exception as ex:
                self.bridge.search_failed.emit(f"검색 실패: {clean_error(ex)}")
        threading.Thread(target=work, daemon=True).start()

    def on_search_done(self, results):
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.clear_results()
        self.last_results = results
        if not results:
            self.show_placeholder("검색 결과가 없습니다.")
        for i, item in enumerate(results, 1):
            card = ResultCard(i, item, self.download_single, self.add_to_playlist)
            self.cards.append(card)
            self.results_box.addWidget(card)
        self.results_box.addStretch()
        self.refresh_cards()
        self.set_busy(False)
        self.status.setText(f"검색 결과 {len(results)}개 - 바로 받거나 플레이리스트에 담으세요.")

    def on_search_failed(self, msg):
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.show_placeholder("검색 결과를 불러오지 못했습니다.")
        self.set_busy(False)
        self.status.setText(msg[:150])
        QMessageBox.warning(self, APP_NAME, msg)

    def refresh_cards(self):
        pl = self.current_playlist()
        ids = {s["id"] for s in pl["items"]}
        for c, item in zip(self.cards, self.last_results):
            c.mark_added(item["id"] in ids, pl["name"])

    # ---------------- 플레이리스트 관리
    def current_playlist(self):
        return self.playlists[self.cur]

    def unique_name(self, base, skip=None):
        names = {p["name"] for i, p in enumerate(self.playlists) if i != skip}
        if base not in names:
            return base
        n = 2
        while f"{base} ({n})" in names:
            n += 1
        return f"{base} ({n})"

    def reload_playlist_list(self):
        self.loading = True
        self.pl_names.clear()
        for p in self.playlists:
            it = QListWidgetItem(f"{p['name']}")
            it.setFlags(it.flags() | Qt.ItemIsEditable)
            it.setToolTip("더블클릭하여 이름 변경")
            self.pl_names.addItem(it)
        self.loading = False
        self.pl_names.setCurrentRow(self.cur)
        self.reload_songs()

    def on_playlist_selected(self, row):
        if self.loading or row < 0:
            return
        self.cur = row
        self.reload_songs()
        self.persist()

    def on_playlist_renamed(self, it):
        if self.loading:
            return
        row = self.pl_names.row(it)
        new = it.text().strip()
        old = self.playlists[row]["name"]
        new = self.unique_name(new, skip=row) if new else old
        self.playlists[row]["name"] = new
        if it.text() != new:
            self.loading = True
            it.setText(new)
            self.loading = False
        self.update_playlist_labels()
        self.refresh_cards()
        self.persist()
        if new != old:
            self.status.setText(f"플레이리스트 이름 변경: {old} → {new}")

    def new_playlist(self):
        self.playlists.append({"name": self.unique_name(DEFAULT_PL_NAME), "items": []})
        self.cur = len(self.playlists) - 1
        self.reload_playlist_list()
        self.persist()
        self.pl_names.setFocus()
        self.pl_names.editItem(self.pl_names.item(self.cur))  # 바로 이름 입력

    def delete_playlist(self):
        pl = self.current_playlist()
        if QMessageBox.question(
                self, APP_NAME,
                f"'{pl['name']}' 플레이리스트를 삭제할까요? ({len(pl['items'])}곡)\n"
                "이미 저장된 MP3 파일은 지워지지 않습니다.") != QMessageBox.Yes:
            return
        del self.playlists[self.cur]
        if not self.playlists:
            self.playlists.append({"name": "내 플레이리스트", "items": []})
        self.cur = min(self.cur, len(self.playlists) - 1)
        self.reload_playlist_list()
        self.persist()

    def reload_songs(self):
        self.loading = True
        self.songs.clear()
        for s in self.current_playlist()["items"]:
            it = QListWidgetItem(s["name"])
            it.setFlags(it.flags() | Qt.ItemIsEditable)
            it.setData(Qt.UserRole, s)
            it.setToolTip(f"원제목: {s['title']}\n{s.get('channel') or ''} · {fmt_duration(s.get('duration'))}")
            self.songs.addItem(it)
        self.loading = False
        self.update_playlist_labels()
        self.refresh_cards()

    def sync_songs_from_list(self):
        """드래그/삭제 후 리스트 위젯 순서를 데이터에 반영."""
        items = []
        for i in range(self.songs.count()):
            s = self.songs.item(i).data(Qt.UserRole)
            if s:
                items.append(s)
        self.current_playlist()["items"] = items
        self.update_playlist_labels()
        self.refresh_cards()
        self.persist()

    def on_song_renamed(self, it):
        if self.loading:
            return
        s = it.data(Qt.UserRole)
        if not s:
            return
        new = it.text().strip() or s["title"]
        s["name"] = new
        self.loading = True
        it.setText(new)
        it.setData(Qt.UserRole, s)
        self.loading = False
        self.sync_songs_from_list()
        self.status.setText(f"곡 이름 변경: {new}")

    def add_to_playlist(self, item):
        pl = self.current_playlist()
        if item["id"] in {s["id"] for s in pl["items"]}:
            return
        pl["items"].append(song_record(item))
        self.reload_songs()
        self.persist()
        self.status.setText(f"'{pl['name']}'에 추가: {item['title']}")

    def remove_selected_songs(self):
        rows = sorted((self.songs.row(i) for i in self.songs.selectedItems()), reverse=True)
        if not rows:
            return
        items = self.current_playlist()["items"]
        for r in rows:
            del items[r]
        self.reload_songs()
        self.persist()

    def update_playlist_labels(self):
        pl = self.current_playlist()
        n = len(pl["items"])
        self.songs_label.setText(f"곡 목록 - {pl['name']} ({n}곡)")
        self.pl_dl_btn.setText(f"'{pl['name']}' 폴더로 전체 다운로드 ({n}곡)")

    # ---------------- 다운로드
    def download_single(self, item):
        self.start_job([item], self.dir_edit.text(), numbering=False)

    def download_playlist(self):
        pl = self.current_playlist()
        if not pl["items"]:
            QMessageBox.information(self, APP_NAME, "플레이리스트가 비어 있습니다.\n검색 결과에서 '+ 플레이리스트'로 곡을 담으세요.")
            return
        folder = os.path.join(self.dir_edit.text(), safe_name(pl["name"], "플레이리스트"))
        self.start_job([dict(s) for s in pl["items"]], folder, numbering=self.numbering.isChecked())

    def start_job(self, items, folder, numbering):
        if self.busy:
            return
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as ex:
            QMessageBox.critical(self, APP_NAME, f"폴더를 만들 수 없습니다:\n{ex}")
            return
        self.set_busy(True)
        self.progress.setValue(0)
        self.status.setText("다운로드 준비 중...")
        quality = QUALITIES[self.quality.currentIndex()]

        def work():
            ok, failed = download_batch(
                items, folder, quality, numbering,
                lambda pct, text: self.bridge.progress.emit(pct, text))
            self.bridge.job_done.emit(ok, failed, folder)
        threading.Thread(target=work, daemon=True).start()

    def on_progress(self, pct, text):
        self.progress.setValue(int(pct * 10))
        self.status.setText(text)

    def on_job_done(self, ok, failed, folder):
        self.set_busy(False)
        self.progress.setValue(1000 if ok else 0)
        if len(ok) == 1 and not failed:
            msg = f"MP3 저장 완료!\n\n{ok[0]}"
        else:
            msg = f"{len(ok)}곡 저장 완료" + (f", {len(failed)}곡 실패" if failed else "") + f"\n\n폴더: {folder}"
            if failed:
                msg += "\n\n실패 목록:\n" + "\n".join(f"- {t}: {e[:120]}" for t, e in failed)
        self.status.setText(msg.splitlines()[0])
        if not ok:
            QMessageBox.critical(self, APP_NAME, msg)
            return
        if QMessageBox.question(self, APP_NAME, msg + "\n\n폴더를 여시겠습니까?") == QMessageBox.Yes:
            self.open_folder(folder)


# ------------------------------------------------------------------ 진입점
def selftest(out_dir):
    """빌드 검증용: YouTubeMP3.exe --selftest <폴더>"""
    log = []
    try:
        app = QApplication.instance() or QApplication(sys.argv)
        w = MainWindow()
        results = search_youtube("lofi hip hop short")
        log.append(f"search: {len(results)} results, thumbs={sum(1 for r in results if r['thumb'])}")
        w.on_search_done(results)
        app.processEvents()
        items = [song_record(r) for r in results[:2]]
        items[0]["name"] = "내가 바꾼 이름: 1번곡?"
        folder = os.path.join(out_dir, safe_name("테스트 플레이리스트", "pl"))
        ok, failed = download_batch(items, folder, "320", True)
        log.append(f"batch ok={len(ok)} failed={failed}")
        log.extend(ok)
        w.close()
    except Exception as ex:
        log.append(f"EXCEPTION: {ex!r}")
    with open(os.path.join(out_dir, "selftest.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(log))


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        selftest(sys.argv[2])
        return
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
