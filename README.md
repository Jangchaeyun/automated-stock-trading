# Automated Stock Trading

한국투자증권(KIS) Open API를 쓰는 **개인용 국내주식 자동매매 웹앱**입니다.  
모의투자와 실전을 한 앱에서 분리 운영하고, 실전 주문은 다층 안전장치(환경 스위치 · 당일 승인 · 확인 문구 · 무인 모드) 뒤에만 나갑니다.

> 투자 권유가 아닙니다. 신호·백테스트·자동매매 결과는 참고용이며, 손실을 포함한 책임은 사용자에게 있습니다.

---

## 왜 만들었나

- **실전 API를 붙이되**, 실수로 주문이 나가지 않도록 승인·한도·복구를 코드로 강제하고 싶었습니다.
- **예수금에 맞춰** 종목당 금액·전략을 자동 제안하는 UX(「알아서 모드」)를 넣고 싶었습니다.
- 서버가 재시작돼도 **켜 둔 자동매매·미확정 주문**을 안전하게 이어받도록 설계했습니다.

---

## 주요 기능

| 영역 | 내용 |
|---|---|
| 계좌 | 모의 / 실전 분리, KIS 키 Fernet 암호화 저장, 잔고·보유·실현손익 |
| 전략 | 이평·RSI·MACD 등 규칙 조합, 손절·익절, 매매 시간창 |
| 자동매매 | 주기 실행 루프, 종목 자동 선정(시총 상위 후보), 잔고 맞춤 주문 |
| 실전 안전 | `.env` 실주문 스위치 → 당일 매도→매수 승인 → 자동매매 확인 문구 → (선택) 무인 모드 |
| 분석 | 백테스트, 성과·일일 리포트, 텔레그램/웹 알림 |
| 운영 | 재시작 복구, DB 백업·정리, Docker/HTTPS 배포 |

---

## 기술 스택

- **Backend:** Python 3 · FastAPI · SQLAlchemy 2 · SQLite · Pydantic Settings · pytest
- **Frontend:** React 18 · Vite · lightweight-charts
- **Broker:** 한국투자증권 Open API (모의·실전), 브로커 Protocol로 교체 가능
- **Ops:** PowerShell 로컬 스크립트 · Docker Compose · Caddy(HTTPS)

---

## 아키텍처 한눈에

```mermaid
flowchart TB
  UI[React / Vite UI] -->|HTTP + 세션 쿠키| API[FastAPI]
  API --> SVC[services]
  SVC --> DB[(SQLite)]
  SVC --> GATE[live_gate 실전 문]
  SVC --> LOOP[auto_trader 주기 루프]
  SVC --> BROKER[brokers.kis]
  BROKER --> KIS[한국투자증권 Open API]
  LOOP --> CYCLE[trading.run_cycle]
  CYCLE --> GATE
  CYCLE --> BROKER
```

자세한 흐름·모듈 역할은 [docs/아키텍처.md](docs/아키텍처.md)를 보세요.

---

## 디렉터리

```
backend/
  api/          # HTTP 라우터 (얇은 계층)
  services/     # 도메인 로직 (주문·게이트·자동매매·추천…)
  brokers/      # 증권사 어댑터 (Protocol + KIS 구현)
  models/       # SQLAlchemy 테이블
  database/     # 세션·마이그레이션성 초기화
  tests/        # pytest
frontend/src/
  pages/        # 화면
  components/   # 공통 UI
  services/     # API·실시간 클라이언트
docs/           # 배포·아키텍처
scripts/        # 로컬 백그라운드 시작/중지
```

---

## 로컬에서 실행

1. `.env.example`을 복사해 `.env`를 만들고 값을 채웁니다.  
   **실전 키·`CREDENTIAL_KEY`·실주문 스위치는 저장소에 넣지 마세요** (`.gitignore`에 `.env` 포함).
2. 백엔드·프론트를 켭니다.

```powershell
.\scripts\background.ps1 start
.\scripts\background.ps1 status
.\scripts\background.ps1 stop
```

| 서비스 | 기본 주소 |
|---|---|
| Backend | http://127.0.0.1:8000 |
| Frontend | http://127.0.0.1:5173 |
| API docs | `.env`에서 `API_DOCS_ENABLED=true`일 때만 `/docs` |

테스트:

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
```

---

## 실전 주문 안전장치 (핵심 설계)

주문이 나가려면 **아래를 모두** 통과해야 합니다.

1. **환경 스위치** — `TRADING_MODE=live` + `LIVE_TRADING_ENABLED=true` + 실전 KIS 키  
2. **당일 승인** — 한국 시각 기준 하루만 유효, **매도 승인 후 매수 승인**  
3. **자동매매** — 매도 자동 → 매수 자동 순, 각각 확인 문구  
4. **무인 모드(선택)** — 한 번 허용하면 서버가 당일 게이트·자동매매를 유지. 해제/긴급 중지 시 자동매매도 끔  
5. **한도** — 1회 금액 · 최대 보유 · 하루 매수 · 최대 투자 · 잔고 맞춤(예비금) · 가격 급변 차단  
6. **복구** — 전송 중 서버 다운 시 `sending` → 결과 확인 필요로 바꾸고 신규 주문 중지

코드 진입점: `backend/services/live_gate.py`, `backend/services/trading.py`, `backend/services/recovery.py`

---

## 중요한 환경 변수

| 항목 | 의미 |
|---|---|
| `ORDER_BROKER=local\|kis` | 로컬 모의체결 vs KIS 주문 |
| `TRADING_MODE` / `LIVE_TRADING_ENABLED` | 실전 계좌·실주문 허용 |
| `KIS_*` / `KIS_LIVE_*` | 모의·실전 API 키 |
| `MAX_INVEST_AMOUNT` / `LIVE_MAX_INVEST_AMOUNT` | 모의·실전 최대 투자 한도 |
| `CREDENTIAL_KEY` | DB에 저장한 KIS 키 암·복호화. 바꾸면 기존 키를 못 읽음 |

예산·추천·「알아서 모드」는 **증권사 예수금**을 공통 기준으로 씁니다. 화면의 「주문 가능 금액」과 숫자가 다를 수 있습니다.

---

## 문서

- [아키텍처](docs/아키텍처.md) — 계층, 사이클, 게이트, 데이터 모델
- [배포 가이드](docs/배포_가이드.md) — Docker · HTTPS · Render · 운영 주의
- [.env.example](.env.example) — 환경 변수 목록

## 클라우드 배포 (요약)

- **VPS + Docker Compose:** [docs/배포_가이드.md](docs/배포_가이드.md) (Caddy HTTPS)
- **Render Blueprint:** 저장소 루트 `render.yaml` — Dashboard에서 Blueprint로 연결  
  (`Dockerfile`이 UI+API를 한 서비스로 빌드). 무료 플랜은 디스크·슬립 제한이 있어 **실전 자동매매 상시 운영용은 VPS를 권장**합니다.
- CI: `.github/workflows/ci.yml` (pytest)

---

## 포트폴리오에서 보면 좋은 포인트

1. **실전 사고 방지**를 API/서비스 계층에서 강제하는 게이트 설계  
2. **브로커 Protocol**로 증권사 구현을 서비스와 분리  
3. **계정 ContextVar**로 멀티 계정 루프·KIS 호출 스코프 분리  
4. **잔고 맞춤 + 자동 선정**으로 소액 계좌에서도 고가주 오매수를 줄임  
5. **재시작 복구·긴급 중지·idempotent 주문** 등 운영 관점 처리  
6. UI/API/로그 메시지를 **한국어**로 맞춰 실제 사용 흐름을 우선

---

## 라이선스 / 주의

개인 학습·포트폴리오용 프로젝트입니다.  
로컬 PC와 서버에서 **같은 계좌 자동매매를 동시에 켜지 마세요.**
