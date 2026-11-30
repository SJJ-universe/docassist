# 로컬 AI 도우미 (Edge 옆 칸 · 시험판)

서류 검토 보조 프로그램이 이 PC 안에서 정리한 값(행사명, 행사 기간, 참가 인원 등)을
신청 화면의 칸에 채워 주는 Edge 확장입니다. 값마다 근거 문서와 쪽, 짝짓기 확률을 보여 주고,
서류끼리 숫자가 맞지 않는 칸은 «확인 필요»로 표시합니다.

- 로그인, 개인정보 동의, 제출 버튼은 **담당자가 직접** 누릅니다. 도우미는 누르지 않습니다.
- 개인정보(현장 책임자 연락처 등)는 가림 처리되어 있어 빈칸으로 둡니다. 직접 입력하세요.
- 도우미는 이 PC의 프로그램(127.0.0.1)하고만 통신합니다. 자료가 밖으로 나가지 않습니다.
- **시험용 가상 신청 화면**에서만 씁니다. 다른 사이트 주소는 권한에 넣지 않았습니다.

## 설치 (처음 한 번)

1. 서류 검토 보조 프로그램을 실행합니다(바탕화면 실행 파일).
2. Edge 주소창에 `edge://extensions` 를 입력합니다.
3. 왼쪽 메뉴에서 **개발자 모드**를 켭니다.
4. **압축 풀린 확장 로드**를 누르고 이 `extension` 폴더를 고릅니다.
5. 도구 모음의 확장 단추(퍼즐 조각)에서 **로컬 AI 도우미** 옆 고정 표시를 눌러 둡니다.

## 연결 (프로그램을 새로 켤 때마다)

1. 서류 검토 보조 화면 아래 **자세히**를 펼치고 **확장 연결 → 연결 번호 받기**를 누릅니다.
2. 도구 모음의 **로컬 AI 도우미**를 누르면 화면 옆 칸이 열립니다.
3. 6자리 번호를 넣고 **연결**을 누릅니다. 번호는 5분 동안 한 번만 쓸 수 있습니다.

## 쓰는 법

1. 시험용 신청 화면을 엽니다: `http://127.0.0.1:8765/mock/apply`
2. 옆 칸에서 검토 건을 고르고 **신청 자료 불러오기**를 누릅니다.
   불러온 서류, 추출한 값, 근거 쪽, 칸 짝짓기 확률이 나옵니다.
3. **화면 칸 채우기**를 누릅니다. 결과는 채움 / 확인 필요 / 빈칸 / 첨부 없음 숫자로 나옵니다.
4. 화면에서 점선으로 표시된 칸과 그 아래 안내 문구를 확인합니다.
   - 확인 필요: 서류끼리 값이 다릅니다(예: «확인 필요 · 배치표는 150명 기준»).
   - 빈칸 유지: 확신이 낮거나 개인정보라 비워 두었습니다. 직접 입력합니다.
   - 첨부 없음: 그 서류가 제출 서류에 없습니다. 파일을 직접 첨부합니다.
5. 내용을 확인한 뒤 **제출은 담당자가 직접** 누릅니다. 채운 칸, 근거 쪽, 시각은 입력 기록으로
   이 PC에 저장됩니다(외부 전송 0건).

## 이런 안내가 나오면

| 안내 | 할 일 |
| --- | --- |
| 프로그램이 꺼져 있습니다 | 바탕화면의 서류 검토 보조 실행 파일을 연 뒤 다시 누릅니다. |
| 연결이 끊겼습니다 | 프로그램을 다시 켠 경우입니다. 검토 화면에서 새 번호를 받아 다시 연결합니다. |
| 이 화면에는 채울 수 없습니다 | 시험용 신청 화면을 연 탭을 앞에 두고 다시 누릅니다. |
| 연결 시도가 너무 많습니다 | 1분 기다린 뒤 새 번호로 다시 연결합니다. |

## 권한과 그 이유

| 권한 | 이유 |
| --- | --- |
| `sidePanel` | 신청 화면 옆에 도우미 칸을 엽니다. |
| `storage` | 프로그램 주소와 고른 검토 건을 기억합니다. 연결 정보는 브라우저를 닫으면 지워지는 저장소에만 둡니다. |
| `scripting` | 담당자가 단추를 누를 때만 지금 보고 있는 신청 화면에 채우기 기능을 넣습니다. 모든 사이트에 늘 들어가지 않습니다. |
| `http://127.0.0.1/*` | 이 PC에서 도는 서류 검토 보조 프로그램과 시험용 신청 화면에만 접속합니다. |

쓰지 않는 권한: 방문 기록, 모든 사이트 접근, 쿠키, 다운로드, 탭 목록 전체 읽기(`tabs`)는 요청하지 않습니다.

---

## Developer notes (English)

- Files: `manifest.json` (MV3), `background.js` (opens the side panel on the toolbar button),
  `sidepanel.html|css|js` (UI and engine calls), `content.js` (scan and fill, injected on demand),
  `icons/`.
- Engine API: `POST /pair` (code -> token), then `X-DA-Token` on `/api/autofill/*`
  (`cases`, `cases/{id}`, `match`, `files/{doc_id}`, `log`). See `docassist/routes_autofill.py`.
- `host_permissions: ["http://127.0.0.1/*"]` covers every port of 127.0.0.1 in Chromium
  (8765 in use, 8773 in the end-to-end test, which verifies tab URL access and script injection).
- Safety: `content.js` sets values with the native setter and fires only `input` and `change`.
  `tests/test_s2b_extension_static.py` fails if it ever presses buttons or sends forms.
- Preview without the side panel: open `chrome-extension://<id>/sidepanel.html?engine=http://127.0.0.1:8765`
  in a tab; it then fills the most recently used page tab.
