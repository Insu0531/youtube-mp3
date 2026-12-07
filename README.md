# YouTube MP3 추출기

유튜브에서 검색하고, 상위 3개 결과 중 하나를 골라 MP3로 저장하는 Windows 데스크톱 프로그램입니다.

## 기능
- 유튜브 검색 → 상위 3개 결과 표시 (썸네일, 채널, 길이, 조회수)
- 원하는 결과의 **MP3 추출** 버튼 클릭 → MP3로 변환 및 저장
- 저장 폴더 변경 / 바로가기(바탕화면·음악·다운로드) / 폴더 열기
- 음질 선택 (128 / 192 / 256 / 320 kbps)
- 설정은 `%APPDATA%\YouTubeMP3\config.json`에 저장되어 다음 실행에도 유지
- ffmpeg 내장 → 별도 설치 불필요

## 실행 (소스)
```bat
pip install -r requirements.txt
python youtube_mp3.py
```

## exe 빌드
```bat
build.bat
```
결과물: `dist\YouTubeMP3.exe`

## 참고
- 검색/다운로드는 [yt-dlp](https://github.com/yt-dlp/yt-dlp)를 사용합니다. 유튜브 측 변경으로 동작하지 않으면 `pip install -U yt-dlp` 후 다시 빌드하세요.
- 저작권이 있는 콘텐츠는 권리자의 허락 범위 내에서, 개인적 용도로만 사용하세요.
