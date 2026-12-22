# 🦥 Lazy Janitor

게으른 관리인. 맥의 다운로드 폴더, 휴지통, 앱, 도커, 캐시를 가끔
몰아서 정리하는 작은 TUI 앱이다.

실행하면 먼저 **분석** 화면이 떠서 지울 만한 것들을 예상 확보
용량순으로 보여준다. 항목을 골라 한 번에 정리하거나, Enter로
자세히 보고 항목별로 골라서 정리할 수 있다.

![분석 화면](docs/screenshot-analysis.svg)

![분석 상세 보기](docs/screenshot-detail.svg)

## 설치

```sh
brew install hunchulchoi/tap/lazy-janitor
lazy-janitor
```

시작할 때 새 버전을 확인해 있으면 모달로 알리고, `U`를 누르면
brew로 업데이트한 뒤 다시 실행한다. `lazy-janitor --update`로도
업데이트할 수 있고, `LAZY_JANITOR_NO_UPDATE_CHECK=1`이면 확인하지
않는다.

## 탭

| 탭 | 내용 |
|---|---|
| `0` 분석 | 휴지통 30일 지난 항목, 오래된 설치파일, 큰 캐시, 개발 캐시(npm·gradle·pip·brew 등), Xcode DerivedData, 도커 prune 가능 용량, 오래 안 쓴 앱을 찾아 예상 확보 용량과 함께 보여준다 |
| `1` 다운로드 | `~/Downloads` 파일을 종류별 폴더(`_정리/문서` 등)로 정리. 최근 7일 파일은 기본 제외, 30일 지난 설치파일은 휴지통으로 |
| `2` 휴지통 | 크기순 목록, 30일 지난 것만/전체 비우기 |
| `3` 앱 | 크기·마지막 사용일순 목록. 관련 파일까지 정식 삭제(brew cask 앱은 `brew uninstall`), 관리자 암호 재시도 |
| `4` 히스토리 | SQLite에 기록된 정리·삭제 내역 |
| `5` 도커 | 이미지·볼륨 목록과 선택 삭제, `p` prune, `P` 전체 prune. 사용 중이라 실패하면 강제 삭제 여부를 묻는다 |
| `6` 캐시 | `~/Library/Caches`와 `~/.cache`를 용량순으로 보여주고 선택 삭제 |

![다운로드 탭](docs/screenshot-downloads.svg)

## 키 조작

| 키 | 동작 |
|---|---|
| `0`~`6`, Tab | 탭 이동 |
| `↑` `↓`, `j` `k` | 이동 |
| 스페이스 | 선택 / 해제 |
| `A` | 전체 선택 / 해제 |
| Enter | (분석) 자세히 보기, (다운로드) 정리 실행 |
| `c` | (분석) 선택 항목 정리 |
| `d` / `D`(`x`) | 삭제(휴지통으로) / 영구·강제 삭제 |
| `e` / `E` | 휴지통 30일 지난 것만 / 전체 비우기 |
| `p` / `P` | (도커) prune / 전체 prune |
| `u` | 마지막 이동 되돌리기 |
| `U` | 새 버전 확인·업데이트 |
| `g` | 새로고침 |
| `/` | 검색 (Enter 적용, Esc 해제) |
| `s` | 정렬 전환 (이름·크기·날짜·종류·안 쓴 지 오래된순) |
| `q` | 종료 (확인 모달) |

- 삭제·정리 전에는 대상 목록과 총 용량을 모달로 보여주고 확인받는다.
- 작업 중에는 아래에 로그가 뜨고, 끝나면 결과를 알려준다.
- 한글 입력 상태에서도 같은 물리 키로 동작한다(ㅇ=d, ㄹ=f, ㄴ=s 등).
- 크기가 10MB 이상이면 노랑, 100MB 이상이면 자홍, 1GB 이상이면
  빨강으로 표시된다.
- 이동 기록은 `~/Library/Application Support/LazyJanitor/`에
  JSON(되돌리기용)과 SQLite(히스토리 탭용)로 남는다. 영구 삭제와
  휴지통 비우기는 되돌릴 수 없다.

## 권한

휴지통 등을 읽으려면 터미널 앱에 전체 디스크 접근 권한이 필요하다.
권한이 없으면 안내가 뜨고, `o`를 누르면 시스템 설정의 해당 화면이
열린다. 설정에서 터미널(Terminal, iTerm 등)을 추가해 켠 뒤 터미널을
다시 시작하면 된다.

## 개발

의존성 없는 Python 3 표준 라이브러리만 쓴다.

```sh
python3 lazy_janitor.py            # TUI (기본값)
python3 lazy_janitor.py --web      # 브라우저 UI
python3 lazy_janitor.py --dry-run  # 다운로드 정리 미리보기
python3 -m pytest tests/
./build.sh                         # dist/Lazy Janitor.app 번들 생성
```
