#!/usr/bin/env python3
"""Lazy Janitor — 다운로드·휴지통·앱 정리 앱.

- 다운로드: ~/Downloads 바로 아래 파일을 종류별 폴더(_정리/<종류>)로 옮긴다.
  오래된 설치파일(dmg/pkg/.app 등)은 휴지통으로 보낸다.
- 휴지통: 목록·용량을 보고, 오래된 것만 또는 전체를 비울 수 있다.
- 앱: /Applications 앱을 크기순으로 보고 선택한 앱을 휴지통으로 보낸다.

폴더(앱 번들 제외), 숨김 파일, 다운로드 중인 파일은 건드리지 않는다.
이름이 겹치면 덮어쓰지 않고 (1), (2)를 붙인다.
이동 기록을 남겨 마지막 이동을 되돌릴 수 있다(휴지통 비우기는 되돌릴 수 없다).
"""
import argparse
import json
import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import unicodedata
import time
import urllib.request
from datetime import datetime
from pathlib import Path

CATEGORIES = {
    "문서": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "hwp", "hwpx",
             "txt", "md", "csv", "rtf", "odt", "pages", "numbers", "key", "epub"},
    "이미지": {"png", "jpg", "jpeg", "gif", "webp", "heic", "heif", "svg",
               "bmp", "tiff", "tif", "ico", "psd", "ai", "sketch", "fig"},
    "동영상": {"mp4", "mov", "mkv", "avi", "webm", "m4v", "wmv", "flv"},
    "오디오": {"mp3", "wav", "m4a", "flac", "aac", "ogg", "aiff"},
    "압축파일": {"zip", "tar", "gz", "tgz", "bz2", "xz", "7z", "rar"},
    "설치파일": {"dmg", "pkg", "iso", "app", "msi", "exe"},
    "개발": {"py", "js", "ts", "tsx", "jsx", "java", "kt", "swift", "c", "cpp",
             "h", "go", "rs", "rb", "php", "html", "css", "json", "xml",
             "yml", "yaml", "toml", "sql", "sh", "ipynb", "jar", "war"},
    "폰트": {"ttf", "otf", "woff", "woff2"},
}
EXT_TO_CATEGORY = {ext: cat for cat, exts in CATEGORIES.items() for ext in exts}
PARTIAL_SUFFIXES = {".crdownload", ".download", ".part", ".partial", ".tmp"}
DEST_ROOT_NAME = "_정리"
APP_DIRS = [Path("/Applications"), Path.home() / "Applications"]
HISTORY_PATH = (Path.home() / "Library" / "Application Support"
                / "LazyJanitor" / "history.json")
LEGACY_HISTORY_PATH = (Path.home() / "Library" / "Application Support"
                       / "DownloadsOrganizer" / "history.json")
VERSION = "1.31.2"
UPDATE_CHECK_URL = ("https://raw.githubusercontent.com/hunchulchoi/"
                    "lazy-janitor/main/pyproject.toml")


def _version_tuple(version: str):
    return tuple(int(part) for part in re.findall(r"\d+", version)[:3])


def extract_version(text: str):
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return match.group(1) if match else None


def check_for_update(fetcher=None):
    """새 버전이 있으면 그 버전을, 없거나 확인이 안 되면 None을 돌려준다."""
    if os.environ.get("LAZY_JANITOR_NO_UPDATE_CHECK"):
        return None
    try:
        if fetcher is None:
            url = f"{UPDATE_CHECK_URL}?t={int(time.time())}"
            with urllib.request.urlopen(url, timeout=5) as resp:
                text = resp.read().decode("utf-8", "replace")
        else:
            text = fetcher()
        latest = extract_version(text)
    except Exception:
        return None
    if latest and _version_tuple(latest) > _version_tuple(VERSION):
        return latest
    return None


def is_brew_install() -> bool:
    here = str(Path(__file__).resolve())
    return "/Cellar/lazy-janitor/" in here or "/homebrew/" in here


def run_self_update() -> bool:
    """brew 설치면 brew로 업데이트한다. 성공하면 True."""
    if not is_brew_install() or not shutil.which("brew"):
        print("자동 업데이트는 Homebrew 설치에서만 됩니다:")
        print("  brew install hunchulchoi/tap/lazy-janitor")
        return False
    print("brew update 중...")
    subprocess.run(["brew", "update"], check=False)
    print("brew upgrade lazy-janitor 중...")
    result = subprocess.run(["brew", "upgrade", "lazy-janitor"], check=False)
    return result.returncode == 0



# 한글 입력 상태에서도 같은 물리 키로 인식하기 위한 자모→영문 매핑.
# D/d, A/a, U/u처럼 자모가 같은 대소문자는 구분할 수 없어 소문자로 본다.
JAMO_KEYS = {
    "ㅂ": "q", "ㅈ": "w", "ㄷ": "e", "ㄱ": "r", "ㅅ": "t", "ㅛ": "y",
    "ㅕ": "u", "ㅑ": "i", "ㅐ": "o", "ㅖ": "p", "ㅁ": "a", "ㄴ": "s",
    "ㅇ": "d", "ㄹ": "f", "ㅎ": "g", "ㅗ": "h", "ㅓ": "j", "ㅏ": "k",
    "ㅣ": "l", "ㅋ": "z", "ㅌ": "x", "ㅊ": "c", "ㅍ": "v", "ㅠ": "b",
    "ㅜ": "n", "ㅡ": "m", "ㅃ": "Q", "ㅉ": "W", "ㄸ": "E", "ㄲ": "R",
    "ㅆ": "T", "ㅒ": "O",
}

SORT_MODES = ["이름순", "크기 큰순", "크기 작은순", "최신순", "오래된순",
              "종류순", "안 쓴 지 오래된순"]


def sort_items(items, mode: int):
    def name_of(i):
        return display_name(i.get("name") or i["path"].name).lower()
    if mode == 1:
        return sorted(items, key=lambda i: -i["size"])
    if mode == 2:
        return sorted(items, key=lambda i: i["size"])
    if mode == 3:
        return sorted(items, key=lambda i: -i["mtime"])
    if mode == 4:
        return sorted(items, key=lambda i: i["mtime"])
    if mode == 5:
        return sorted(items, key=lambda i: (i.get("category", ""),
                                            name_of(i)))
    if mode == 6:
        # 마지막 사용 기록이 없는 앱이 맨 위로
        return sorted(items,
                      key=lambda i: (i.get("last_used") is not None,
                                     i.get("last_used") or 0))
    return sorted(items, key=name_of)


def filter_items(items, query: str):
    if not query:
        return list(items)
    q = display_name(query).lower()
    return [i for i in items
            if q in display_name(i.get("name") or i["path"].name).lower()
            or q in display_name(i.get("category", "")).lower()]


def size_tier(size: int) -> int:
    """0 기본, 1 노랑(10MB+), 2 자홍(100MB+), 3 빨강(1GB+)."""
    if size >= 1024 ** 3:
        return 3
    if size >= 100 * 1024 ** 2:
        return 2
    if size >= 10 * 1024 ** 2:
        return 1
    return 0


PERMISSION_HINT = ("접근 권한이 없습니다 — o를 누르면 전체 디스크 "
                   "접근 권한 설정이 열립니다. 터미널을 허용하세요")



# --- i18n: 한국어 원문을 영어/일본어로 바꿔 보여준다 ---
# phrase: (english, japanese)
TRANSLATIONS = {
    "0 분석": ("0 Analyze", "0 分析"),
    "1 다운로드": ("1 Downloads", "1 ダウンロード"),
    "2 휴지통": ("2 Trash", "2 ゴミ箱"),
    "3 앱": ("3 Apps", "3 アプリ"),
    "4 히스토리": ("4 History", "4 履歴"),
    "5 도커": ("5 Docker", "5 Docker"),
    "6 캐시": ("6 Cache", "6 キャッシュ"),
    "디스크 전체": ("Disk", "ディスク全体"),
    "남은 용량": ("Free", "空き容量"),
    "새 버전": ("New version", "新しいバージョン"),
    "있음 — U 눌러 업데이트하세요": ("available — press U to update",
                                   "があります — Uで更新"),
    "한글 입력 상태 — 키는 그대로 동작": ("Korean input — keys still work",
                                        "韓国語入力 — キーはそのまま動作"),
    "지울 만한 것들을 찾았어요": ("Found things you can clean up",
                                "削除できそうなものが見つかりました"),
    "분석 중": ("Analyzing", "分析中"),
    "불러오는 중": ("Loading", "読み込み中"),
    "선택 항목 약": ("Selected ≈", "選択項目 約"),
    "확보": ("to reclaim", "確保"),
    "Enter 자세히 보기 · 스페이스 선택 · ": ("Enter: details · Space: select · ",
                                          "Enter: 詳細 · スペース: 選択 · "),
    "c 선택 항목 정리 · 숫자 키로 다른 탭 이동":
        ("c: clean selected · number keys switch tabs",
         "c: 選択項目を整理 · 数字キーでタブ移動"),
    "정리할 게 없어요. 깨끗합니다": ("Nothing to clean. All tidy",
                                  "整理するものはありません。きれいです"),
    "선택": ("Sel", "選択"),
    "항목": ("Item", "項目"),
    "예상 확보": ("Reclaim", "確保見込み"),
    "설명": ("Detail", "説明"),
    "이름": ("Name", "名前"),
    "종류": ("Type", "種類"),
    "크기": ("Size", "サイズ"),
    "상세": ("Detail", "詳細"),
    "파일명": ("File", "ファイル名"),
    "수정일": ("Modified", "更新日"),
    "이동 위치": ("Destination", "移動先"),
    "마지막 사용": ("Last used", "最終使用"),
    "날짜": ("Date", "日付"),
    "동작": ("Action", "操作"),
    "위치": ("Location", "場所"),
    "기록 없음": ("No record", "記録なし"),
    "일 전": ("d ago", "日前"),
    "개": ("", "件"),
    "휴지통 30일 지난 항목": ("Trash items older than 30 days",
                            "ゴミ箱の30日以上前の項目"),
    "다운로드 오래된 설치파일": ("Old installers in Downloads",
                              "ダウンロードの古いインストーラ"),
    "개발 캐시": ("Dev caches", "開発キャッシュ"),
    "Maven 로컬 저장소": ("Maven local repository", "Mavenローカルリポジトリ"),
    "큰 캐시 폴더": ("Large cache folders", "大きなキャッシュフォルダ"),
    "180일 넘게 안 쓴 앱": ("Apps unused for 180+ days",
                          "180日以上使っていないアプリ"),
    "도커 prune": ("Docker prune", "Docker prune"),
    "영구 삭제": ("Permanent delete", "完全削除"),
    "휴지통으로": ("To Trash", "ゴミ箱へ"),
    "다시 받음": ("re-downloads", "再ダウンロード"),
    "빌드 캐시 영구 삭제": ("Delete build cache", "ビルドキャッシュを削除"),
    "이름 없는 이미지·안 쓰는 볼륨·빌드 캐시":
        ("Dangling images, unused volumes, build cache",
         "名前なしイメージ・未使用ボリューム・ビルドキャッシュ"),
    "앱 탭에서 확인": ("see Apps tab", "アプリタブで確認"),
    "곳": (" places", "か所"),
    "등": (" etc.", "など"),
    "다운로드 전체": ("Downloads total", "ダウンロード全体"),
    "정리 대상": ("To organize", "整理対象"),
    "최근 7일 제외": ("Exclude last 7 days", "最近7日を除外"),
    "30일 지난 설치파일은 휴지통으로": ("Installers 30+ days to Trash",
                                     "30日以上前のインストーラはゴミ箱へ"),
    "휴지통행": ("to Trash", "ゴミ箱行き"),
    "종류 필터 켜짐(스페이스로 해제)": ("type filter on (Space to clear)",
                                     "種類フィルタ有効(スペースで解除)"),
    "휴지통 전체": ("Trash total", "ゴミ箱全体"),
    "30일 지난 것": ("Older than 30 days", "30日以上前"),
    "앱": ("Apps", "アプリ"),
    "이미지": ("Images", "イメージ"),
    "볼륨": ("Volumes", "ボリューム"),
    "캐시": ("Cache", "キャッシュ"),
    "전체": ("total", "全体"),
    "사용 중인 이미지는 강제 삭제 필요": ("in-use images need force delete",
                                       "使用中イメージは強制削除が必要"),
    "스페이스 선택 · d 삭제 · D/x 강제 삭제 · p prune · P 전체 prune ":
        ("Space select · d delete · D/x force · p prune · P full prune ",
         "スペース選択 · d削除 · D/x強制 · p prune · P全体prune "),
    "~/Library/Caches와 ~/.cache · 스페이스 선택 · ":
        ("~/Library/Caches and ~/.cache · Space select · ",
         "~/Library/Cachesと~/.cache · スペース選択 · "),
    "d 휴지통으로 · D/x 영구 삭제": ("d to Trash · D/x permanent",
                                   "d ゴミ箱へ · D/x 完全削除"),
    "Enter: 앱만 휴지통으로 · d: 관련 파일까지 정식 삭제 (brew 앱은 brew uninstall)":
        ("Enter: app to Trash · d: uninstall with files (brew apps via brew uninstall)",
         "Enter: アプリのみゴミ箱へ · d: 関連ファイルごと削除 (brewアプリはbrew uninstall)"),
    "크기 색: 노랑 10MB+ · 자홍 100MB+ · 빨강 1GB+":
        ("Size colors: yellow 10MB+ · magenta 100MB+ · red 1GB+",
         "サイズ色: 黄10MB+ · 紫100MB+ · 赤1GB+"),
    "이동/이동/이동": ("", ""),
    "↑↓/jk 이동 · 스페이스 선택 · A 전체 선택 · ":
        ("↑↓/jk move · Space select · A select all · ",
         "↑↓/jk移動 · スペース選択 · A全選択 · "),
    "d 삭제 · D 강제 삭제 · / 검색 · s 정렬 · ":
        ("d delete · D force · / search · s sort · ",
         "d削除 · D強制 · /検索 · s並び替え · "),
    "d 삭제 · D 영구 삭제 · / 검색 · s 정렬 · ":
        ("d delete · D permanent · / search · s sort · ",
         "d削除 · D完全削除 · /検索 · s並び替え · "),
    "g 새로고침 · Tab 탭 이동 · q 종료":
        ("g refresh · Tab switch tab · q quit",
         "g更新 · Tabタブ移動 · q終了"),
    "↑↓/jk 이동 · Enter 자세히 · 스페이스 선택 · ":
        ("↑↓/jk move · Enter details · Space select · ",
         "↑↓/jk移動 · Enter詳細 · スペース選択 · "),
    "c 정리 · g 다시 분석 · Tab/숫자 탭 · q 종료":
        ("c clean · g re-analyze · Tab/number tabs · q quit",
         "c整理 · g再分析 · Tab/数字タブ · q終了"),
    "항목 없음": ("no items", "項目なし"),
    "검색": ("Search", "検索"),
    "Esc 해제": ("Esc to clear", "Escで解除"),
    "Enter 적용 · Esc 취소": ("Enter apply · Esc cancel",
                             "Enter適用 · Escキャンセル"),
    "로그": ("Log", "ログ"),
    "종료": ("Quit", "終了"),
    "Lazy Janitor를 종료할까요?": ("Quit Lazy Janitor?",
                                  "Lazy Janitorを終了しますか?"),
    "[y] 종료    [n/Esc] 취소": ("[y] Quit    [n/Esc] Cancel",
                                "[y] 終了    [n/Esc] キャンセル"),
    "[y] 실행    [n/Esc] 취소": ("[y] Run    [n/Esc] Cancel",
                                "[y] 実行    [n/Esc] キャンセル"),
    "[y] 업데이트    [n/Esc] 나중에": ("[y] Update    [n/Esc] Later",
                                     "[y] 更新    [n/Esc] 後で"),
    "[y] 강제 삭제    [n/Esc] 취소": ("[y] Force delete    [n/Esc] Cancel",
                                    "[y] 強制削除    [n/Esc] キャンセル"),
    "[Esc] 닫기": ("[Esc] Close", "[Esc] 閉じる"),
    "[아무 키] 닫기": ("[any key] Close", "[任意のキー] 閉じる"),
    "[스페이스] 선택  [A] 전체  [c] 선택한 것만 정리  ":
        ("[Space] select  [A] all  [c] clean selected only  ",
         "[スペース]選択  [A]全体  [c]選択したものだけ整理  "),
    "버전 확인": ("Version check", "バージョン確認"),
    "새 버전을 확인 중입니다...": ("Checking for a new version...",
                                 "新しいバージョンを確認中..."),
    "최신 버전입니다": ("You're on the latest version", "最新バージョンです"),
    "가 있습니다. 지금 업데이트할까요?": (" is available. Update now?",
                                        "があります。今すぐ更新しますか?"),
    "새 버전 있음": ("Update available", "新しいバージョン"),
    "지울 만한 것들을 찾고 있어요": ("Looking for things to clean up",
                                  "削除できそうなものを探しています"),
    "앱 목록 불러오는 중": ("Loading apps", "アプリ一覧を読み込み中"),
    "앱 용량과 마지막 사용일을 확인하고 있어요":
        ("Checking app sizes and last-used dates",
         "アプリ容量と最終使用日を確認しています"),
    "도커 불러오는 중": ("Loading Docker", "Dockerを読み込み中"),
    "이미지와 볼륨을 확인하고 있어요": ("Checking images and volumes",
                                     "イメージとボリュームを確認しています"),
    "캐시 불러오는 중": ("Loading cache", "キャッシュを読み込み中"),
    "캐시 폴더 용량을 재고 있어요": ("Measuring cache folders",
                                   "キャッシュフォルダの容量を計測しています"),
    "숫자 키로 다른 탭으로 갈 수 있어요":
        ("Number keys switch to another tab", "数字キーで他のタブへ移動できます"),
    "작업 중입니다": ("Working", "作業中です"),
    "잠시만 기다려주세요": ("please wait", "少々お待ちください"),
    "취소했습니다": ("Cancelled", "キャンセルしました"),
    "새로고침했습니다": ("Refreshed", "更新しました"),
    "검색 해제": ("Search cleared", "検索を解除しました"),
    "캡스록이 켜져 있습니다": ("Caps Lock is on", "Caps Lockがオンです"),
    "스페이스로 정리할 항목을 선택하세요":
        ("Select items to clean with Space", "スペースで整理する項目を選択してください"),
    "정리할 항목": ("Items to clean", "整理する項目"),
    "선택한": ("Clean", "選択した"),
    "개 항목을 정리할까요?": (" items?", "件を整理しますか?"),
    "에서 선택한": (": clean", "から選択した"),
    "개를 정리할까요?": (" items?", "件を整理しますか?"),
    "정리 중": ("Cleaning", "整理中"),
    "정리 완료 — 약": ("Done — about", "整理完了 — 約"),
    "확보 예상": ("to be reclaimed", "確保見込み"),
    "실패": ("Failed", "失敗"),
    "삭제 중": ("Deleting", "削除中"),
    "삭제할까요? 되돌릴 수 없습니다.": ("Delete? This cannot be undone.",
                                     "削除しますか? 元に戻せません。"),
    "강제 삭제할까요? 되돌릴 수 없습니다.":
        ("Force delete? This cannot be undone.",
         "強制削除しますか? 元に戻せません。"),
    "도커 항목": ("Docker items", "Docker項目"),
    "삭제할 도커 항목": ("Docker items to delete", "削除するDocker項目"),
    "도커 삭제 실패": ("Docker delete failed", "Docker削除失敗"),
    "개가 사용 중이라 삭제되지 않았습니다. 강제로 삭제할까요?":
        (" item(s) are in use. Force delete?",
         "件が使用中のため削除できませんでした。強制削除しますか?"),
    "멈춘 컨테이너도 함께 지워집니다":
        ("stopped containers will also be removed",
         "停止中のコンテナも一緒に削除されます"),
    "개를 강제 삭제합니다": (" items (force)", "件を強制削除します"),
    "도커": ("Docker", "Docker"),
    "개 삭제": (" deleted", "件削除"),
    "개 실패": (" failed", "件失敗"),
    "사용하지 않는 이미지·볼륨·빌드 캐시를 모두 지울까요? 되돌릴 수 없습니다.":
        ("Delete all unused images, volumes and build cache? This cannot be undone.",
         "未使用のイメージ・ボリューム・ビルドキャッシュをすべて削除しますか? 元に戻せません。"),
    "이름 없는 이미지와 사용하지 않는 볼륨·빌드 캐시를 지울까요? 되돌릴 수 없습니다.":
        ("Delete dangling images, unused volumes and build cache? This cannot be undone.",
         "名前なしイメージと未使用ボリューム・ビルドキャッシュを削除しますか? 元に戻せません。"),
    "도커 prune 완료": ("Docker prune done", "Docker prune完了"),
    "실행": ("Run", "実行"),
    "총": ("total", "合計"),
    "스크롤": ("scroll", "スクロール"),
    "문서": ("Documents", "ドキュメント"),
    "동영상": ("Videos", "動画"),
    "오디오": ("Audio", "オーディオ"),
    "압축파일": ("Archives", "圧縮ファイル"),
    "설치파일": ("Installers", "インストーラ"),
    "개발": ("Dev", "開発"),
    "폰트": ("Fonts", "フォント"),
    "기타": ("Other", "その他"),
    "정리 이동": ("Organized", "整理移動"),
    "휴지통 이동": ("Moved to Trash", "ゴミ箱へ移動"),
    "되돌림": ("undone", "取り消し済み"),
    "정리": ("Organize", "整理"),
    "이동": ("Move", "移動"),
    "삭제": ("Delete", "削除"),
    "언어": ("Language", "言語"),
}

LANG_FILE = Path.home() / "Library" / "Application Support" / "LazyJanitor" / "lang"


def detect_lang():
    env = os.environ.get("LAZY_JANITOR_LANG", "").lower()
    if env[:2] in ("ko", "en", "ja"):
        return env[:2]
    try:
        saved = LANG_FILE.read_text(encoding="utf-8").strip()
        if saved in ("ko", "en", "ja"):
            return saved
    except OSError:
        pass
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var, "").lower()
        if value[:2] in ("ko", "en", "ja"):
            return value[:2]
    return "ko"


LANG = detect_lang()
_SORTED_PHRASES = sorted(TRANSLATIONS, key=len, reverse=True)


def tr(text):
    if LANG == "ko" or not isinstance(text, str):
        return text
    index = 0 if LANG == "en" else 1
    for phrase in _SORTED_PHRASES:
        if phrase in text:
            text = text.replace(phrase, TRANSLATIONS[phrase][index])
    return text


def set_lang(lang):
    global LANG
    LANG = lang
    try:
        LANG_FILE.parent.mkdir(parents=True, exist_ok=True)
        LANG_FILE.write_text(lang, encoding="utf-8")
    except OSError:
        pass


def display_name(name) -> str:
    return unicodedata.normalize("NFC", str(name))


def trash_dir_default() -> Path:
    return Path.home() / ".Trash"


def categorize(path: Path) -> str:
    name = path.name.lower()
    if name.endswith((".tar.gz", ".tar.bz2", ".tar.xz")):
        return "압축파일"
    return EXT_TO_CATEGORY.get(path.suffix.lower().lstrip("."), "기타")


def path_size(path: Path) -> int:
    """파일 또는 폴더 전체 크기. 심볼릭 링크는 따라가지 않는다."""
    try:
        if path.is_symlink() or path.is_file():
            return path.lstat().st_size
    except OSError:
        return 0
    total = 0
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = [d for d in dirnames
                       if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def scan(root: Path, exclude_recent_days: int = 7, now: float = None,
         trash_installer_days: int = 30):
    """다운로드 정리 대상 목록. action은 "move" 또는 "trash"."""
    now = time.time() if now is None else now
    cutoff = now - exclude_recent_days * 86400
    trash_cutoff = now - trash_installer_days * 86400
    items = []
    if not root.is_dir():
        return items
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if entry.name.startswith(".") or entry.name == DEST_ROOT_NAME:
            continue
        if entry.is_symlink():
            continue
        is_app_bundle = entry.is_dir() and entry.suffix.lower() == ".app"
        if not entry.is_file() and not is_app_bundle:
            continue
        if entry.suffix.lower() in PARTIAL_SUFFIXES:
            continue
        try:
            stat = entry.stat()
        except OSError:
            continue
        if now - stat.st_mtime < 120:  # 다운로드 중일 수 있음
            continue
        if exclude_recent_days > 0 and stat.st_mtime > cutoff:
            continue
        category = categorize(entry)
        action = "move"
        if (category == "설치파일" and trash_installer_days > 0
                and stat.st_mtime < trash_cutoff):
            action = "trash"
        items.append({
            "path": entry,
            "category": category,
            "size": path_size(entry) if is_app_bundle else stat.st_size,
            "mtime": stat.st_mtime,
            "action": action,
        })
    return items


def unique_dest(dest_dir: Path, name: str) -> Path:
    dest = dest_dir / name
    if not dest.exists():
        return dest
    stem, suffix = Path(name).stem, Path(name).suffix
    lower = name.lower()
    for double in (".tar.gz", ".tar.bz2", ".tar.xz"):
        if lower.endswith(double):
            stem, suffix = name[: -len(double)], name[-len(double):]
            break
    n = 1
    while True:
        candidate = dest_dir / f"{stem} ({n}){suffix}"
        if not candidate.exists():
            return candidate
        n += 1


def _migrate_legacy_history(history_path: Path):
    if (history_path == HISTORY_PATH and not history_path.exists()
            and LEGACY_HISTORY_PATH.exists()):
        history_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(LEGACY_HISTORY_PATH, history_path)



# ---------------------------------------------------------------- 기록 (SQLite)

def _db_path(history_path: Path) -> Path:
    return history_path.with_suffix(".db")


def _db_connect(history_path: Path):
    history_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_db_path(history_path)))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS events ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, "
        "batch TEXT, action TEXT NOT NULL, src TEXT, dest TEXT, "
        "size INTEGER DEFAULT 0, undone INTEGER DEFAULT 0)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)")
    conn.execute("CREATE TABLE IF NOT EXISTS meta "
                 "(key TEXT PRIMARY KEY, value TEXT)")
    return conn


def _import_json_history(conn, history_path: Path):
    """기존 JSON 기록을 DB가 비어 있을 때 한 번 가져온다."""
    done = conn.execute(
        "SELECT value FROM meta WHERE key = 'json_imported'").fetchone()
    if done:
        return
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('json_imported', '1')")
    count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    if count or not history_path.exists():
        return
    try:
        history = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for entry in history:
        batch = entry.get("at", "")
        for move in entry.get("moves", []):
            dest = move.get("to", "")
            action = "휴지통으로 이동" if "/.Trash/" in dest else "정리 이동"
            conn.execute(
                "INSERT INTO events (ts, batch, action, src, dest, size) "
                "VALUES (?, ?, ?, ?, ?, 0)",
                (batch, batch, action, move.get("from", ""), dest))


def record_events(events, history_path: Path = HISTORY_PATH):
    """events: [(동작, 원본, 목적지, 크기)]를 SQLite에 기록한다."""
    if not events:
        return
    try:
        conn = _db_connect(history_path)
        _import_json_history(conn, history_path)
        ts = datetime.now().isoformat(timespec="seconds")
        conn.executemany(
            "INSERT INTO events (ts, batch, action, src, dest, size) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(ts, ts, action, str(src), str(dest), int(size or 0))
             for action, src, dest, size in events])
        conn.commit()
        conn.close()
    except sqlite3.Error:
        pass  # 기록 실패가 본 작업을 막으면 안 된다


def list_history(history_path: Path = HISTORY_PATH, limit: int = 1000):
    try:
        conn = _db_connect(history_path)
        _import_json_history(conn, history_path)
        conn.commit()
        rows = conn.execute(
            "SELECT ts, action, src, dest, size, undone FROM events "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        conn.close()
    except sqlite3.Error:
        return []
    items = []
    for ts, action, src, dest, size, undone in rows:
        try:
            epoch = datetime.fromisoformat(ts).timestamp()
        except ValueError:
            epoch = 0
        items.append({
            "name": display_name(Path(src).name if src else ""),
            "path": Path(src or ""),
            "category": action + (" (되돌림)" if undone else ""),
            "action_label": action,
            "dest": dest or "",
            "size": size or 0,
            "mtime": epoch,
            "ts": ts,
            "undone": bool(undone),
        })
    return items


def history_stats(history_path: Path = HISTORY_PATH):
    try:
        conn = _db_connect(history_path)
        _import_json_history(conn, history_path)
        conn.commit()
        rows = conn.execute(
            "SELECT action, COUNT(*), COALESCE(SUM(size), 0) FROM events "
            "GROUP BY action").fetchall()
        conn.close()
    except sqlite3.Error:
        return {}
    return {action: (count, total) for action, count, total in rows}


def record_history(moves, root_label: str, history_path: Path = HISTORY_PATH):
    if not moves:
        return
    _migrate_legacy_history(history_path)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    history = []
    if history_path.exists():
        try:
            history = json.loads(history_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            history = []
    record_events(
        [("휴지통으로 이동" if "/.Trash/" in m["to"]
          or root_label == "휴지통으로 이동" else "정리 이동",
          m["from"], m["to"],
          path_size(Path(m["to"])) if Path(m["to"]).exists() else 0)
         for m in moves],
        history_path)
    history.append({
        "at": datetime.now().isoformat(timespec="seconds"),
        "root": root_label,
        "moves": moves,
    })
    history_path.write_text(
        json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")


def move_items(pairs, root_label: str, history_path: Path = HISTORY_PATH):
    """pairs: [(원본 Path, 목적지 폴더 Path)]. (이동 목록, 실패 목록) 반환."""
    moved, failed = [], []
    for src, dest_dir in pairs:
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = unique_dest(dest_dir, src.name)
            shutil.move(str(src), str(dest))
            moved.append({"from": str(src), "to": str(dest)})
        except OSError as exc:
            failed.append({"path": str(src), "error": str(exc)})
    record_history(moved, root_label, history_path)
    return moved, failed


def apply_plan(root: Path, items, history_path: Path = HISTORY_PATH,
               trash_dir: Path = None):
    trash_dir = trash_dir_default() if trash_dir is None else trash_dir
    pairs = [
        (item["path"],
         trash_dir if item.get("action") == "trash"
         else root / DEST_ROOT_NAME / item["category"])
        for item in items
    ]
    return move_items(pairs, str(root), history_path)




def admin_remove(paths, permanent, trash_dir):
    """권한이 없어 실패한 경로를 관리자 암호 입력 후 지운다/옮긴다.

    성공하면 True. macOS에서만 동작한다.
    """
    if sys.platform != "darwin" or not paths:
        return False
    import shlex
    cmds = []
    for path in paths:
        q = shlex.quote(str(path))
        if permanent:
            cmds.append(f"rm -rf {q}")
        else:
            cmds.append(f"mv {q} {shlex.quote(str(trash_dir))}/")
    script = " && ".join(cmds)
    apple = script.replace("\\", "\\\\").replace('"', '\\"')
    result = subprocess.run(
        ["osascript", "-e",
         f'do shell script "{apple}" with administrator privileges'],
        capture_output=True, text=True)
    return result.returncode == 0


def delete_permanently(targets, history_path: Path = HISTORY_PATH):
    """targets: [(경로, 크기)]를 휴지통 없이 바로 삭제한다.

    (삭제 수, 실패 목록) 반환. SQLite에 영구 삭제로 기록한다.
    """
    deleted, failed = 0, []
    for path, size in targets:
        path = Path(path)
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
            deleted += 1
            record_events([("영구 삭제", str(path), "", size)],
                          history_path)
        except OSError as exc:
            failed.append({"path": str(path), "error": str(exc)})
    return deleted, failed


def move_to_trash(paths, history_path: Path = HISTORY_PATH,
                  trash_dir: Path = None):
    trash_dir = trash_dir_default() if trash_dir is None else trash_dir
    return move_items([(Path(p), trash_dir) for p in paths],
                      "휴지통으로 이동", history_path)


def undo_last(history_path: Path = HISTORY_PATH):
    """마지막 이동을 되돌린다. (되돌린 수, 실패 목록) 반환."""
    _migrate_legacy_history(history_path)
    if not history_path.exists():
        return 0, []
    try:
        history = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0, []
    if not history:
        return 0, []
    last = history.pop()
    restored, failed = 0, []
    for move in reversed(last["moves"]):
        src, dest = Path(move["to"]), Path(move["from"])
        try:
            if not src.exists():
                raise OSError("파일이 없습니다(휴지통을 비웠을 수 있음)")
            dest.parent.mkdir(parents=True, exist_ok=True)
            target = unique_dest(dest.parent, dest.name) if dest.exists() else dest
            shutil.move(str(src), str(target))
            restored += 1
        except OSError as exc:
            failed.append({"path": str(src), "error": str(exc)})
    history_path.write_text(
        json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        conn = _db_connect(history_path)
        conn.execute(
            "UPDATE events SET undone = 1 WHERE batch = "
            "(SELECT batch FROM events WHERE undone = 0 "
            "AND action != '영구 삭제' ORDER BY id DESC LIMIT 1)")
        conn.commit()
        conn.close()
    except sqlite3.Error:
        pass
    return restored, failed


# ---------------------------------------------------------------- 휴지통

def list_trash(trash_dir: Path = None):
    trash_dir = trash_dir_default() if trash_dir is None else trash_dir
    items = []
    if not trash_dir.is_dir():
        return items
    for entry in trash_dir.iterdir():
        if entry.name.startswith("."):
            continue
        try:
            mtime = entry.lstat().st_mtime
        except OSError:
            continue
        items.append({"path": entry, "size": path_size(entry), "mtime": mtime})
    return sorted(items, key=lambda i: i["size"], reverse=True)


def empty_trash(trash_dir: Path = None, older_than_days: int = None,
                now: float = None, history_path: Path = HISTORY_PATH):
    """휴지통을 영구 삭제한다. (삭제 수, 확보 용량, 실패 목록) 반환."""
    trash_dir = trash_dir_default() if trash_dir is None else trash_dir
    now = time.time() if now is None else now
    cutoff = None if older_than_days is None else now - older_than_days * 86400
    deleted, freed, failed = 0, 0, []
    try:
        trash_items = list_trash(trash_dir)
    except PermissionError:
        return 0, 0, [str(trash_dir)]
    for item in trash_items:
        if cutoff is not None and item["mtime"] >= cutoff:
            continue
        path = item["path"]
        # 휴지통 바로 아래 항목만 삭제한다
        if path.parent.resolve() != trash_dir.resolve():
            continue
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
            deleted += 1
            freed += item["size"]
            record_events([("영구 삭제", str(path), "", item["size"])],
                          history_path)
        except OSError as exc:
            failed.append({"path": str(path), "error": str(exc)})
    return deleted, freed, failed


# ---------------------------------------------------------------- 앱

def list_apps(app_dirs=None):
    """설치된 앱 목록을 크기순으로 돌려준다."""
    apps = []
    for base in (APP_DIRS if app_dirs is None else app_dirs):
        if not base.is_dir():
            continue
        for entry in base.iterdir():
            if entry.suffix.lower() != ".app" or entry.is_symlink():
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            apps.append({
                "name": display_name(entry.stem),
                "path": entry,
                "size": 0,
                "mtime": mtime,
                "location": str(base),
            })
    if apps:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            sizes = pool.map(path_size, [a["path"] for a in apps])
            for a, size in zip(apps, sizes):
                a["size"] = size
    last_used = app_last_used([a["path"] for a in apps])
    for a in apps:
        a["last_used"] = last_used.get(str(a["path"]))
    return sorted(apps, key=lambda a: a["size"], reverse=True)




def _parse_docker_size(text) -> int:
    m = re.match(r"([0-9.]+)\s*([KMGT]?B)", str(text or ""), re.I)
    if not m:
        return 0
    mult = {"B": 1, "KB": 1000, "MB": 1000 ** 2,
            "GB": 1000 ** 3, "TB": 1000 ** 4}
    return int(float(m.group(1)) * mult.get(m.group(2).upper(), 1))


def list_docker():
    """도커 이미지·볼륨 목록. (목록, 오류 메시지) 반환."""
    items = []
    try:
        result = subprocess.run(
            ["docker", "images", "--format", "{{json .}}"],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return [], "docker 명령을 찾을 수 없습니다"
    if result.returncode != 0:
        err = (result.stderr or "").strip().splitlines()
        return [], (err[-1] if err else "도커에 연결할 수 없습니다")
    for line in result.stdout.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        name = f"{d.get('Repository', '')}:{d.get('Tag', '')}"
        items.append({
            "name": name, "category": "이미지",
            "size": _parse_docker_size(d.get("Size")),
            "mtime": 0, "detail": d.get("CreatedSince", ""),
            "docker_id": d.get("ID", ""), "kind": "image",
        })
    # 볼륨 크기는 system df -v에서 가져온다
    sizes = {}
    try:
        df = subprocess.run(
            ["docker", "system", "df", "-v", "--format", "{{json .}}"],
            capture_output=True, text=True, timeout=30)
        if df.returncode == 0:
            data = json.loads(df.stdout)
            for v in data.get("Volumes") or []:
                sizes[v.get("Name", "")] = _parse_docker_size(
                    v.get("Size"))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    try:
        vols = subprocess.run(
            ["docker", "volume", "ls", "--format", "{{json .}}"],
            capture_output=True, text=True, timeout=15)
        for line in vols.stdout.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            name = d.get("Name", "")
            items.append({
                "name": name, "category": "볼륨",
                "size": sizes.get(name, 0), "mtime": 0,
                "detail": d.get("Driver", ""),
                "docker_id": name, "kind": "volume",
            })
    except (OSError, subprocess.TimeoutExpired):
        pass
    return sorted(items, key=lambda i: -i["size"]), None


def delete_docker(items, force=False):
    """(삭제 수, 실패 [(이름, 오류)]) 반환."""
    done, failed = 0, []
    for item in items:
        if item["kind"] == "image":
            cmd = ["docker", "rmi"] + (["-f"] if force else []) \
                + [item["docker_id"]]
        else:
            cmd = ["docker", "volume", "rm"] \
                + (["-f"] if force else []) + [item["docker_id"]]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True,
                                    timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            failed.append((item["name"], str(exc)))
            continue
        if result.returncode == 0:
            done += 1
        else:
            err = (result.stderr or result.stdout or "").strip()
            failed.append((item["name"], err.splitlines()[-1]
                           if err else "실패"))
    return done, failed



CACHE_DIRS = [Path.home() / "Library" / "Caches",
              Path.home() / ".cache"]


def list_caches(cache_dirs=None):
    """캐시 폴더 바로 아래 항목들을 크기순으로 돌려준다."""
    items = []
    for base in (CACHE_DIRS if cache_dirs is None else cache_dirs):
        if not base.is_dir():
            continue
        try:
            entries = list(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            items.append({
                "name": display_name(entry.name),
                "path": entry, "size": 0, "mtime": mtime,
                "category": "캐시",
                "location": str(base).replace(str(Path.home()), "~"),
            })
    if items:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            sizes = pool.map(path_size, [i["path"] for i in items])
            for item, size in zip(items, sizes):
                item["size"] = size
    return sorted(items, key=lambda i: -i["size"])



def analyze_cleanup(root, trash_dir):
    """지울 만한 후보를 찾는다. 각 후보는 실행 종류(kind)를 가진다."""
    candidates = []
    now = time.time()
    # 휴지통 30일 지난 것
    try:
        old_trash = [i for i in list_trash(trash_dir)
                     if now - i["mtime"] >= 30 * 86400]
    except Exception:
        old_trash = []
    if old_trash:
        candidates.append({
            "name": "휴지통 30일 지난 항목", "kind": "trash_old",
            "size": sum(i["size"] for i in old_trash),
            "detail": f"{len(old_trash)}개 영구 삭제", "paths": [],
            "items": [(display_name(i["path"].name), i["size"],
                       datetime.fromtimestamp(i["mtime"])
                       .strftime("%Y-%m-%d"), str(i["path"]))
                      for i in old_trash]})
    # 다운로드 오래된 설치파일
    try:
        installers = [i for i in scan(root, exclude_recent_days=0)
                      if i["action"] == "trash"]
    except Exception:
        installers = []
    if installers:
        candidates.append({
            "name": "다운로드 오래된 설치파일", "kind": "old_installers",
            "size": sum(i["size"] for i in installers),
            "detail": f"{len(installers)}개 휴지통으로",
            "paths": [str(i["path"]) for i in installers],
            "items": [(display_name(i["path"].name), i["size"],
                       datetime.fromtimestamp(i["mtime"])
                       .strftime("%Y-%m-%d"), str(i["path"]))
                      for i in installers]})
    # 개발 캐시
    home = Path.home()
    dev_cache_paths = [
        home / ".npm" / "_cacache", home / ".gradle" / "caches",
        home / ".cache" / "pip", home / "Library" / "Caches" / "Homebrew",
        home / ".cargo" / "registry" / "cache",
        home / ".pnpm-store", home / "Library" / "pnpm" / "store",
        home / ".bun" / "install" / "cache",
        home / "Library" / "Caches" / "go-build",
        home / ".composer" / "cache", home / ".pub-cache",
        home / ".yarn" / "cache", home / ".cache" / "yarn",
    ]
    dev_caches = []
    for path in dev_cache_paths:
        if path.is_dir():
            size = path_size(path)
            if size >= 50_000_000:
                dev_caches.append((path, size))
    if dev_caches:
        names = ", ".join(
            str(pth).replace(str(home), "~") for pth, _ in dev_caches[:3])
        candidates.append({
            "name": "개발 캐시", "kind": "cache_paths",
            "size": sum(s for _, s in dev_caches),
            "detail": f"{len(dev_caches)}곳 ({names}"
                      + (" 등)" if len(dev_caches) > 3 else ")"),
            "paths": [str(pth) for pth, _ in dev_caches],
            "items": [(str(pth).replace(str(home), "~"), s, "",
                       str(pth))
                      for pth, s in sorted(dev_caches,
                                           key=lambda x: -x[1])]})
    # Maven 로컬 저장소 (다시 받아야 해서 기본 선택 안 함)
    m2 = home / ".m2" / "repository"
    if m2.is_dir():
        size = path_size(m2)
        if size >= 50_000_000:
            candidates.append({
                "name": "Maven 로컬 저장소", "kind": "cache_paths",
                "size": size, "detail": "~/.m2/repository (다시 받음)",
                "paths": [str(m2)], "preselect": False,
                "items": [("~/.m2/repository", size, "다시 받음",
                           str(m2))]})
    dev_path_set = {str(pth) for pth, _ in dev_caches}
    # 큰 캐시 (200MB 이상, 개발 캐시와 겹치는 건 제외)
    big_caches = [i for i in list_caches()
                  if i["size"] >= 200_000_000
                  and str(i["path"]) not in dev_path_set]
    if big_caches:
        candidates.append({
            "name": "큰 캐시 폴더", "kind": "cache_paths",
            "size": sum(i["size"] for i in big_caches),
            "detail": f"{len(big_caches)}개 영구 삭제",
            "paths": [str(i["path"]) for i in big_caches],
            "items": [(i["name"], i["size"], i["location"],
                       str(i["path"])) for i in big_caches]})
    # Xcode DerivedData
    derived = (Path.home() / "Library" / "Developer" / "Xcode"
               / "DerivedData")
    if derived.is_dir():
        size = path_size(derived)
        if size > 0:
            candidates.append({
                "name": "Xcode DerivedData", "kind": "cache_paths",
                "size": size, "detail": "빌드 캐시 영구 삭제",
                "paths": [str(derived)],
                "items": [("~/Library/Developer/Xcode/DerivedData",
                           size, "", str(derived))]})
    # 도커 prune 가능 용량
    try:
        df = subprocess.run(
            ["docker", "system", "df", "--format", "{{json .}}"],
            capture_output=True, text=True, timeout=15)
        reclaim = 0
        docker_items = []
        if df.returncode == 0:
            for line in df.stdout.splitlines():
                d = json.loads(line)
                size = _parse_docker_size(
                    str(d.get("Reclaimable", "")).split(" ")[0])
                reclaim += size
                if size > 0:
                    docker_items.append(
                        (str(d.get("Type", "")), size,
                         str(d.get("Reclaimable", "")),
                         str(d.get("Type", ""))))
        if reclaim > 0:
            candidates.append({
                "name": "도커 prune", "kind": "docker_prune",
                "size": reclaim,
                "detail": "이름 없는 이미지·안 쓰는 볼륨·빌드 캐시",
                "paths": [], "items": docker_items})
    except Exception:
        pass
    # 오래 안 쓴 앱 (안내용)
    try:
        unused = [a for a in list_apps()
                  if a.get("last_used")
                  and now - a["last_used"] >= 180 * 86400]
    except Exception:
        unused = []
    if unused:
        candidates.append({
            "name": "180일 넘게 안 쓴 앱", "kind": "unused_apps",
            "size": sum(a["size"] for a in unused),
            "detail": f"{len(unused)}개 — 앱 탭에서 확인",
            "paths": [],
            "items": [(a["name"], a["size"],
                       datetime.fromtimestamp(a["last_used"])
                       .strftime("%Y-%m-%d"), "") for a in unused]})
    return sorted(candidates, key=lambda c: -c["size"])


def app_bundle_id(app_path: Path):
    plist = app_path / "Contents" / "Info.plist"
    try:
        with open(plist, "rb") as fh:
            return plistlib.load(fh).get("CFBundleIdentifier")
    except Exception:
        return None


# 앱 삭제 시 함께 치우는 사용자 라이브러리 위치
LEFTOVER_DIRS = [
    "Application Support", "Caches", "Preferences", "Containers",
    "Group Containers", "Saved Application State", "LaunchAgents",
    "Logs", "WebKit", "HTTPStorages", "Cookies",
]


def find_app_leftovers(app_path: Path, home: Path = None):
    """앱 관련 파일(설정·캐시·컨테이너 등)을 찾아 [(경로, 크기)]로 돌려준다.

    번들 ID나 앱 이름과 정확히 맞거나 그걸로 시작하는 항목만 고른다.
    """
    home = Path.home() if home is None else home
    bundle_id = app_bundle_id(app_path)
    names = {display_name(app_path.stem)}
    if bundle_id:
        names.add(bundle_id)
    found = []
    for sub in LEFTOVER_DIRS:
        base = home / "Library" / sub
        if not base.is_dir():
            continue
        try:
            entries = list(base.iterdir())
        except PermissionError:
            continue
        for entry in entries:
            entry_name = display_name(entry.name)
            stem = entry_name
            for suffix in (".plist", ".savedState", ".binarycookies"):
                if stem.endswith(suffix):
                    stem = stem[: -len(suffix)]
            if any(stem == n or stem.startswith(n + ".")
                   or stem.startswith(n + "-") or entry_name == n
                   for n in names):
                found.append((entry, path_size(entry)))
    return sorted(found, key=lambda x: -x[1])


def detect_brew_cask(app_path: Path, caskroom: Path = None):
    """Homebrew cask로 설치된 앱이면 토큰을 돌려준다."""
    roots = ([caskroom] if caskroom else
             [Path("/opt/homebrew/Caskroom"),
              Path("/usr/local/Caskroom")])
    for root in roots:
        if not root.is_dir():
            continue
        try:
            tokens = list(root.iterdir())
        except PermissionError:
            continue
        for token_dir in tokens:
            try:
                for version_dir in token_dir.iterdir():
                    if (version_dir / app_path.name).exists():
                        return token_dir.name
            except (PermissionError, NotADirectoryError):
                continue
    return None



def app_last_used(paths):
    """Spotlight 메타데이터(kMDItemLastUsedDate)로 마지막 사용 시각을 읽는다.

    {경로 문자열: epoch} 반환. 기록이 없으면 키가 없다.
    """
    result = {}
    if not paths or not shutil.which("mdls"):
        return result
    try:
        proc = subprocess.run(
            ["mdls", "-name", "kMDItemLastUsedDate",
             "-name", "kMDItemPath", *[str(p) for p in paths]],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return result
    current_path = None
    for line in proc.stdout.splitlines():
        if line.startswith("kMDItemPath"):
            current_path = line.split("=", 1)[1].strip().strip('"')
        elif line.startswith("kMDItemLastUsedDate") and current_path:
            value = line.split("=", 1)[1].strip()
            if value and value != "(null)":
                try:
                    moment = datetime.strptime(
                        value, "%Y-%m-%d %H:%M:%S %z")
                    result[current_path] = moment.timestamp()
                except ValueError:
                    pass
            current_path = None
    return result


def dir_total_size(path) -> int:
    """폴더 안 모든 파일 크기의 합. 읽을 수 없는 건 건너뛴다."""
    total = 0
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = [d for d in dirnames
                       if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    return total



_cg_flags_state = None


def caps_lock_on() -> bool:
    """macOS 캡스록 상태. 터미널 입력만으로는 Shift와 구분이 안 돼
    CoreGraphics의 현재 플래그를 직접 읽는다."""
    global _cg_flags_state
    if sys.platform != "darwin":
        return False
    try:
        if _cg_flags_state is None:
            import ctypes
            cg = ctypes.CDLL(
                "/System/Library/Frameworks/CoreGraphics.framework/"
                "CoreGraphics")
            cg.CGEventSourceFlagsState.restype = ctypes.c_uint64
            cg.CGEventSourceFlagsState.argtypes = [ctypes.c_int]
            _cg_flags_state = cg.CGEventSourceFlagsState
        # 1 = kCGEventSourceStateHIDSystemState,
        # 0x10000 = kCGEventFlagMaskAlphaShift (캡스록)
        return bool(_cg_flags_state(1) & 0x10000)
    except Exception:
        return False


def human_size(size: int) -> str:
    size = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


# ---------------------------------------------------------------- 웹 UI
# 맥 기본 파이썬의 tkinter가 최신 macOS에서 조용히 죽는 경우가 있어,
# 로컬 서버를 띄우고 브라우저에서 여는 방식으로 화면을 제공한다.

HTML_PAGE = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lazy Janitor</title>
<style>
  body { font-family: -apple-system, "Apple SD Gothic Neo", sans-serif;
         margin: 0; background: #f5f5f7; color: #1d1d1f; }
  header { padding: 20px 28px 0; display: flex; justify-content: space-between;
           align-items: center; }
  h1 { font-size: 22px; margin: 0; }
  main { padding: 16px 28px 28px; }
  .tabs { display: flex; gap: 8px; margin-bottom: 14px; }
  .tabs button { border: 1px solid #d2d2d7; background: #fff; border-radius: 999px;
                 padding: 7px 16px; font-size: 14px; cursor: pointer; }
  .tabs button.active { background: #0071e3; color: #fff; border-color: #0071e3; }
  .card { background: #fff; border-radius: 14px; padding: 18px 20px;
          box-shadow: 0 1px 4px rgba(0,0,0,.06); }
  .summary { font-size: 14px; color: #424245; margin-bottom: 10px; }
  .note { font-size: 12.5px; color: #86868b; margin-top: 4px; }
  .options { display: flex; flex-wrap: wrap; gap: 14px; font-size: 14px;
             margin: 10px 0; }
  table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
  th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid #eee; }
  th { color: #86868b; font-weight: 600; }
  td.num, th.num { text-align: right; white-space: nowrap; }
  .scroll { max-height: 46vh; overflow: auto; }
  .actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 14px;
             align-items: center; }
  .status { margin-right: auto; font-size: 13.5px; color: #424245; }
  button.act { border: 1px solid #d2d2d7; background: #fff; border-radius: 8px;
               padding: 8px 14px; font-size: 14px; cursor: pointer; }
  button.primary { background: #0071e3; color: #fff; border-color: #0071e3; }
  button.danger { color: #d70015; }
  button:disabled { opacity: .45; cursor: default; }
  .trash-tag { color: #d70015; font-weight: 600; }
  .hidden { display: none; }
</style></head><body>
<header><h1>Lazy Janitor</h1>
<button class="act" onclick="quitApp()">앱 종료</button></header>
<main>
  <div class="tabs">
    <button id="tab-downloads" class="active" onclick="showTab('downloads')">다운로드 정리</button>
    <button id="tab-trash" onclick="showTab('trash')">휴지통 관리</button>
    <button id="tab-apps" onclick="showTab('apps')">앱 정리</button>
  </div>

  <section id="pane-downloads" class="card">
    <div class="summary" id="dl-summary">불러오는 중...</div>
    <div class="options">
      <label><input type="checkbox" id="dl-recent" checked onchange="loadDownloads()"> 최근 7일 파일 제외</label>
      <label><input type="checkbox" id="dl-trash-installers" checked onchange="loadDownloads()"> 30일 지난 설치파일은 휴지통으로</label>
    </div>
    <div class="options" id="dl-categories"></div>
    <div class="scroll"><table><thead><tr>
      <th>파일</th><th>종류</th><th class="num">크기</th><th>수정일</th><th>이동 위치</th>
    </tr></thead><tbody id="dl-rows"></tbody></table></div>
    <div class="actions">
      <span class="status" id="dl-status"></span>
      <button class="act" onclick="undo('dl-status', loadDownloads)">마지막 이동 되돌리기</button>
      <button class="act" onclick="loadDownloads()">새로고침</button>
      <button class="act primary" id="dl-apply" onclick="applyDownloads()">정리 실행</button>
    </div>
  </section>

  <section id="pane-trash" class="card hidden">
    <div class="summary" id="trash-summary">불러오는 중...</div>
    <div class="note">날짜는 휴지통에 넣은 날이 아니라 파일 수정일 기준입니다.</div>
    <div class="scroll"><table><thead><tr>
      <th>이름</th><th class="num">크기</th><th>수정일</th><th class="num">지난 기간</th>
    </tr></thead><tbody id="trash-rows"></tbody></table></div>
    <div class="actions">
      <span class="status" id="trash-status"></span>
      <button class="act" onclick="loadTrash()">새로고침</button>
      <button class="act danger" onclick="emptyTrash(30)">30일 지난 것만 비우기</button>
      <button class="act danger" onclick="emptyTrash(null)">휴지통 전체 비우기</button>
    </div>
  </section>

  <section id="pane-apps" class="card hidden">
    <div class="summary" id="apps-summary">불러오는 중...</div>
    <div class="note">앱을 휴지통으로 보내도 설정 파일은 남습니다. 휴지통을 비우기 전에는 되돌릴 수 있습니다.</div>
    <div class="scroll"><table><thead><tr>
      <th></th><th>앱</th><th class="num">크기</th><th>수정일</th><th>위치</th>
    </tr></thead><tbody id="apps-rows"></tbody></table></div>
    <div class="actions">
      <span class="status" id="apps-status"></span>
      <button class="act" onclick="undo('apps-status', loadApps)">마지막 이동 되돌리기</button>
      <button class="act" onclick="loadApps()">새로고침</button>
      <button class="act primary" onclick="trashApps()">선택한 앱 휴지통으로</button>
    </div>
  </section>
</main>
<script>
const token = new URLSearchParams(location.search).get("token") || "";
let dlItems = [], trashItems = [], appItems = [];
const loaded = { trash: false, apps: false };

async function api(path, body) {
  const res = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: { "X-Token": token, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}
const esc = s => s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

function showTab(name) {
  for (const t of ["downloads", "trash", "apps"]) {
    document.getElementById("pane-" + t).classList.toggle("hidden", t !== name);
    document.getElementById("tab-" + t).classList.toggle("active", t === name);
  }
  if (name === "trash" && !loaded.trash) loadTrash();
  if (name === "apps" && !loaded.apps) loadApps();
}

async function loadDownloads() {
  const recent = document.getElementById("dl-recent").checked ? 1 : 0;
  const trashInst = document.getElementById("dl-trash-installers").checked ? 1 : 0;
  const data = await api(`/api/downloads?recent=${recent}&trash_installers=${trashInst}`);
  dlItems = data.items;
  const counts = {};
  for (const i of dlItems) counts[i.category] = (counts[i.category] || 0) + 1;
  document.getElementById("dl-categories").innerHTML =
    Object.keys(counts).sort().map(c =>
      `<label><input type="checkbox" class="dl-cat" value="${esc(c)}" checked onchange="renderDownloads()"> ${esc(c)} ${counts[c]}</label>`
    ).join("");
  document.getElementById("dl-summary").dataset.root = data.root;
  renderDownloads();
}
function dlSelected() {
  const cats = new Set([...document.querySelectorAll(".dl-cat:checked")].map(e => e.value));
  return dlItems.filter(i => cats.has(i.category));
}
function renderDownloads() {
  const items = dlSelected();
  document.getElementById("dl-rows").innerHTML = items.map(i => `<tr>
    <td>${esc(i.name)}</td><td>${esc(i.category)}</td>
    <td class="num">${i.size_label}</td><td>${i.modified}</td>
    <td>${i.action === "trash" ? '<span class="trash-tag">휴지통</span>' : esc(i.dest)}</td></tr>`).join("");
  const trashCount = items.filter(i => i.action === "trash").length;
  const root = document.getElementById("dl-summary").dataset.root || "";
  document.getElementById("dl-summary").textContent =
    `${root} · 정리 대상 ${items.length}개` +
    (trashCount ? ` · 휴지통행 ${trashCount}개` : "");
  document.getElementById("dl-apply").disabled = items.length === 0;
}
async function applyDownloads() {
  const items = dlSelected();
  if (!items.length) return;
  const trashCount = items.filter(i => i.action === "trash").length;
  let msg = `파일 ${items.length}개를 종류별 폴더로 옮길까요?`;
  if (trashCount) msg += `\\n이 중 오래된 설치파일 ${trashCount}개는 휴지통으로 갑니다.`;
  msg += "\\n되돌리기로 원래대로 돌릴 수 있습니다.";
  if (!confirm(msg)) return;
  const cats = [...document.querySelectorAll(".dl-cat:checked")].map(e => e.value);
  const r = await api("/api/downloads/apply", {
    categories: cats,
    recent: document.getElementById("dl-recent").checked,
    trash_installers: document.getElementById("dl-trash-installers").checked,
  });
  document.getElementById("dl-status").textContent =
    `${r.moved}개 정리 완료` + (r.failed ? `, ${r.failed}개 실패` : "");
  loadDownloads();
}

async function loadTrash() {
  loaded.trash = true;
  const data = await api("/api/trash");
  trashItems = data.items;
  document.getElementById("trash-rows").innerHTML = trashItems.map(i => `<tr>
    <td>${esc(i.name)}</td><td class="num">${i.size_label}</td>
    <td>${i.modified}</td><td class="num">${i.age_days}일</td></tr>`).join("");
  document.getElementById("trash-summary").textContent =
    `휴지통 ${data.count}개 · ${data.total_label} · 30일 지난 것 ${data.old_count}개 (${data.old_label})`;
}
async function emptyTrash(days) {
  const targets = days === null ? trashItems : trashItems.filter(i => i.age_days >= days);
  if (!targets.length) {
    document.getElementById("trash-status").textContent = "비울 항목이 없습니다";
    return;
  }
  const label = days === null ? "휴지통 전체" : `수정일 ${days}일 지난 항목`;
  if (!confirm(`${label} ${targets.length}개를 영구 삭제할까요?\\n되돌릴 수 없습니다.`)) return;
  const r = await api("/api/trash/empty", { older_than_days: days });
  document.getElementById("trash-status").textContent =
    `${r.deleted}개 삭제, ${r.freed_label} 확보` + (r.failed ? `, ${r.failed}개 실패` : "");
  loadTrash();
}

async function loadApps() {
  loaded.apps = true;
  document.getElementById("apps-summary").textContent = "앱 크기 계산 중...";
  const data = await api("/api/apps");
  appItems = data.items;
  document.getElementById("apps-rows").innerHTML = appItems.map((a, idx) => `<tr>
    <td><input type="checkbox" class="app-check" value="${idx}"></td>
    <td>${esc(a.name)}</td><td class="num">${a.size_label}</td>
    <td>${a.modified}</td><td>${esc(a.location)}</td></tr>`).join("");
  document.getElementById("apps-summary").textContent =
    `앱 ${data.count}개 · ${data.total_label} (크기순)`;
}
async function trashApps() {
  const selected = [...document.querySelectorAll(".app-check:checked")]
    .map(e => appItems[Number(e.value)]);
  if (!selected.length) {
    document.getElementById("apps-status").textContent = "앱을 먼저 선택하세요";
    return;
  }
  const names = selected.slice(0, 10).map(a => `· ${a.name} (${a.size_label})`).join("\\n");
  if (!confirm(`아래 앱 ${selected.length}개를 휴지통으로 보낼까요?\\n${names}\\n휴지통을 비우기 전에는 되돌릴 수 있습니다.`)) return;
  const r = await api("/api/apps/trash", { paths: selected.map(a => a.path) });
  document.getElementById("apps-status").textContent =
    `${r.moved}개 휴지통으로 이동` + (r.failed ? `, ${r.failed}개 실패(권한이 필요할 수 있음)` : "");
  loadApps();
}

async function undo(statusId, refresh) {
  const r = await api("/api/undo", {});
  document.getElementById(statusId).textContent =
    (r.restored === 0 && !r.failed) ? "되돌릴 이동이 없습니다"
    : `${r.restored}개 되돌림` + (r.failed ? `, ${r.failed}개 실패` : "");
  refresh();
}
async function quitApp() {
  await api("/api/quit", {});
  document.body.innerHTML = "<main><div class='card'>앱을 종료했습니다. 이 탭을 닫아도 됩니다.</div></main>";
}
loadDownloads();
</script></body></html>
"""


def _item_json(item):
    return {
        "name": display_name(item["path"].name),
        "category": item.get("category", ""),
        "size": item["size"],
        "size_label": human_size(item["size"]),
        "modified": datetime.fromtimestamp(item["mtime"]).strftime("%Y-%m-%d"),
        "action": item.get("action", "move"),
        "dest": f"{DEST_ROOT_NAME}/{item.get('category', '')}/",
    }


def make_handler(root, trash_dir, app_dirs, history_path, token, server_ref):
    import urllib.parse
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send_json(self, payload, status=200):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self, query):
            return (self.headers.get("X-Token") == token
                    or query.get("token", [""])[0] == token)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/":
                if not self._authorized(query):
                    self.send_error(403)
                    return
                body = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if not self._authorized(query):
                self._send_json({"error": "unauthorized"}, 403)
                return
            if parsed.path == "/api/downloads":
                recent = query.get("recent", ["1"])[0] == "1"
                trash_inst = query.get("trash_installers", ["1"])[0] == "1"
                items = scan(root, exclude_recent_days=7 if recent else 0,
                             trash_installer_days=30 if trash_inst else 0)
                self._send_json({"root": str(root),
                                 "items": [_item_json(i) for i in items]})
            elif parsed.path == "/api/trash":
                items = list_trash(trash_dir)
                now = time.time()
                old = [i for i in items if now - i["mtime"] >= 30 * 86400]
                self._send_json({
                    "count": len(items),
                    "total_label": human_size(sum(i["size"] for i in items)),
                    "old_count": len(old),
                    "old_label": human_size(sum(i["size"] for i in old)),
                    "items": [{
                        "name": display_name(i["path"].name),
                        "size_label": human_size(i["size"]),
                        "modified": datetime.fromtimestamp(
                            i["mtime"]).strftime("%Y-%m-%d"),
                        "age_days": int((now - i["mtime"]) // 86400),
                    } for i in items],
                })
            elif parsed.path == "/api/apps":
                apps = list_apps(app_dirs)
                self._send_json({
                    "count": len(apps),
                    "total_label": human_size(sum(a["size"] for a in apps)),
                    "items": [{
                        "name": a["name"],
                        "path": str(a["path"]),
                        "size_label": human_size(a["size"]),
                        "modified": datetime.fromtimestamp(
                            a["mtime"]).strftime("%Y-%m-%d"),
                        "location": a["location"],
                    } for a in apps],
                })
            else:
                self._send_json({"error": "not found"}, 404)

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            if not self._authorized(query):
                self._send_json({"error": "unauthorized"}, 403)
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                payload = {}
            if parsed.path == "/api/downloads/apply":
                items = scan(
                    root,
                    exclude_recent_days=7 if payload.get("recent", True) else 0,
                    trash_installer_days=(
                        30 if payload.get("trash_installers", True) else 0))
                categories = set(payload.get("categories") or [])
                items = [i for i in items if i["category"] in categories]
                moved, failed = apply_plan(root, items,
                                           history_path=history_path,
                                           trash_dir=trash_dir)
                self._send_json({"moved": len(moved), "failed": len(failed)})
            elif parsed.path == "/api/trash/empty":
                deleted, freed, failed = empty_trash(
                    trash_dir,
                    older_than_days=payload.get("older_than_days"))
                self._send_json({"deleted": deleted,
                                 "freed_label": human_size(freed),
                                 "failed": len(failed)})
            elif parsed.path == "/api/apps/trash":
                allowed_bases = [base.resolve() for base in app_dirs]
                paths = []
                for raw in payload.get("paths") or []:
                    candidate = Path(raw)
                    if (candidate.suffix.lower() == ".app"
                            and candidate.parent.resolve() in allowed_bases):
                        paths.append(candidate)
                moved, failed = move_to_trash(paths,
                                              history_path=history_path,
                                              trash_dir=trash_dir)
                self._send_json({"moved": len(moved), "failed": len(failed)})
            elif parsed.path == "/api/undo":
                restored, failed = undo_last(history_path=history_path)
                self._send_json({"restored": restored, "failed": len(failed)})
            elif parsed.path == "/api/quit":
                self._send_json({"ok": True})
                import threading
                threading.Thread(target=server_ref[0].shutdown,
                                 daemon=True).start()
            else:
                self._send_json({"error": "not found"}, 404)

    return Handler


def run_web(root: Path, trash_dir: Path = None, app_dirs=None,
            history_path: Path = HISTORY_PATH, open_browser: bool = True):
    import secrets
    import webbrowser
    from http.server import ThreadingHTTPServer

    trash_dir = trash_dir_default() if trash_dir is None else trash_dir
    app_dirs = APP_DIRS if app_dirs is None else app_dirs
    token = secrets.token_urlsafe(24)
    server_ref = [None]
    handler = make_handler(root, trash_dir, app_dirs, history_path, token,
                           server_ref)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server_ref[0] = server
    url = f"http://127.0.0.1:{server.server_address[1]}/?token={token}"
    print(f"Lazy Janitor: {url}", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return server



# ---------------------------------------------------------------- TUI

def _display_width(text: str) -> int:
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1
               for ch in text)


def _pad(text: str, width: int) -> str:
    text = str(text)
    while _display_width(text) > width:
        text = text[:-1]
    return text + " " * (width - _display_width(text))


def _cell(text, width: int, align: str = "left") -> str:
    text = display_name(text)
    if _display_width(text) > width:
        while text and _display_width(text) > width - 1:
            text = text[:-1]
        text += "…"
    gap = width - _display_width(text)
    return (" " * gap + text) if align == "right" else (text + " " * gap)


def _table_row(cells) -> str:
    """cells: [(텍스트, 너비, 정렬)] — 열 사이 두 칸."""
    return "  ".join(_cell(text, w, a) for text, w, a in cells)


def run_tui(root: Path, trash_dir: Path = None, app_dirs=None,
            history_path: Path = HISTORY_PATH):
    import curses
    import locale

    # UTF-8 로케일이 아니면 curses가 한글을 깨뜨린다
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    encoding = (locale.getlocale()[1] or "").lower()
    if "utf" not in encoding:
        for candidate in ("ko_KR.UTF-8", "en_US.UTF-8", "C.UTF-8", "UTF-8"):
            try:
                locale.setlocale(locale.LC_ALL, candidate)
                break
            except locale.Error:
                continue

    trash_dir = trash_dir_default() if trash_dir is None else trash_dir
    app_dirs = APP_DIRS if app_dirs is None else app_dirs

    state = {
        "tab": 6,  # 0 다운로드, 1 휴지통, 2 앱
        "cursor": [0, 0, 0, 0, 0, 0, 0],
        "status": "", "busy": False, "log": [],
        "confirm": None,  # (메시지, 실행 함수)
        "dl_recent": True,
        "dl_trash_installers": True,
        "dl_disabled_categories": set(),
        "dl_selected": set(), "dl_total": 0, "korean_input": False,
        "dl_items": [],
        "trash_items": None,
        "apps": None, "apps_loading": False,
        "history_items": None,
        "docker_items": None, "docker_loading": False,
        "docker_selected": set(),
        "cache_items": None, "cache_loading": False,
        "cache_selected": set(),
        "analysis_items": None, "analysis_loading": False,
        "analysis_selected": set(),
        "detail": None,  # 분석 상세 보기 후보
        "notice": None,  # 안내 모달
        "update_gate": True,  # 시작 시 버전 확인 전 분석 보류
        "app_selected": set(),
        "update": None,
        "update_requested": False,
        "sort": [0, 1, 1, 3, 1, 1, 1],       # 탭별 정렬 모드 (휴지통·앱은 크기 큰순)
        "filter": ["", "", "", "", "", "", ""],  # 탭별 검색어
        "searching": None,       # 검색 입력 중이면 버퍼 문자열
    }

    def _check_update_async(notify=False, initial=False):
        latest = check_for_update()
        if latest:
            state["update"] = latest
            if notify or initial:
                state["notice"] = {
                    "title": "새 버전 있음",
                    "message": f"새 버전 {latest}가 있습니다. "
                               "지금 업데이트할까요?",
                    "hint": "[y] 업데이트    [n/Esc] 나중에",
                    "action": "update"}
        elif notify:
            state["notice"] = {
                "title": "버전 확인",
                "message": f"최신 버전입니다 ({VERSION})",
                "hint": "[아무 키] 닫기", "action": None}
        elif initial:
            state["notice"] = None
            state["update_gate"] = False
            refresh_analysis()

    def dl_visible():
        return [i for i in state["dl_items"]
                if i["category"] not in state["dl_disabled_categories"]]

    def log(message):
        stamp = datetime.now().strftime("%H:%M:%S")
        state["log"].append(f"[{stamp}] {message}")
        state["log"] = state["log"][-50:]

    def refresh_downloads():
        try:
            state["dl_total"] = dir_total_size(root)
            state["dl_items"] = scan(
                root,
                exclude_recent_days=7 if state["dl_recent"] else 0,
                trash_installer_days=30 if state["dl_trash_installers"]
                else 0)
        except PermissionError:
            state["dl_items"] = []
            state["status"] = f"다운로드 폴더 {PERMISSION_HINT}"
        state["dl_selected"] &= {str(i["path"])
                                  for i in state["dl_items"]}
        state["cursor"][0] = min(state["cursor"][0],
                                 max(0, len(dl_visible()) - 1))

    def refresh_trash():
        try:
            state["trash_items"] = list_trash(trash_dir)
        except PermissionError:
            state["trash_items"] = []
            state["status"] = f"휴지통 {PERMISSION_HINT}"
        state["cursor"][1] = min(state["cursor"][1],
                                 max(0, len(state["trash_items"]) - 1))

    def refresh_apps():
        """앱 목록은 백그라운드에서 불러온다 (크기 계산이 느림)."""
        if state["apps_loading"]:
            return
        state["apps_loading"] = True

        def load():
            try:
                apps = list_apps(app_dirs)
                state["apps"] = apps
            except PermissionError:
                state["apps"] = []
                state["status"] = f"앱 폴더 {PERMISSION_HINT}"
            except Exception:
                state["apps"] = state["apps"] or []
            state["app_selected"] = {
                p for p in state["app_selected"]
                if any(str(a["path"]) == p for a in state["apps"])}
            state["cursor"][2] = min(state["cursor"][2],
                                     max(0, len(state["apps"]) - 1))
            state["apps_loading"] = False

        threading.Thread(target=load, daemon=True).start()

    def refresh_docker():
        if state["docker_loading"]:
            return
        state["docker_loading"] = True

        def load():
            items, error = list_docker()
            state["docker_items"] = items
            if error:
                state["status"] = f"도커: {error}"
            state["docker_selected"] = {
                n for n in state["docker_selected"]
                if any(i["name"] == n for i in items)}
            state["cursor"][4] = min(state["cursor"][4],
                                     max(0, len(items) - 1))
            state["docker_loading"] = False

        threading.Thread(target=load, daemon=True).start()

    def refresh_caches():
        if state["cache_loading"]:
            return
        state["cache_loading"] = True

        def load():
            try:
                items = list_caches()
            except Exception:
                items = []
            state["cache_items"] = items
            state["cache_selected"] = {
                p for p in state["cache_selected"]
                if any(str(i["path"]) == p for i in items)}
            state["cursor"][5] = min(state["cursor"][5],
                                     max(0, len(items) - 1))
            state["cache_loading"] = False

        threading.Thread(target=load, daemon=True).start()

    def refresh_analysis():
        if state["analysis_loading"]:
            return
        state["analysis_loading"] = True

        def load():
            try:
                items = analyze_cleanup(root, trash_dir)
            except Exception:
                items = []
            state["analysis_items"] = items
            state["analysis_selected"] = {
                c["name"] for c in items
                if c["kind"] != "unused_apps"
                and c.get("preselect", True)}
            state["cursor"][6] = 0
            state["analysis_loading"] = False

        threading.Thread(target=load, daemon=True).start()

    def refresh_history():
        state["history_items"] = list_history(history_path)
        state["cursor"][3] = min(state["cursor"][3],
                                 max(0, len(state["history_items"]) - 1))

    refresh_downloads()
    refresh_apps()  # 앱 탭을 열 때 기다리지 않게 미리 로딩
    # 새 버전이 있으면 분석 대신 업데이트 모달을 먼저 띄운다
    if os.environ.get("LAZY_JANITOR_NO_UPDATE_CHECK"):
        state["update_gate"] = False
        refresh_analysis()
    else:
        state["notice"] = {
        "title": "버전 확인",
        "message": "새 버전을 확인 중입니다...",
            "hint": "[Esc] 건너뛰기", "action": "checking"}
        threading.Thread(target=_check_update_async,
                         kwargs={"initial": True}, daemon=True).start()

    def current_list():
        tab = state["tab"]
        if tab == 0:
            base = dl_visible()
        elif tab == 1:
            base = state["trash_items"] or []
        elif tab == 2:
            base = state["apps"] or []
        elif tab == 3:
            base = state["history_items"] or []
        elif tab == 4:
            base = state["docker_items"] or []
        elif tab == 5:
            base = state["cache_items"] or []
        else:
            base = state["analysis_items"] or []
        return sort_items(filter_items(base, state["filter"][tab]),
                          state["sort"][tab])

    def do_undo():
        restored, failed = undo_last(history_path=history_path)
        state["status"] = (
            "되돌릴 이동이 없습니다" if restored == 0 and not failed
            else f"{restored}개 되돌림"
                 + (f", {len(failed)}개 실패" if failed else ""))
        refresh_downloads()
        if state["trash_items"] is not None:
            refresh_trash()
        if state["apps"] is not None:
            refresh_apps()

    def confirm(message, action, lines=None, title=None):
        # lines: [(이름, 크기, 부가정보)] — 실행 전에 대상 목록을 보여준다
        if lines:
            total = sum(size for _, size, _ in lines)
            message = f"{message} (총 {human_size(total)})"
        state["confirm"] = {"message": message, "action": action,
                            "lines": lines or [], "title": title or message,
                            "scroll": 0}

    def start_busy(action, message):
        state["busy"] = True
        state["log"] = []
        log(message)
        state["status"] = "⏳ 작업 중입니다..."

        def run_action():
            try:
                action()
            except Exception as exc:
                state["status"] = f"실패: {exc}"
                log(f"실패: {exc}")
            state["filter"][state["tab"]] = ""
            state["dl_disabled_categories"] = set()
            state["cursor"][state["tab"]] = 0
            log(state["status"])
            state["busy"] = False

        threading.Thread(target=run_action, daemon=True).start()

    def run_docker_delete(targets, force):
        for i in targets:
            log(f"{i['category']} 삭제 중: {i['name']}")
        done, failed = delete_docker(targets, force)
        for name, err in failed:
            log(f"실패 {name}: {err}")
        state["status"] = (
            f"도커 {done}개 삭제"
            + (f", {len(failed)}개 실패" if failed else ""))
        record_events(
            [("영구 삭제", i["name"], "docker", i["size"])
             for i in targets[:done]], history_path)
        refresh_docker()
        if failed and not force:
            failed_names = {name for name, _ in failed}
            state["notice"] = {
                "title": "도커 삭제 실패",
                "message": f"{len(failed)}개가 사용 중이라 삭제되지 "
                           "않았습니다. 강제로 삭제할까요? "
                           "(멈춘 컨테이너도 함께 지워집니다)",
                "hint": "[y] 강제 삭제    [n/Esc] 취소",
                "action": "docker_force",
                "items": [i for i in targets
                          if i["name"] in failed_names]}

    def clean_candidates(pairs):
        """pairs: [(후보, 선택 항목 목록 또는 None=전체)]"""
        total = 0
        for candidate, selected in pairs:
            items = selected if selected is not None else \
                candidate.get("items") or []
            size = sum(i[1] for i in items) if selected is not None \
                else candidate["size"]
            total += size
            log(f"정리 중: {candidate['name']} ({human_size(size)})")
            paths = [i[3] for i in items if len(i) > 3 and i[3]]
            try:
                if candidate["kind"] == "trash_old":
                    if selected is None:
                        empty_trash(trash_dir, older_than_days=30,
                                    history_path=history_path)
                    else:
                        delete_permanently(
                            [(Path(p), 0) for p in paths], history_path)
                elif candidate["kind"] == "old_installers":
                    move_to_trash(
                        [Path(p) for p in (paths or candidate["paths"])],
                        history_path=history_path, trash_dir=trash_dir)
                elif candidate["kind"] == "cache_paths":
                    delete_permanently(
                        [(Path(p), 0)
                         for p in (paths or candidate["paths"])],
                        history_path)
                elif candidate["kind"] == "docker_prune":
                    types = {i[3] for i in items} if selected is not None \
                        else {"Images", "Local Volumes", "Build Cache"}
                    cmds = []
                    if "Images" in types:
                        cmds.append(["docker", "image", "prune", "-f"])
                    if "Local Volumes" in types:
                        cmds.append(["docker", "volume", "prune", "-f"])
                    if "Build Cache" in types:
                        cmds.append(["docker", "builder", "prune", "-f"])
                    for cmd in cmds:
                        subprocess.run(cmd, capture_output=True,
                                       text=True, timeout=600)
            except Exception as exc:
                log(f"실패 {candidate['name']}: {exc}")
        state["status"] = f"정리 완료 — 약 {human_size(total)} 확보 예상"
        refresh_analysis()
        refresh_downloads()

    def _handle_key(key):
        """종료하면 False."""
        if state["searching"] is not None:
            if key in (10, 13):  # Enter: 검색 적용
                state["filter"][state["tab"]] = state["searching"]
                state["searching"] = None
                state["cursor"][state["tab"]] = 0
                state["status"] = (
                    f"검색: {state['filter'][state['tab']]}"
                    if state["filter"][state["tab"]] else "검색 해제")
            elif key == 27:  # Esc: 취소
                state["searching"] = None
            elif key in (127, 263):  # Backspace
                state["searching"] = state["searching"][:-1]
            elif isinstance(key, str) and key.isprintable():
                state["searching"] += key
            elif isinstance(key, int) and 32 <= key < 127:
                state["searching"] += chr(key)
            return True
        if isinstance(key, str) and key in JAMO_KEYS:
            state["korean_input"] = True
            key = ord(JAMO_KEYS[key])
        elif isinstance(key, str) and key.isascii() and key.isalpha():
            state["korean_input"] = False
        if state["confirm"] is not None:
            pending = state["confirm"]
            if key in (ord("j"), 258):  # ↓ 목록 스크롤
                pending["scroll"] += 1
            elif key in (ord("k"), 259):  # ↑
                pending["scroll"] = max(0, pending["scroll"] - 1)
            elif key == 338:  # PgDn
                pending["scroll"] += 10
            elif key == 339:  # PgUp
                pending["scroll"] = max(0, pending["scroll"] - 10)
            elif key in (ord("y"), ord("Y")):
                state["confirm"] = None
                start_busy(pending["action"], pending["message"])
            else:
                state["confirm"] = None
                state["status"] = "취소했습니다"
            return True

        if state["notice"] is not None:
            notice = state["notice"]
            if notice["action"] == "checking":
                if key == 27:
                    state["notice"] = None
                    if state["update_gate"]:
                        state["update_gate"] = False
                        refresh_analysis()
                return True
            if notice["action"] == "quit":
                state["notice"] = None
                return key not in (ord("y"), ord("q"), 10, 13)
            if notice["action"] == "docker_force":
                items = notice.get("items") or []
                state["notice"] = None
                if key == ord("y") and items:
                    start_busy(
                        lambda: run_docker_delete(items, True),
                        f"도커 항목 {len(items)}개를 강제 삭제합니다")
                return True
            if notice["action"] == "update" and key == ord("y"):
                state["notice"] = None
                state["update_requested"] = True
                return False
            state["notice"] = None
            if state["update_gate"]:
                state["update_gate"] = False
                refresh_analysis()
            return True
        if state["detail"] is not None:
            detail = state["detail"]
            dlines = detail.get("items") or []
            if key in (27, ord("q")):
                state["detail"] = None
            elif key in (ord("j"), 258) and dlines:
                detail["cursor"] = min(detail["cursor"] + 1,
                                       len(dlines) - 1)
            elif key in (ord("k"), 259) and dlines:
                detail["cursor"] = max(0, detail["cursor"] - 1)
            elif key == 338 and dlines:
                detail["cursor"] = min(detail["cursor"] + 10,
                                       len(dlines) - 1)
            elif key == 339 and dlines:
                detail["cursor"] = max(0, detail["cursor"] - 10)
            elif key == ord(" ") and dlines \
                    and detail["kind"] != "unused_apps":
                if detail["cursor"] in detail["selected"]:
                    detail["selected"].discard(detail["cursor"])
                else:
                    detail["selected"].add(detail["cursor"])
                detail["cursor"] = min(detail["cursor"] + 1,
                                       len(dlines) - 1)
            elif key in (ord("A"), ord("a")) and dlines \
                    and detail["kind"] != "unused_apps":
                if len(detail["selected"]) == len(dlines):
                    detail["selected"] = set()
                else:
                    detail["selected"] = set(range(len(dlines)))
            elif key == ord("c") and detail["kind"] != "unused_apps":
                selected = [dlines[i] for i in sorted(detail["selected"])]
                if not selected:
                    state["status"] = "스페이스로 정리할 항목을 선택하세요"
                    state["detail"] = None
                else:
                    candidate = {k: v for k, v in detail.items()
                                 if k not in ("scroll", "cursor",
                                              "selected")}
                    state["detail"] = None
                    confirm(
                        f"{candidate['name']}에서 선택한 "
                        f"{len(selected)}개를 정리할까요?",
                        lambda: clean_candidates([(candidate, selected)]),
                        lines=[(i[0], i[1], i[2]) for i in selected],
                        title="정리할 항목")
            return True
        if state["busy"]:
            state["status"] = "⏳ 작업 중입니다. 잠시만 기다려주세요"
            return True
        # 앱 목록 로딩 중에는 커서 이동·선택·삭제를 막는다
        # (탭 이동과 종료는 허용)
        if ((state["tab"] == 2 and state["apps_loading"])
                or (state["tab"] == 4 and state["docker_loading"])
                or (state["tab"] == 5 and state["cache_loading"])
                or (state["tab"] == 6 and state["analysis_loading"])) \
                and key not in (ord("0"), ord("1"), ord("2"), ord("3"),
                                ord("4"), ord("5"), ord("6"), 9, 260, 261,
                                ord("q"), ord("U")):
            state["status"] = "목록 불러오는 중입니다. 잠시만 기다려주세요"
            return True

        tab = state["tab"]
        items = current_list()
        cursor = state["cursor"][tab]

        if key == ord("L"):
            order = ["ko", "en", "ja"]
            set_lang(order[(order.index(LANG) + 1) % 3])
            names = {"ko": "한국어", "en": "English", "ja": "日本語"}
            state["status"] = f"언어: {names[LANG]}"
            return True
        if key == ord("q"):

            state["notice"] = {
                "title": "종료",
                "message": "Lazy Janitor를 종료할까요?",
                "hint": "[y] 종료    [n/Esc] 취소", "action": "quit"}
            return True
        if key == 27:  # Esc: 검색 해제, 없으면 종료
            if state["filter"][tab]:
                state["filter"][tab] = ""
                state["cursor"][tab] = 0
                state["status"] = "검색 해제"
                return True
            state["notice"] = {
                "title": "종료",
                "message": "Lazy Janitor를 종료할까요?",
                "hint": "[y] 종료    [n/Esc] 취소", "action": "quit"}
            return True
        if key == ord("o"):
            subprocess.run(
                ["open", "x-apple.systempreferences:"
                 "com.apple.preference.security?Privacy_AllFiles"],
                check=False)
            state["status"] = ("설정에서 터미널의 전체 디스크 접근을 켠 뒤 "
                               "터미널을 다시 시작하세요")
        elif key == ord("/"):
            state["searching"] = state["filter"][tab]
        elif key == ord("s"):
            state["sort"][tab] = (state["sort"][tab] + 1) % len(SORT_MODES)
            state["cursor"][tab] = 0
            state["status"] = f"정렬: {SORT_MODES[state['sort'][tab]]}"
        if key == 9 or key == curses.KEY_RIGHT:  # Tab / →
            state["tab"] = (tab + 1) % 7
        elif key == curses.KEY_BTAB or key == curses.KEY_LEFT:
            state["tab"] = (tab - 1) % 7
        elif key == ord("0"):
            state["tab"] = 6
        elif key in (ord("1"), ord("2"), ord("3"), ord("4"),
                     ord("5"), ord("6")):
            state["tab"] = key - ord("1")
        elif key in (curses.KEY_DOWN, ord("j")):
            state["cursor"][tab] = min(cursor + 1, max(0, len(items) - 1))
        elif key in (curses.KEY_UP, ord("k")):
            state["cursor"][tab] = max(cursor - 1, 0)
        elif key == curses.KEY_NPAGE:
            state["cursor"][tab] = min(cursor + 10, max(0, len(items) - 1))
        elif key == curses.KEY_PPAGE:
            state["cursor"][tab] = max(cursor - 10, 0)
        elif key == ord("g"):
            if tab == 0:
                refresh_downloads()
            elif tab == 1:
                refresh_trash()
            elif tab == 2:
                refresh_apps()
            elif tab == 3:
                refresh_history()
            elif tab == 4:
                refresh_docker()
            elif tab == 5:
                refresh_caches()
            else:
                refresh_analysis()
            state["status"] = "새로고침했습니다"
        elif key == ord("U"):
            if state["update"]:
                state["update_requested"] = True
                return False
            state["notice"] = {
                "title": "버전 확인",
                "message": "새 버전을 확인 중입니다...",
                "hint": "[Esc] 닫기", "action": "checking"}
            threading.Thread(target=_check_update_async, args=(True,),
                             daemon=True).start()
        elif key == ord("u") and tab in (0, 2):
            do_undo()
        elif tab == 0:
            if key == ord("r"):
                state["dl_recent"] = not state["dl_recent"]
                refresh_downloads()
            elif key == ord("t"):
                state["dl_trash_installers"] = not state["dl_trash_installers"]
                refresh_downloads()
            elif key == ord(" ") and items:
                path = str(items[cursor]["path"])
                if path in state["dl_selected"]:
                    state["dl_selected"].discard(path)
                else:
                    state["dl_selected"].add(path)
                state["cursor"][0] = min(cursor + 1, len(items) - 1)
            elif key in (ord("A"), ord("a")) and items:
                visible_paths = {str(i["path"]) for i in items}
                if visible_paths <= state["dl_selected"]:
                    state["dl_selected"] -= visible_paths
                else:
                    state["dl_selected"] |= visible_paths
            elif key == ord("f") and items:
                category = items[cursor]["category"]
                if state["dl_disabled_categories"]:
                    state["dl_disabled_categories"] = set()
                else:
                    all_categories = {i["category"]
                                      for i in state["dl_items"]}
                    state["dl_disabled_categories"] = (
                        all_categories - {category})
                state["cursor"][0] = 0
            elif key in (ord("d"), ord("D"), ord("x")) and items:
                permanent = key in (ord("D"), ord("x"))
                targets = [i for i in items
                           if str(i["path"]) in state["dl_selected"]]
                if not targets:
                    targets = [items[cursor]]

                def delete_selected(targets=targets, permanent=permanent):
                    if permanent:
                        deleted, failed = delete_permanently(
                            [(i["path"], i["size"]) for i in targets],
                            history_path)
                        state["status"] = (
                            f"{deleted}개 영구 삭제"
                            + (f", {len(failed)}개 실패 "
                           f"({Path(failed[0]).name} 등)" if failed else ""))
                    else:
                        moved, failed = move_to_trash(
                            [i["path"] for i in targets],
                            history_path=history_path, trash_dir=trash_dir)
                        state["status"] = (
                            f"{len(moved)}개 휴지통으로 이동"
                            + (f", {len(failed)}개 실패 "
                           f"({Path(failed[0]).name} 등)" if failed else "")
                            + " (u로 되돌리기 가능)")
                    refresh_downloads()
                confirm(
                    f"파일 {len(targets)}개를 "
                    + ("영구 삭제할까요? 되돌릴 수 없습니다."
                       if permanent else "휴지통으로 보낼까요?"),
                    delete_selected,
                    lines=[(i["path"].name, i["size"],
                            "영구 삭제" if permanent else "휴지통으로 삭제")
                           for i in sorted(targets,
                                           key=lambda x: -x["size"])],
                    title=f"{'영구 ' if permanent else ''}삭제할 목록 "
                          f"{len(targets)}개 · "
                          f"{human_size(sum(i['size'] for i in targets))}")
            elif key in (ord("a"), 10, 13) and items:
                selected = [i for i in items
                            if str(i["path"]) in state["dl_selected"]]
                if selected:
                    items = selected
                trash_count = sum(1 for i in items
                                  if i["action"] == "trash")
                message = (f"선택한 파일 {len(items)}개를 종류별 폴더로 "
                           "옮길까요?" if selected else
                           f"파일 {len(items)}개를 종류별 폴더로 옮길까요?")
                if trash_count:
                    message += (f" 이 중 오래된 설치파일 {trash_count}개는 "
                                "휴지통으로 갑니다.")

                def apply_downloads(items=items):
                    moved, failed = apply_plan(
                        root, items, history_path=history_path,
                        trash_dir=trash_dir)
                    state["status"] = (
                        f"{len(moved)}개 정리 완료"
                        + (f", {len(failed)}개 실패 "
                           f"({Path(failed[0]).name} 등)" if failed else ""))
                    refresh_downloads()
                ordered = sorted(
                    items,
                    key=lambda i: (i["action"] != "trash", -i["size"]))
                lines = [
                    (i["path"].name, i["size"],
                     "휴지통으로 삭제" if i["action"] == "trash"
                     else DEST_ROOT_NAME + "/" + i["category"] + "/")
                    for i in ordered]
                confirm(message, apply_downloads, lines=lines,
                        title=f"정리할 목록 {len(items)}개 · "
                              f"{human_size(sum(i['size'] for i in items))}"
                              + (f" · 휴지통행 {trash_count}개"
                                 if trash_count else ""))
        elif tab == 1:
            if key == ord("e"):
                old = [i for i in items
                       if time.time() - i["mtime"] >= 30 * 86400]
                if not old:
                    state["status"] = "30일 지난 항목이 없습니다"
                else:
                    def empty_old():
                        deleted, freed, failed = empty_trash(
                            trash_dir, older_than_days=30,
                            history_path=history_path)
                        state["status"] = (
                            f"{deleted}개 삭제, {human_size(freed)} 확보"
                            + (f", {len(failed)}개 실패 "
                           f"({Path(failed[0]).name} 등)" if failed else ""))
                        refresh_trash()
                    confirm(
                        f"수정일 30일 지난 항목 {len(old)}개"
                        f"({human_size(sum(i['size'] for i in old))})를 "
                        "영구 삭제할까요? 되돌릴 수 없습니다.", empty_old,
                        lines=[(i["path"].name, i["size"],
                                datetime.fromtimestamp(i["mtime"])
                                .strftime("%Y-%m-%d"))
                               for i in sorted(old,
                                               key=lambda x: -x["size"])],
                        title=f"영구 삭제할 목록 {len(old)}개 · "
                              f"{human_size(sum(i['size'] for i in old))}")
            elif key == ord("E"):
                if not items:
                    state["status"] = "휴지통이 비어 있습니다"
                else:
                    def empty_all():
                        deleted, freed, failed = empty_trash(
                            trash_dir, history_path=history_path)
                        state["status"] = (
                            f"{deleted}개 삭제, {human_size(freed)} 확보"
                            + (f", {len(failed)}개 실패 "
                           f"({Path(failed[0]).name} 등)" if failed else ""))
                        refresh_trash()
                    confirm(
                        f"휴지통 전체 {len(items)}개"
                        f"({human_size(sum(i['size'] for i in items))})를 "
                        "영구 삭제할까요? 되돌릴 수 없습니다.", empty_all,
                        lines=[(i["path"].name, i["size"],
                                datetime.fromtimestamp(i["mtime"])
                                .strftime("%Y-%m-%d"))
                               for i in sorted(items,
                                               key=lambda x: -x["size"])],
                        title=f"영구 삭제할 목록 {len(items)}개 · "
                              f"{human_size(sum(i['size'] for i in items))}")
        elif tab == 2:
            if key == ord(" ") and items:
                path = str(items[cursor]["path"])
                if path in state["app_selected"]:
                    state["app_selected"].discard(path)
                else:
                    state["app_selected"].add(path)
                state["cursor"][2] = min(cursor + 1, len(items) - 1)
            elif key in (ord("d"), ord("D"), ord("x")) and items:
                permanent = key in (ord("D"), ord("x"))
                selected = [a for a in items
                            if str(a["path"]) in state["app_selected"]]
                if not selected:
                    selected = [items[cursor]]
                plan = []   # (앱, cask 토큰 or None, 관련 파일 목록)
                lines = []
                for a in selected:
                    token = detect_brew_cask(a["path"])
                    leftovers = [] if token else find_app_leftovers(a["path"])
                    plan.append((a, token, leftovers))
                    lines.append((a["name"] + ".app", a["size"],
                                  f"brew uninstall --cask {token}"
                                  if token else "앱 본체"))
                    for path, size in leftovers:
                        lines.append(
                            (str(path).replace(str(Path.home()), "~"),
                             size, "관련 파일"))
                total = sum(size for _, size, _ in lines)
                brew_count = sum(1 for _, token, _ in plan if token)

                def uninstall(plan=plan, brew_count=brew_count,
                              permanent=permanent):
                    done, failed = 0, []
                    trash_paths = []
                    for a, token, leftovers in plan:
                        if token:
                            log(f"brew uninstall --cask {token} 실행 중")
                            result = subprocess.run(
                                ["brew", "uninstall", "--cask", token],
                                capture_output=True, text=True)
                            if result.returncode == 0:
                                done += 1
                                log(f"{a['name']} 삭제 완료")
                            else:
                                failed.append(a["name"])
                                err = (result.stderr or "").strip()
                                log(f"{a['name']} 실패: {err[-200:]}")
                        else:
                            trash_paths.append(a["path"])
                            trash_paths.extend(p for p, _ in leftovers)
                    if trash_paths and permanent:
                        sizes = {str(a["path"]): a["size"]
                                 for a, _, _ in plan}
                        sizes.update({str(p): s for _, _, leftovers in plan
                                      for p, s in leftovers})
                        deleted, move_failed = delete_permanently(
                            [(p, sizes.get(str(p), 0))
                             for p in trash_paths], history_path)
                        if move_failed:
                            log("권한 부족 — 관리자 암호로 재시도합니다")
                        if move_failed and admin_remove(
                                [f["path"] for f in move_failed],
                                True, trash_dir):
                            record_events(
                                [("영구 삭제", f["path"], "", 0)
                                 for f in move_failed], history_path)
                            move_failed = []
                        if not move_failed:
                            done += len(plan) - brew_count
                        failed.extend(f["path"] for f in move_failed)
                    elif trash_paths:
                        moved, move_failed = move_to_trash(
                            trash_paths, history_path=history_path,
                            trash_dir=trash_dir)
                        if move_failed:
                            log("권한 부족 — 관리자 암호로 재시도합니다")
                        if move_failed and admin_remove(
                                [f["path"] for f in move_failed],
                                False, trash_dir):
                            move_failed = []
                        if not move_failed:
                            done += len(plan) - brew_count
                        failed.extend(f["path"] for f in move_failed)
                    state["status"] = (
                        f"정식 삭제 {done}개 앱"
                        + (f", {len(failed)}개 실패 "
                           f"({Path(failed[0]).name} 등)" if failed else "")
                        + ("" if permanent
                           else " (휴지통행은 u로 되돌리기 가능)"))
                    refresh_apps()
                confirm(
                    f"앱 {len(selected)}개를 관련 파일까지 정식 삭제할까요? "
                    + (f"brew 앱 {brew_count}개는 brew uninstall로 지워져 "
                       "되돌릴 수 없습니다. " if brew_count else "")
                    + ("나머지도 영구 삭제되어 되돌릴 수 없습니다."
                       if permanent
                       else "나머지는 휴지통으로 가서 되돌릴 수 있습니다."),
                    uninstall, lines=lines,
                    title=f"정식 삭제할 목록 · 앱 {len(selected)}개 · "
                          f"총 {human_size(total)}")
            elif key in (ord("a"), 10, 13):
                selected = [a for a in items
                            if str(a["path"]) in state["app_selected"]]
                if not selected:
                    state["status"] = "스페이스로 앱을 먼저 선택하세요"
                else:
                    def trash_apps(selected=selected):
                        moved, failed = move_to_trash(
                            [a["path"] for a in selected],
                            history_path=history_path, trash_dir=trash_dir)
                        if failed:
                            log("권한 부족 — 관리자 암호로 재시도합니다")
                        if failed and admin_remove(
                                [f["path"] for f in failed],
                                False, trash_dir):
                            moved += [f["path"] for f in failed]
                            failed = []
                        state["status"] = (
                            f"{len(moved)}개 휴지통으로 이동"
                            + (f", {len(failed)}개 실패"
                               "(권한이 필요할 수 있음)" if failed else ""))
                        refresh_apps()
                    confirm(
                        f"앱 {len(selected)}개를 휴지통으로 보낼까요? "
                        "설정 파일은 남고, 휴지통을 비우기 전에는 "
                        "되돌릴 수 있습니다.", trash_apps,
                        lines=[(a["name"], a["size"], a["location"])
                               for a in sorted(selected,
                                               key=lambda x: -x["size"])],
                        title=f"휴지통으로 보낼 앱 {len(selected)}개 · "
                              f"{human_size(sum(a['size'] for a in selected))}")
        elif tab == 4:
            if key == ord(" "):
                if items:
                    name = items[cursor]["name"]
                    if name in state["docker_selected"]:
                        state["docker_selected"].discard(name)
                    else:
                        state["docker_selected"].add(name)
                    state["cursor"][4] = min(cursor + 1, len(items) - 1)
            elif key in (ord("A"), ord("a")) and items:
                names = {i["name"] for i in items}
                if names <= state["docker_selected"]:
                    state["docker_selected"] -= names
                else:
                    state["docker_selected"] |= names
            elif key in (ord("p"), ord("P")):
                full = key == ord("P")

                def do_prune(full=full):
                    cmds = ([["docker", "system", "prune", "-a",
                              "--volumes", "-f"]]
                            if full else
                            [["docker", "image", "prune", "-f"],
                             ["docker", "volume", "prune", "-f"],
                             ["docker", "builder", "prune", "-f"]])
                    for cmd in cmds:
                        log("실행: " + " ".join(cmd))
                        try:
                            result = subprocess.run(
                                cmd, capture_output=True, text=True,
                                timeout=600)
                            out = (result.stdout or "").strip()
                            for line in out.splitlines()[-3:]:
                                log(line)
                            if result.returncode != 0:
                                err = (result.stderr or "").strip()
                                log(f"실패: {err.splitlines()[-1] if err else ''}")
                        except (OSError, subprocess.TimeoutExpired) as exc:
                            log(f"실패: {exc}")
                    state["status"] = "도커 prune 완료"
                    refresh_docker()
                confirm(
                    "사용하지 않는 이미지·볼륨·빌드 캐시를 모두 "
                    "지울까요? 되돌릴 수 없습니다."
                    if full else
                    "이름 없는 이미지와 사용하지 않는 볼륨·빌드 캐시를 "
                    "지울까요? 되돌릴 수 없습니다.",
                    do_prune)
            elif key in (ord("d"), ord("D"), ord("x")) and items:
                force = key in (ord("D"), ord("x"))
                targets = [i for i in items
                           if i["name"] in state["docker_selected"]]
                if not targets:
                    targets = [items[cursor]]

                def delete_targets(targets=targets, force=force):
                    run_docker_delete(targets, force)
                confirm(
                    f"도커 항목 {len(targets)}개를 "
                    + ("강제 삭제할까요? 되돌릴 수 없습니다."
                       if force else "삭제할까요? 되돌릴 수 없습니다."),
                    delete_targets,
                    lines=[(i["name"], i["size"], i["category"])
                           for i in targets],
                    title=f"삭제할 도커 항목 {len(targets)}개")
        elif tab == 5:
            if key == ord(" "):
                if items:
                    path = str(items[cursor]["path"])
                    if path in state["cache_selected"]:
                        state["cache_selected"].discard(path)
                    else:
                        state["cache_selected"].add(path)
                    state["cursor"][5] = min(cursor + 1, len(items) - 1)
            elif key in (ord("A"), ord("a")) and items:
                paths = {str(i["path"]) for i in items}
                if paths <= state["cache_selected"]:
                    state["cache_selected"] -= paths
                else:
                    state["cache_selected"] |= paths
            elif key in (ord("d"), ord("D"), ord("x")) and items:
                permanent = key in (ord("D"), ord("x"))
                targets = [i for i in items
                           if str(i["path"]) in state["cache_selected"]]
                if not targets:
                    targets = [items[cursor]]

                def delete_caches(targets=targets, permanent=permanent):
                    for i in targets:
                        log(f"캐시 삭제 중: {i['name']} "
                            f"({human_size(i['size'])})")
                    if permanent:
                        done, failed = delete_permanently(
                            [(i["path"], i["size"]) for i in targets],
                            history_path)
                    else:
                        moved, failed = move_to_trash(
                            [i["path"] for i in targets],
                            history_path=history_path, trash_dir=trash_dir)
                        done = len(moved)
                    for f in failed:
                        log(f"실패 {f['path']}: {f['error']}")
                    state["status"] = (
                        f"캐시 {done}개 삭제"
                        + (f", {len(failed)}개 실패" if failed else ""))
                    refresh_caches()
                confirm(
                    f"캐시 {len(targets)}개를 "
                    + ("영구 삭제할까요?" if permanent
                       else "휴지통으로 보낼까요?"),
                    delete_caches,
                    lines=[(i["name"], i["size"], i["location"])
                           for i in targets],
                    title=f"삭제할 캐시 {len(targets)}개")
        elif tab == 6:
            if key == ord(" "):
                if items and items[cursor]["kind"] != "unused_apps":
                    name = items[cursor]["name"]
                    if name in state["analysis_selected"]:
                        state["analysis_selected"].discard(name)
                    else:
                        state["analysis_selected"].add(name)
                    state["cursor"][6] = min(cursor + 1, len(items) - 1)
            elif key in (10, 13) and items:
                candidate = items[cursor]
                state["detail"] = dict(
                    candidate, scroll=0, cursor=0,
                    selected=set(range(len(candidate.get("items") or [])))
                    if candidate["kind"] != "unused_apps" else set())
            elif key == ord("c") and items:
                targets = [c for c in items
                           if c["name"] in state["analysis_selected"]]
                if not targets:
                    state["status"] = "스페이스로 정리할 항목을 선택하세요"
                else:
                    confirm(
                        f"선택한 {len(targets)}개 항목을 정리할까요?",
                        lambda targets=targets: clean_candidates(
                            [(c, None) for c in targets]),
                        lines=[(c["name"], c["size"], c["detail"])
                               for c in targets],
                        title="정리할 항목")
        # 탭을 처음 열면 목록을 불러온다
        if state["tab"] == 1 and state["trash_items"] is None:
            refresh_trash()
        if state["tab"] == 2 and state["apps"] is None:
            refresh_apps()
        if state["tab"] == 3 and state["history_items"] is None:
            refresh_history()
        if state["tab"] == 4 and state["docker_items"] is None:
            refresh_docker()
        if state["tab"] == 5 and state["cache_items"] is None:
            refresh_caches()
        if state["tab"] == 6 and state["analysis_items"] is None \
                and not state["update_gate"]:
            refresh_analysis()
        return True

    def handle_key(key):
        if not state["busy"] and state["log"]:
            state["log"] = []
        result = _handle_key(key)
        if caps_lock_on() and state["searching"] is None:
            notice = "캡스록이 켜져 있습니다"
            if state["status"] and notice not in state["status"]:
                state["status"] = f"{notice} · {state['status']}"
            elif not state["status"]:
                state["status"] = notice
        return result

    def draw(stdscr):
        curses.curs_set(0)
        if hasattr(curses, "set_escdelay"):
            curses.set_escdelay(25)  # Esc가 타임아웃에 먹히지 않게
        stdscr.timeout(500)  # 업데이트 알림을 제때 그리려고 주기적으로 다시 그린다
        try:
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_CYAN)
            curses.init_pair(2, curses.COLOR_RED, -1)
            curses.init_pair(3, curses.COLOR_CYAN, -1)
            curses.init_pair(4, curses.COLOR_YELLOW, -1)
            curses.init_pair(5, curses.COLOR_MAGENTA, -1)
            curses.init_pair(6, curses.COLOR_RED, -1)
        except curses.error:
            pass
        while True:
            stdscr.erase()
            height, width = stdscr.getmaxyx()
            tab = state["tab"]
            items = current_list()
            cursor = state["cursor"][tab]

            def put(row, text, attr=0):
                if 0 <= row < height:
                    try:
                        stdscr.addstr(row, 0, _pad(tr(text), width - 1), attr)
                    except curses.error:
                        pass

            def put_at(row, col, text, attr=0):
                if 0 <= row < height and 0 <= col < width:
                    try:
                        stdscr.addstr(row, col, tr(text), attr)
                    except curses.error:
                        pass

            titles = ["1 다운로드", "2 휴지통", "3 앱", "4 히스토리",
                      "5 도커", "6 캐시", "0 분석"]
            order = [6, 0, 1, 2, 3, 4, 5]
            header = "  ".join(
                f"[{titles[i]}]" if i == tab else f" {titles[i]} "
                for i in order)
            try:
                disk = shutil.disk_usage(root)
                disk_info = (f" · 디스크 전체 {human_size(disk.total)}"
                             f" · 남은 용량 {human_size(disk.free)}")
            except OSError:
                disk_info = ""
            put(0, f"🦥 Lazy Janitor {VERSION}"
                   + disk_info, curses.A_BOLD)
            tags = ""
            if state["korean_input"]:
                tags += "   [한글 입력 상태 — 키는 그대로 동작]"
            put(1, header + tags, curses.color_pair(3))
            if state["update"]:
                put(4, f"★ 새 버전 {state['update']} 있음 — "
                       "U 눌러 업데이트하세요 ★",
                    curses.A_BOLD | curses.color_pair(6))
            else:
                info = f"정렬: {SORT_MODES[state['sort'][tab]]}(s)"
                if state["filter"][tab]:
                    info += f" · 검색: {state['filter'][tab]} (Esc 해제)"
                info += " · 크기 색: 노랑 10MB+ · 자홍 100MB+ · 빨강 1GB+"
                put(4, info, curses.A_DIM)

            if tab == 0:
                trash_count = sum(1 for i in items if i["action"] == "trash")
                put(2, f"다운로드 전체 {human_size(state['dl_total'])} · "
                       f"정리 대상 {len(items)}개"
                       + (f" · 선택 {len(state['dl_selected'])}개"
                          if state["dl_selected"] else "") + " · "
                       f"{human_size(sum(i['size'] for i in items))}"
                       + (f" · 휴지통행 {trash_count}개" if trash_count else ""))
                put(3, f"[{'x' if state['dl_recent'] else ' '}] 최근 7일 제외(r)  "
                       f"[{'x' if state['dl_trash_installers'] else ' '}] "
                       "30일 지난 설치파일은 휴지통으로(t)"
                       + ("  · 종류 필터 켜짐(스페이스로 해제)"
                          if state["dl_disabled_categories"] else ""))
                name_w = max(24, width - 68)
                columns = [("선택", 4, "left"),
                           ("파일명", name_w, "left"), ("종류", 10, "left"),
                           ("크기", 10, "right"), ("수정일", 10, "left"),
                           ("이동 위치", 16, "left")]
                rows = [
                    (_table_row([
                        ("[x]" if str(i["path"]) in state["dl_selected"]
                         else "[ ]", 4, "left"),
                        (i["path"].name, name_w, "left"),
                        (i["category"], 10, "left"),
                        (human_size(i["size"]), 10, "right"),
                        (datetime.fromtimestamp(i["mtime"])
                         .strftime("%Y-%m-%d"), 10, "left"),
                        ("휴지통" if i["action"] == "trash"
                         else DEST_ROOT_NAME + "/" + i["category"] + "/",
                         16, "left")]),
                     i["action"] == "trash", i["size"])
                    for i in items]
                footer = ("↑↓/jk 이동 · 스페이스 선택 · A 전체 선택 · d 삭제 · Enter 정리 · d 삭제 · D 영구 삭제 · / 검색 · s 정렬 · "
                          "u 되돌리기 · g 새로고침 · Tab 탭 이동 · q 종료")
            elif tab == 1:
                now = time.time()
                old = [i for i in items if now - i["mtime"] >= 30 * 86400]
                put(2, f"휴지통 전체 "
                       f"{human_size(sum(i['size'] for i in items))} · "
                       f"{len(items)}개 · "
                       f"30일 지난 것 {len(old)}개 "
                       f"({human_size(sum(i['size'] for i in old))})")
                put(3, "날짜는 휴지통에 넣은 날이 아니라 파일 수정일 기준입니다.")
                name_w = max(24, width - 42)
                columns = [("파일명", name_w, "left"), ("크기", 10, "right"),
                           ("수정일", 10, "left"), ("지난 일수", 10, "right")]
                rows = [
                    (_table_row([
                        ("[x]" if str(i["path"]) in state["dl_selected"]
                         else "[ ]", 4, "left"),
                        (i["path"].name, name_w, "left"),
                        (human_size(i["size"]), 10, "right"),
                        (datetime.fromtimestamp(i["mtime"])
                         .strftime("%Y-%m-%d"), 10, "left"),
                        (f"{int((now - i['mtime']) // 86400)}일",
                         10, "right")]), False, i["size"])
                    for i in items]
                footer = ("↑↓/jk 이동 · / 검색 · s 정렬 · e 30일 지난 것만 비우기 · E 전체 비우기 · "
                          "g 새로고침 · Tab 탭 이동 · q 종료")
            elif tab == 2:
                put(2, f"앱 {len(items)}개 · "
                       f"{human_size(sum(a['size'] for a in items))} · "
                       f"선택 {len(state['app_selected'])}개"
                       + (" · ⏳ 불러오는 중..." if state["apps_loading"]
                          else ""))
                put(3, "Enter: 앱만 휴지통으로 · d: 관련 파일까지 정식 삭제 (brew 앱은 brew uninstall)")
                name_w = max(20, width - 62)
                columns = [("선택", 4, "left"), ("앱 이름", name_w, "left"),
                           ("크기", 10, "right"),
                           ("마지막 사용", 16, "left"),
                           ("위치", 16, "left")]
                rows = [
                    (_table_row([
                        ("[x]" if str(a["path"]) in state["app_selected"]
                         else "[ ]", 4, "left"),
                        (a["name"], name_w, "left"),
                        (human_size(a["size"]), 10, "right"),
                        ((datetime.fromtimestamp(a["last_used"])
                          .strftime("%Y-%m-%d")
                          + f" ({int((time.time() - a['last_used']) // 86400)}일 전)")
                         if a.get("last_used") else "기록 없음",
                         16, "left"),
                        (a["location"], 16, "left")]), False, a["size"])
                    for a in items]
                footer = ("↑↓/jk 이동 · / 검색 · s 정렬 · 스페이스 선택 · Enter 휴지통으로 · d 정식 삭제 · D 영구 정식 삭제 · "
                          "u 되돌리기 · g 새로고침 · Tab 탭 이동 · q 종료")
            elif tab == 3:
                stats = history_stats(history_path)
                summary = " · ".join(
                    f"{action} {count}개({human_size(total)})"
                    for action, (count, total) in sorted(stats.items()))
                put(2, f"기록 {len(items)}건" + (f" · {summary}" if summary
                                                 else ""))
                put(3, "SQLite에 기록됩니다: "
                       + str(_db_path(history_path)).replace(
                           str(Path.home()), "~"))
                name_w = max(20, width - 64)
                columns = [("날짜", 16, "left"), ("동작", 14, "left"),
                           ("파일명", name_w, "left"),
                           ("크기", 10, "right"), ("위치", 16, "left")]
                rows = [
                    (_table_row([
                        (i["ts"][:16].replace("T", " "), 16, "left"),
                        (i["category"], 14, "left"),
                        (i["name"], name_w, "left"),
                        (human_size(i["size"]), 10, "right"),
                        (i["dest"].replace(str(Path.home()), "~"),
                         16, "left")]), False, i["size"])
                    for i in items]
                footer = ("↑↓/jk 이동 · / 검색 · s 정렬 · "
                          "g 새로고침 · Tab 탭 이동 · q 종료")
            elif tab == 4:
                images = [i for i in items if i["kind"] == "image"]
                volumes = [i for i in items if i["kind"] == "volume"]
                put(2, f"이미지 {len(images)}개 "
                       f"({human_size(sum(i['size'] for i in images))}) · "
                       f"볼륨 {len(volumes)}개 "
                       f"({human_size(sum(i['size'] for i in volumes))}) · "
                       f"선택 {len(state['docker_selected'])}개"
                       + (" · ⏳ 불러오는 중..."
                          if state["docker_loading"] else ""))
                put(3, "스페이스 선택 · d 삭제 · D/x 강제 삭제 · p prune · P 전체 prune "
                       "(사용 중인 이미지는 강제 삭제 필요)")
                name_w = max(24, width - 48)
                columns = [("선택", 4, "left"), ("이름", name_w, "left"),
                           ("종류", 8, "left"), ("크기", 10, "right"),
                           ("상세", 14, "left")]
                rows = [
                    (_table_row([
                        ("[x]" if i["name"] in state["docker_selected"]
                         else "[ ]", 4, "left"),
                        (i["name"], name_w, "left"),
                        (i["category"], 8, "left"),
                        (human_size(i["size"]), 10, "right"),
                        (i["detail"], 14, "left")]), False, i["size"])
                    for i in items]
                footer = ("↑↓/jk 이동 · 스페이스 선택 · A 전체 선택 · "
                          "d 삭제 · D 강제 삭제 · / 검색 · s 정렬 · "
                          "g 새로고침 · Tab 탭 이동 · q 종료")
            elif tab == 5:
                put(2, f"캐시 {len(items)}개 · 전체 "
                       f"{human_size(sum(i['size'] for i in items))} · "
                       f"선택 {len(state['cache_selected'])}개"
                       + (" · ⏳ 불러오는 중..."
                          if state["cache_loading"] else ""))
                put(3, "~/Library/Caches와 ~/.cache · 스페이스 선택 · "
                       "d 휴지통으로 · D/x 영구 삭제")
                name_w = max(24, width - 52)
                columns = [("선택", 4, "left"), ("이름", name_w, "left"),
                           ("크기", 10, "right"), ("수정일", 10, "left"),
                           ("위치", 18, "left")]
                rows = [
                    (_table_row([
                        ("[x]" if str(i["path"])
                         in state["cache_selected"] else "[ ]", 4, "left"),
                        (i["name"], name_w, "left"),
                        (human_size(i["size"]), 10, "right"),
                        (datetime.fromtimestamp(i["mtime"])
                         .strftime("%Y-%m-%d"), 10, "left"),
                        (i["location"], 18, "left")]), False, i["size"])
                    for i in items]
                footer = ("↑↓/jk 이동 · 스페이스 선택 · A 전체 선택 · "
                          "d 삭제 · D 영구 삭제 · / 검색 · s 정렬 · "
                          "g 새로고침 · Tab 탭 이동 · q 종료")
            elif tab == 6:
                total = sum(c["size"] for c in items
                            if c["name"] in state["analysis_selected"])
                put(2, "지울 만한 것들을 찾았어요"
                       + (" · ⏳ 분석 중..."
                          if state["analysis_loading"] else "")
                       + (f" · 선택 항목 약 {human_size(total)} 확보"
                          if items else ""))
                put(3, "Enter 자세히 보기 · 스페이스 선택 · "
                       "c 선택 항목 정리 · 숫자 키로 다른 탭 이동")
                name_w = max(24, width - 52)
                columns = [("선택", 4, "left"), ("항목", name_w, "left"),
                           ("예상 확보", 10, "right"),
                           ("설명", 26, "left")]
                rows = [
                    (_table_row([
                        ("[x]" if c["name"] in state["analysis_selected"]
                         else "[ ]", 4, "left"),
                        (c["name"], name_w, "left"),
                        (human_size(c["size"]), 10, "right"),
                        (c["detail"], 26, "left")]), False, c["size"])
                    for c in items]
                if not items and not state["analysis_loading"]:
                    put(6, "  정리할 게 없어요. 깨끗합니다 🦥")
                footer = ("↑↓/jk 이동 · Enter 자세히 · 스페이스 선택 · "
                          "c 정리 · g 다시 분석 · Tab/숫자 탭 · q 종료")

            # 정렬 중인 열 헤더에 방향 화살표
            sort_col = {0: (0, "▲"), 1: ("크기", "▼"), 2: ("크기", "▲"),
                        3: ("수정일", "▼"), 4: ("수정일", "▲"),
                        5: ("종류", "▲"),
                        6: ("마지막 사용", "▲")}[state["sort"][tab]]
            columns = [
                (title + sort_col[1]
                 if (sort_col[0] == 0
                     and idx == (0 if tab == 1 else 2 if tab == 3 else 1))
                 or title == sort_col[0] else title, w, a)
                for idx, (title, w, a) in enumerate(columns)]
            log_rows = 6 if (state["busy"] or state["log"]) else 0
            list_top = 5
            list_bottom = height - 3 - log_rows
            put(list_top, "  " + _table_row(columns),
                curses.A_BOLD | curses.A_UNDERLINE)
            visible = max(1, list_bottom - list_top - 1)
            start = 0
            if cursor >= visible:
                start = cursor - visible + 1
            if not rows:
                put(list_top + 1, "  (항목 없음)")
            for offset, (text, is_trash, size) in enumerate(
                    rows[start:start + visible]):
                index = start + offset
                attr = curses.color_pair(1) if index == cursor else 0
                if index != cursor:
                    tier = size_tier(size)
                    if tier:
                        attr = curses.color_pair(3 + tier)
                        if tier == 3:
                            attr |= curses.A_BOLD
                    elif is_trash:
                        attr = curses.color_pair(2)
                marker = "> " if index == cursor else "  "
                put(list_top + 1 + offset, marker + text, attr)

            if state["confirm"] is not None:
                pending = state["confirm"]
                lines = pending["lines"]
                box_w = min(78, width - 4)
                visible_lines = min(len(lines), max(1, height - 12))
                box_h = visible_lines + (7 if lines else 6)
                box_h = min(box_h, height - 2)
                top = max(0, (height - box_h) // 2)
                left = max(0, (width - box_w) // 2)
                inner = box_w - 4
                border = curses.A_BOLD | curses.color_pair(3)
                put_at(top, left, "╭" + "─" * (box_w - 2) + "╮", border)
                for r in range(top + 1, top + box_h - 1):
                    put_at(r, left, "│" + " " * (box_w - 2) + "│", border)
                put_at(top + box_h - 1, left,
                       "╰" + "─" * (box_w - 2) + "╯", border)
                put_at(top + 1, left + 2,
                       _pad(pending["title"], inner),
                       curses.A_BOLD | curses.color_pair(3))
                put_at(top + 2, left + 2,
                       _pad(pending["message"], inner), curses.A_BOLD)
                if lines:
                    pending["scroll"] = min(
                        pending["scroll"],
                        max(0, len(lines) - visible_lines))
                    name_w = max(16, inner - 34)
                    for offset, (name, size, extra) in enumerate(
                            lines[pending["scroll"]:
                                  pending["scroll"] + visible_lines]):
                        tier = size_tier(size)
                        attr = curses.color_pair(3 + tier) if tier else 0
                        if tier == 3:
                            attr |= curses.A_BOLD
                        put_at(top + 4 + offset, left + 2,
                               _table_row([
                                   (name, name_w, "left"),
                                   (human_size(size), 10, "right"),
                                   (extra, 18, "left")]), attr)
                    if len(lines) > visible_lines:
                        put_at(top + box_h - 3, left + 2,
                               f"{pending['scroll'] + 1}–"
                               f"{min(len(lines), pending['scroll'] + visible_lines)}"
                               f" / {len(lines)}개 · j/k 스크롤",
                               curses.A_DIM)
                put_at(top + box_h - 2, left + 2,
                       "[y] 실행    [n/Esc] 취소", curses.A_BOLD)
            if state["detail"] is not None:
                detail = state["detail"]
                dlines = detail.get("items") or []
                box_w = min(82, width - 4)
                visible_lines = min(max(1, len(dlines)),
                                    max(1, height - 11))
                box_h = min(visible_lines + 7, height - 2)
                top = max(0, (height - box_h) // 2)
                left = max(0, (width - box_w) // 2)
                inner = box_w - 4
                border = curses.A_BOLD | curses.color_pair(3)
                put_at(top, left, "╭" + "─" * (box_w - 2) + "╮", border)
                for r in range(top + 1, top + box_h - 1):
                    put_at(r, left, "│" + " " * (box_w - 2) + "│", border)
                put_at(top + box_h - 1, left,
                       "╰" + "─" * (box_w - 2) + "╯", border)
                sel_size = sum(dlines[i][1] for i in detail["selected"]
                               if i < len(dlines))
                put_at(top + 1, left + 2,
                       _pad(f"{detail['name']} · 전체 "
                            f"{human_size(detail['size'])} · 선택 "
                            f"{len(detail['selected'])}개 "
                            f"{human_size(sel_size)}", inner),
                       curses.A_BOLD | curses.color_pair(3))
                put_at(top + 2, left + 2,
                       _pad(detail["detail"], inner))
                if detail["cursor"] >= detail["scroll"] + visible_lines:
                    detail["scroll"] = detail["cursor"] - visible_lines + 1
                if detail["cursor"] < detail["scroll"]:
                    detail["scroll"] = detail["cursor"]
                detail["scroll"] = min(
                    detail["scroll"],
                    max(0, len(dlines) - visible_lines))
                name_w = max(16, inner - 38)
                for offset, item in enumerate(
                        dlines[detail["scroll"]:
                               detail["scroll"] + visible_lines]):
                    name, size, extra = item[0], item[1], item[2]
                    index = detail["scroll"] + offset
                    tier = size_tier(size)
                    attr = curses.color_pair(3 + tier) if tier else 0
                    if tier == 3:
                        attr |= curses.A_BOLD
                    if index == detail["cursor"]:
                        attr = curses.color_pair(1)
                    put_at(top + 4 + offset, left + 2,
                           _table_row([
                               ("[x]" if index in detail["selected"]
                                else "[ ]", 4, "left"),
                               (name, name_w, "left"),
                               (human_size(size), 10, "right"),
                               (extra, 18, "left")]), attr)
                if len(dlines) > visible_lines:
                    put_at(top + box_h - 3, left + 2,
                           f"{detail['scroll'] + 1}–"
                           f"{min(len(dlines), detail['scroll'] + visible_lines)}"
                           f" / {len(dlines)}개 · j/k 스크롤",
                           curses.A_DIM)
                put_at(top + box_h - 2, left + 2,
                       "[스페이스] 선택  [A] 전체  [c] 선택한 것만 정리  "
                       "[Esc] 닫기", curses.A_BOLD)
            if state["notice"] is not None:
                notice = state["notice"]
                box_w = min(64, width - 4)
                box_h = 7
                top = max(0, (height - box_h) // 2)
                left = max(0, (width - box_w) // 2)
                inner = box_w - 4
                border = curses.A_BOLD | curses.color_pair(3)
                put_at(top, left, "╭" + "─" * (box_w - 2) + "╮", border)
                for r in range(top + 1, top + box_h - 1):
                    put_at(r, left, "│" + " " * (box_w - 2) + "│", border)
                put_at(top + box_h - 1, left,
                       "╰" + "─" * (box_w - 2) + "╯", border)
                put_at(top + 1, left + 2, _pad(notice["title"], inner),
                       curses.A_BOLD | curses.color_pair(3))
                put_at(top + 2, left + 2, _pad(notice["message"], inner),
                       curses.A_BOLD)
                put_at(top + 4, left + 2, _pad(notice["hint"], inner))
            loading_label = None
            if tab == 6 and state["analysis_loading"]:
                loading_label = ("분석 중", "지울 만한 것들을 찾고 있어요")
            elif tab == 2 and state["apps_loading"]:
                loading_label = ("앱 목록 불러오는 중",
                                 "앱 용량과 마지막 사용일을 확인하고 있어요")
            elif tab == 4 and state["docker_loading"]:
                loading_label = ("도커 불러오는 중",
                                 "이미지와 볼륨을 확인하고 있어요")
            elif tab == 5 and state["cache_loading"]:
                loading_label = ("캐시 불러오는 중",
                                 "캐시 폴더 용량을 재고 있어요")
            if loading_label and state["confirm"] is None \
                    and state["detail"] is None \
                    and state["notice"] is None:
                spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[int(time.time() * 8) % 10]
                box_w = min(64, width - 4)
                box_h = 7
                top = max(0, (height - box_h) // 2)
                left = max(0, (width - box_w) // 2)
                inner = box_w - 4
                border = curses.A_BOLD | curses.color_pair(3)
                put_at(top, left, "╭" + "─" * (box_w - 2) + "╮", border)
                for r in range(top + 1, top + box_h - 1):
                    put_at(r, left, "│" + " " * (box_w - 2) + "│", border)
                put_at(top + box_h - 1, left,
                       "╰" + "─" * (box_w - 2) + "╯", border)
                put_at(top + 1, left + 2,
                       _pad(f"{spinner} {loading_label[0]}", inner),
                       curses.A_BOLD | curses.color_pair(3))
                put_at(top + 2, left + 2,
                       _pad(loading_label[1], inner), curses.A_BOLD)
                put_at(top + 4, left + 2,
                       _pad("숫자 키로 다른 탭으로 갈 수 있어요", inner),
                       curses.A_DIM)
            if state["searching"] is not None:
                put(height - 2, f"검색: {state['searching']}▌  "
                                "(Enter 적용 · Esc 취소)", curses.A_BOLD)
            elif state["status"]:
                put(height - 2, state["status"])
            if log_rows:
                put(height - 3 - log_rows, "─ 로그 " + "─" * 40,
                    curses.A_DIM)
                for i, line in enumerate(state["log"][-(log_rows - 1):]):
                    put(height - 2 - log_rows + i, "  " + line,
                        curses.A_DIM)
            put(height - 1, footer, curses.A_DIM)
            stdscr.refresh()

            try:
                key = stdscr.get_wch()
            except curses.error:
                continue
            if isinstance(key, str) and len(key) == 1 and ord(key) < 256:
                key = ord(key)
            if not handle_key(key):
                break

    curses.wrapper(draw)
    if state["update_requested"]:
        print(f"Lazy Janitor {state['update']}로 업데이트합니다...")
        if run_self_update():
            exe = shutil.which("lazy-janitor")
            if exe:
                os.execv(exe, [exe, *sys.argv[1:]])
        print("업데이트를 마치지 못했습니다. 직접 실행해 보세요:")
        print("  brew update && brew upgrade lazy-janitor")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Lazy Janitor — 다운로드·휴지통·앱 정리")
    parser.add_argument("--root", default=str(Path.home() / "Downloads"))
    parser.add_argument("--recent-days", type=int, default=7)
    parser.add_argument("--trash-installer-days", type=int, default=30)
    parser.add_argument("--dry-run", action="store_true", help="미리보기만 출력")
    parser.add_argument("--apply", action="store_true", help="화면 없이 바로 정리")
    parser.add_argument("--undo", action="store_true", help="마지막 이동 되돌리기")
    parser.add_argument("--tui", action="store_true", help="터미널 UI (기본값)")
    parser.add_argument("--web", action="store_true", help="브라우저 UI")
    parser.add_argument("--version", action="store_true", help="버전 출력")
    parser.add_argument("--history", type=int, nargs="?", const=30,
                        metavar="N", help="최근 정리·삭제 내역 N건 출력")
    parser.add_argument("--update", action="store_true",
                        help="새 버전이 있으면 업데이트")
    parser.add_argument("--trash-dir", default=None)
    parser.add_argument("--app-dir", action="append", default=None)
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser()

    if args.history:
        for i in list_history(limit=args.history):
            print(f"{i['ts'][:16].replace('T', ' ')}  {i['category']:<14}  "
                  f"{i['name']}  {human_size(i['size'])}  {i['dest']}")
        return 0
    if args.version:
        print(f"Lazy Janitor {VERSION}")
        return 0
    if args.update:
        latest = check_for_update()
        if not latest:
            print(f"최신 버전입니다 ({VERSION})")
            return 0
        print(f"새 버전 {latest}로 업데이트합니다...")
        return 0 if run_self_update() else 1
    if args.undo:
        restored, failed = undo_last()
        print(f"{restored}개 되돌림, {len(failed)}개 실패")
        return 0
    if args.dry_run or args.apply:
        try:
            items = scan(root, exclude_recent_days=args.recent_days,
                         trash_installer_days=args.trash_installer_days)
        except PermissionError:
            print(f"다운로드 폴더 {PERMISSION_HINT}")
            return 1
        for item in items:
            dest = ("휴지통" if item["action"] == "trash"
                    else f"{DEST_ROOT_NAME}/{item['category']}/")
            print(f"{display_name(item['path'].name)} -> {dest}")
        print(f"대상 {len(items)}개")
        if args.apply and items:
            moved, failed = apply_plan(root, items)
            print(f"{len(moved)}개 정리 완료, {len(failed)}개 실패")
        return 0
    trash_dir = Path(args.trash_dir).expanduser() if args.trash_dir else None
    app_dirs = ([Path(p).expanduser() for p in args.app_dir]
                if args.app_dir else None)
    if args.web:
        run_web(root, trash_dir=trash_dir, app_dirs=app_dirs)
    else:
        run_tui(root, trash_dir=trash_dir, app_dirs=app_dirs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
