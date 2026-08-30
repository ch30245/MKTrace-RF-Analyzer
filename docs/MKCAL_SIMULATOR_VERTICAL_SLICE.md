# MKCal Simulator Vertical Slice

## 범위와 안전 경계

이 구현은 기존 A007 MKTrace UI와 동작을 유지하면서 최상위 `MKTrace / MKCal` 탭을 추가한다. MKCal은 현재 `FakeNetworkAnalyzerAdapter`만 생성하며 VISA, SCPI, 소켓, 실제 Network Analyzer 또는 E-Cal 모듈에 접근하는 코드가 없다.

- 실제 장비 상태 변경 없음
- 외부 API, 플러그인, 서비스 또는 새 패키지 없음
- 고객 측정 데이터 접근 없음
- 생성되는 raw standard와 verification 결과에는 `simulated` 증거 표기가 포함됨
- host-side correction solver는 구현하지 않음

## 구조

- `mkcal/models.py`: calibration 설정, 장비 identity/firmware, sweep, calibration kit, raw standard, solver 증거, verification, audit, CalSet 스키마
- `mkcal/adapter.py`: vendor-neutral `NetworkAnalyzerAdapter`, E-Cal protocol 경계, deterministic fake adapter
- `mkcal/workflow.py`: validation, acquisition, abort/error restore, verification gate, save/apply 상태 머신
- `mkcal/solver.py`: host-side solver 추상 인터페이스. 이 단계에는 concrete algorithm이 없음
- `mkcal/storage.py`: 기존 파일을 write target으로 사용하지 않는 append-only CalSet 버전 저장소
- `mkcal/ui.py`: Setup / Cal Kit, E-Cal, SOLT / Unknown Thru, TRL, LRM, Verification, CalSet Library UI

`LRRM`과 `multiline TRL`은 method 모델과 UI 확장 지점만 예약되어 있으며 지원 capability에는 포함되지 않는다.

## 상태 전이와 fail-closed 규칙

정상적인 analyzer-resident simulator 흐름은 다음과 같다.

`idle -> validated -> acquiring -> ready-for-verification -> verified -> saved -> applied`

- acquisition 시작 전에 adapter state snapshot을 저장한다.
- acquisition 성공, abort, error 모두에서 snapshot을 복원한다.
- verification 중에도 state를 snapshot/restore한다.
- apply error가 발생하면 apply 직전 state로 복원하고 `failed`로 전환한다.
- verification 통과 전에는 save와 apply가 모두 거부된다.
- apply는 verification을 통과하고 immutable version으로 저장된 CalSet만 허용한다.
- host-side apply는 독립 검증된 error terms가 없으면 거부된다. 현재 simulator workflow는 solver를 실행하지 않으므로 이 경로는 의도적으로 잠겨 있다.
- E-Cal UI는 adapter capability와 구체적인 E-Cal protocol 객체가 동시에 있을 때만 활성화된다.

## CalSet 기록

각 JSON version은 다음을 포함한다.

- analyzer manufacturer/model/serial/firmware
- ports, frequency grid, power, IFBW, averaging
- calibration-kit name/version/connector/standard definitions
- simulated raw standard measurements
- solver provider/version/status 또는 error terms 자리
- verification metrics/limits/result/evidence
- validation, acquisition, verification, save audit entries

동일한 CalSet name을 다시 저장하면 `v001`, `v002`처럼 새 record가 생성된다. 이전 JSON은 수정하거나 덮어쓰지 않는다.

## 테스트

```powershell
python -m unittest discover -s tests -v
```

테스트는 E-Cal/SOLT/TRL/LRM 상태 전이, validation, abort/error/apply-error 복구, verification 실패 gate, host-side solver gate, CalSet versioning과 필수 저장 field, 기존 MKTrace 회귀 동작을 포함한다.

## 실제 장비 단계 전에 필요한 별도 승인과 검증

현재 구현으로 실제 장비를 연결해서는 안 된다. 다음 항목은 독립 검토와 명시적 사용자 승인 이후의 별도 단계다.

1. Vendor별 analyzer driver와 E-Cal protocol의 명령 근거, capability 탐지, firmware matrix 검증
2. channel/trigger/sweep/correction/active CalSet를 포함한 완전한 state snapshot 및 abort/error restore 시험
3. timeout, OPC, error queue, transport interruption, emergency abort 시험
4. 실제 standard 연결 순서, 잘못된 연결 방지, port mapping과 isolation 시험
5. SOLT/Unknown Thru, TRL, LRM 및 향후 LRRM/multiline TRL solver의 문헌 근거, 독립 구현 검토, traceable golden-vector 비교
6. verification standard, acceptance limit, measurement uncertainty와 traceability 승인
7. analyzer identity/firmware/sweep 조건 불일치 시 CalSet compatibility 차단 검증
8. 실제 장비에서 CalSet install/apply 전후 상태 및 rollback 확인
