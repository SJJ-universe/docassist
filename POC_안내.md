# 공공 AX 컨설팅(PoC) 2026 결과물 안내

이 저장소는 «서류 검토 보조(DocAssist) 0.5.0»의 코드입니다. 2026년 공공 AX 컨설팅(PoC) 과정에서 만들었고,
2026. 11. 25. 기준 코드 한 벌(커밋 기록 제외)을 올렸습니다.

## 개발 목적

- 제출 서류를 규정·기준 문서와 항목별로 대조하는 수작업을 줄이는 것
- 서류를 직원 PC 밖으로 보내지 않고(127.0.0.1), 판정마다 근거 서류와 쪽을 보여 주는 것
- 날짜·금액·인원·서류 유무는 코드 규칙이 계산하고, 문장으로 판단할 항목만 소형 로컬 언어 모델이 읽는 것
- 확신이 낮은 항목은 ‘판단 유보’로 담당자에게 넘기고, 최종 판단은 담당자가 하는 것

## 업무 흐름

1. 기준 문서 넣기 → 확인항목 제안 → 담당자 확인·수정 → 적용
2. 검토할 서류 묶음 넣기 → 자동 분류 → 문서 추출 → 근거 색인 → 기준 판정 → 의견 초안
3. 판단 유보 항목에 담당자 판단 입력 → 검토의견서 확정(HWPX·PDF)

## 저장소에 넣지 않은 것

- 판정 모델 파일(GGUF, 약 2.5GB), llama.cpp 실행 파일, kordoc의 node_modules
- 실제 서류, 개인정보, 기관 내부 자료, 키·비밀번호
- 예시 기준과 예시 사례, 평가 세트는 모두 지어낸 가상 자료입니다(samples/).

## 재현 순서

README.md의 «Run (development)»와 docs/EVALUATION.md 3장을 따릅니다.

```powershell
pip install -r requirements.txt
cd vendor/kordoc; npm install; cd ../..
python -m samples.make_samples        # 가상 예시 서류 묶음
python -m docassist                   # http://127.0.0.1:8765
python -m pytest                      # 자동 시험
python -m samples.make_eval_set       # 가상 평가 세트 20건
python tools/evaluate.py run --set samples/out/eval --rules-only --label check --out docs/eval
```

모델 파일 없이 실행하면 규칙 항목은 그대로 판정하고, 문장 판단 항목은 ‘판단 유보’로 표시합니다.

## 문의

기관 PM(장성주)
