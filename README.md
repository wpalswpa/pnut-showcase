# 피넛(pnut) 쇼케이스

일상어로 다친 상황을 물으면 확인할 보험 담보, 약관 쪽수, 보장이 안 되는 조건, 병원 서류를 보여 주는 오픈 베타 서비스입니다.

- 오픈 베타: [p11.axcamp.com](https://p11.axcamp.com/) (로그인과 보험증권 업로드 없이 쓸 수 있습니다)
- 이 저장소는 비공개 개발 저장소 `main`의 커밋 `cc55ae2`(2026-12-26)에서 핵심 코드만 골라 그대로 옮긴 것입니다. 파일 내용은 고치지 않았습니다.
- 약관 DB, 평가 문항 원문, 운영 설정은 넣지 않았습니다. 그래서 이 저장소만으로는 서비스가 실행되지 않습니다.
- 개인 프로젝트입니다. 약관 수집과 DB, 질문 분류와 검색, 답변 검증, 학습과 배포를 혼자 맡았습니다.

## 무엇을 풀었나

사람이 쓰는 말("발목이 부러져서 수술했어요")과 약관의 말("골절수술비", "상해수술비 특약")이 다릅니다. 그래서 질문을 맞는 담보로 잇는 검색 품질과, 화면 문장이 약관 원문과 어긋나지 않게 하는 검증이 핵심이었습니다.

## 엔진 CoreShell: 검증하는 뼈대와 보험 자료를 나눔

CoreShell은 피넛의 엔진 이름입니다. 어느 규정 문서에도 쓰는 검증 부분을 Core, 보험에만 맞는 사전과 규칙을 Shell이라고 부릅니다.

| 구분 | 하는 일 | 파일 |
|---|---|---|
| Core | 원문에 없는 금액·기간·질병코드를 찾는 검증 | [backend/shellcore/fact_lock.py](backend/shellcore/fact_lock.py) |
| Core | 확신이 낮거나 '해당 없음'이 가까우면 담보를 고르지 않음 | [backend/shellcore/router.py](backend/shellcore/router.py) |
| Core | 보험과 무관한 문맥을 앞에서 거름(낱말 목록 [context_words_v2.json](backend/data/context_words_v2.json)은 평가셋을 보지 않고 공개 말뭉치에서 골랐습니다) | [backend/shellcore/context_filter.py](backend/shellcore/context_filter.py) |
| Core | 요청 제한, 반복 실패 때 장애 알림 | [backend/shellcore/guard.py](backend/shellcore/guard.py) |
| Shell | 담보별 지급·면책 규칙과 담보 이름 표현 | [backend/data/coverage_rules.json](backend/data/coverage_rules.json) |
| Shell | 일상어 상황을 담보 후보로 펼치는 사전 | [backend/data/scenario_expansions.json](backend/data/scenario_expansions.json) |

특정 질문을 통과시키려고 코드에 분기를 넣지 않고, 고칠 일은 Shell 자료에서 고칩니다. 다른 규정 문서로 옮길 때 바꿀 파일은 [docs/ADAPTER_SPEC.md](docs/ADAPTER_SPEC.md)에 정해 두었습니다.

## 검색 품질을 어떻게 쟀나

- 공개 보험 FAQ에서 처음 보는 질문 148개를 골라 고칠 때 보는 절반(dev 74)과 판정용 절반(test 74)으로 나눴습니다. 비슷한 질문이 양쪽에 갈라지지 않도록 묶어서 나눕니다: [mlops/eval/split_unseen.py](mlops/eval/split_unseen.py), [mlops/eval/unseen_split_rules.json](mlops/eval/unseen_split_rules.json)
- 실손의료비 문항이 오른 것을 전체 개선으로 읽지 않도록 실손의료비와 정액담보(진단비·수술비처럼 정해진 금액을 주는 담보)를 따로 셉니다: [mlops/eval/scoreboard.py](mlops/eval/scoreboard.py)
- 결과와 측정 조건은 [docs/RESULTS.md](docs/RESULTS.md)에 있습니다.

## 배포 기준

자료나 모델이 바뀌면 다시 학습해 평가를 남기고, 기준에 못 미치면 배포하지 않습니다. 주제 묶음 단위 시험의 치명 오류율 상한과 무관 질문 거절률 하한도 기준에 들어 있습니다: [mlops/lab/promote.py](mlops/lab/promote.py), [mlops/contracts/release_gate.py](mlops/contracts/release_gate.py)

## MCP 서버

MCP(Model Context Protocol)는 AI가 외부 도구를 불러 쓰는 표준 방식입니다. 외부 AI 도구가 웹 화면과 같은 API로 담보를 찾고, 자신이 쓴 문장을 원문 검증에 넘길 수 있습니다. MCP 서버는 요청을 전달하기만 하고 따로 판단하지 않습니다: [mcp/pnut_mcp_server.py](mcp/pnut_mcp_server.py)

## 파일

```
backend/shellcore/   Core 검증·거절·문맥 필터·요청 보호
backend/data/        Shell 자료(담보 규칙, 상황 사전)
backend/tests/       위 코드의 시험
mcp/                 MCP 서버와 시험
mlops/eval/          처음 보는 질문 나누기, 평가 결과표, 지표
mlops/lab/           배포 판정(promote)
mlops/contracts/     릴리스 검사
docs/                CoreShell 어댑터 규격, 결과 정리
```
