# CoreShell 도메인 어댑터 온보딩 규격 (`ADAPTER_SPEC`)

이 문서는 피넛(보험)에서 검증한 CoreShell 방어·검증·게이트 뼈대(`Core`) 위에 세무·법무·사규 등 다른 규정 도메인(`Shell`)을 붙일 때 필요한 최소 파일 세트와 통과 명령을 정의한다. Core 코드를 수정하지 않고 어댑터 데이터와 평가셋만으로 도메인을 교체하는 것이 원칙이다.

---

## 1. Core vs Shell 역할 경계

| 구분 | 포함 항목 | 도메인 변경 시 처리 |
|---|---|---|
| **Core (공통 유지)** | 원문 사실 검증(`fact_lock.py`), 저신뢰 거절(`router.py`), 서킷브레이커·Rate Limit·PII 마스킹(`api.py`), CI/CD 게이트(`promote.py`) | 수정하지 않고 그대로 재사용 |
| **Shell (도메인 교체)** | 일상어↔전문용어 사전, 면책·조건어 규칙, 함정 평가셋, 약관/규정 원문 DB 스키마 어댑터 | 새 도메인 파일로 교체 |

---

## 2. 새 도메인 최소 파일 세트 (3종 필수)

새 도메인을 온보딩하려면 아래 3종 파일을 준비하고 `backend/data/` 및 `mlops/lab/data/` 경로에 매핑한다.

| # | 파일 역할 | 피넛(보험) 기준 파일 | 필수 포함 내용 |
|---|---|---|---|
| 1 | **용어·상황 사전** | `backend/data/scenario_expansions.json`, `coverage_router.json` | 일상어 표현 → 도메인 전문 용어·조항 키워드 매핑, `none`(해당 없음) 클래스 및 `threshold`·`margin` 거절 기준 |
| 2 | **면책·조건어 규칙** | `backend/data/coverage_rules.json` | 지급·적용 제외 조건(`~에 한함`, `~는 제외`, `및/또는`), 필수 확인 서류, 원문 사실 검증 보호 대상(금액·기간·코드) |
| 3 | **함정 평가셋** | `mlops/lab/data/test.csv` (Group Split), 미지 60문항 + 무관 20문항 | ① 그룹 분리된 테스트셋(누수 0건), ② 면책 함정 문항, ③ 도메인 외 무관 질문(Abstain 검증용) |

### 작성 시 금지 사항
- 특정 사례·질병명·조항명을 통과시키기 위해 `if` 분기문을 Core 코드에 추가하지 않는다.
- 검색 순위에만 면책·예외 조항을 맡기지 않고, 핵심 면책 규칙은 항목별로 분리 부착한다.
- 정답셋을 만든 뒤 합격선을 낮춰 게이트를 통과시키지 않는다.

---

## 3. 자동 게이트 및 검증 명령

새 도메인 어댑터를 연결한 뒤, 배포 전 아래 순서로 검증을 통과해야 한다.

```bash
# 1. 서비스 API · 거절(Abstain) · 원문 사실 검증 단위 테스트
backend/.venv/bin/pytest backend/tests -q

# 2. MLOps 데이터 무결성 · Group Split · 치명 오류/거절률 게이트 차단 테스트
sh mlops/lab/scripts/stage_tree.sh "$PWD" /tmp/lab && (cd /tmp/lab && pytest -q)

# 3. 문서 기준 검사 (내부 경로·금지 문구·수치 표기 확인)
python3 _claude/문서도구/문구검사.py docs/ADAPTER_SPEC.md docs/VERIFICATION.md
```

### 승격 게이트 통과 기준 (`mlops/lab/promote.py`)
- **시드 회귀(Sanity Check)**: 동결 테스트셋 기준선 유지(참고 지표, 승격 단독 근거로 쓰지 않음)
- **일반화 성능**: 미지 문항 / Group Split 치명 오류율 상한 이하, 면책 누락률 기준 충족
- **무관 질문 거절(Abstain)**: 도메인 외 질문 거절률 하한 이상
- **운영 지연·메모리**: `p95 <= 150ms`, 서빙 메모리 `<= 1Gi`, 프로브 분리(`/startup`, `/ready`) 및 롤백 확인

---

## 4. ① 인코더 신호 규격 (도메인 중립)

① 인코딩 모듈은 일상어 질문을 ② 기계 코어가 읽는 신호로 압축한다. 담보(결론) 판정과 윤문은 하지 않는다.

**상태: 목표 규격이다. 아직 구현하지 않았다.** 지금 코드(`backend/shellcore/query_encoder.py`)는 아래 «지금 출력» 칸의 모양이고, `engine.py`에 연결돼 있지 않다. 라이브의 담보 찾기는 `ontology.py`와 `data/*.json`이 맡는다.

```json
{
  "intent": "unknown",
  "entities":    [{"surface": "손목", "type": "term"}],
  "constraints": [{"surface": "작년", "type": "time"}],
  "negations":   [{"surface": "수술"}],
  "abstain": false
}
```

예시 질문: «작년에 넘어져서 손목이 부러졌는데 수술은 안 했어요»(`entities`는 일부만 적었다).

| 필드 | 뜻 | Core가 지키는 것 | 어댑터(Shell)가 주는 것 | 지금 출력 |
|---|---|---|---|---|
| `intent` | 묻는 일의 종류 하나 | 어댑터 목록의 값 또는 `unknown`. 추측해서 채우지 않는다 | 의도 이름 목록과 표지 낱말 | 없음(새 필드) |
| `entities` | 질문이 말한 대상·사건 | `surface`는 질문에 있는 글자(조사만 뗌) | 종류(`type`) 목록. 없으면 `term` | `include_terms` |
| `constraints` | 시점·기간·수량 조건 | 원문 조각 그대로 둔다. 날짜 계산은 ② 몫 | 조건 표현의 정규식과 종류 | `timing_condition` |
| `negations` | 하지 않았거나 빼 달라고 한 것 | 같은 마디 안에서만 건다. `entities`에서 뺀다 | 부정 표지 | `exclude_terms` |
| `abstain` | 압축할 신호가 없음 | `entities`가 비면 `true` | - | `abstain` |

지키는 규칙

- 출력의 `surface`는 모두 질문의 부분 문자열이다. 도메인 전문용어나 결론(담보 이름, 지급 여부)을 만들어 넣지 않는다.
- 한 마디에서 뺀 말을 다른 마디에서 다시 말하면 `negations`에 두고, 지금의 `conflict_terms`처럼 따로 표시해 ②가 되묻기를 정하게 한다.
- `abstain`은 «신호가 없음»만 뜻한다. 도메인과 무관한 질문의 거절은 인코더 앞의 거절 게이트가 맡는다. 예: «오늘 날씨 어때»는 인코더만으로는 `abstain: false`다.
- 낱말·정규식·의도 목록은 어댑터 데이터(`backend/data/encoder_rules.json` 등)에만 둔다. Core 코드에 도메인 낱말을 쓰지 않는다.

구현할 때 확인할 것: 위 규칙의 단위 시험, 평가셋을 보지 않고 만든 어댑터 목록, 그리고 검색에 연결한 전후 점수. 지금 «일상어 40»의 Top-3은 3/40이고, 이 규격을 적는 것만으로 오르지 않는다.
