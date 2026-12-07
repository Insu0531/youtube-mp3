@echo off
REM YouTubeMP3.exe 빌드 스크립트 -> dist\YouTubeMP3.exe
python -m pip install -U -r requirements.txt
python -m PyInstaller --noconfirm --onefile --windowed --name "YouTubeMP3" ^
  --collect-data imageio_ffmpeg --collect-submodules yt_dlp --exclude-module tkinter --exclude-module PIL ^
  --workpath build --specpath build --distpath dist youtube_mp3.py
pause
