# RV32IM Assembler

RISC-V RV32IM과 Zicsr 명령을 raw binary로 변환하는 단일 파일 어셈블러입니다. 라벨과 상수를 해석하고, 의사 명령을 확장하며, 메모리 배치와 즉시값 범위를 검사합니다. Python 3.10 이상에서 외부 패키지 없이 실행할 수 있습니다.

## 빠른 시작

프로젝트 루트에서 실행합니다.

```shell
# 예제 4개 빌드
python tools/build_examples.py

# 기본 테스트
python -m unittest discover -s tests -v

# 단일 파일 어셈블
python assembler.py "base/어셈블러 동작확인 예제/asm_example1.s" -o build/asm_example1.bin
```

`.bin`은 기계어 바이트를 담은 실행 이미지이고, `.lst`는 주소·기계어·원본 소스·심볼 테이블을 담은 리스팅입니다.

## 지원 기능

| 구분 | 지원 범위 |
| --- | --- |
| 실제 명령 | RV32I 40개, M 확장 8개, Zicsr 6개, `mret`, `wfi`: 총 56개 |
| 의사 명령 | `li`, `la`, `mv`, `nop`, `not`, `neg`, 점프·분기·CSR 별칭 |
| 영역 | `.text`, `.data`, `.bss`와 영역 간 전환 |
| 심볼 | 전방·후방 라벨, `.equ`, `.globl`/`.global`, 기본 심볼 5개 |
| 데이터 | `.byte`, `.half`, `.word`, `.ascii`, `.asciz`, `.space`, `.align` |
| 피연산자 | ABI 레지스터, CSR 이름/번호, 문자·문자열, 정수 수식 |
| 오류 검사 | 미정의·중복 심볼, 즉시값 범위, 정렬, 피연산자 개수, 미지원 문법 |

전체 명령 목록과 확장 규칙은 [구현 문서](docs/implementation.md)에 정리되어 있습니다. 링킹·재배치, ELF 출력, 실수·원자·압축 명령, 매크로는 지원하지 않습니다.

## 명령행 사용법

```text
python assembler.py SOURCE [-o OUTPUT.bin] [-l OUTPUT.lst] [--no-listing] [--check]
```

| 옵션 | 동작 |
| --- | --- |
| `SOURCE` | UTF-8 어셈블리 입력 파일 |
| `-o`, `--output` | 바이너리 경로. 생략하면 입력 파일의 확장자를 `.bin`으로 변경 |
| `-l`, `--listing` | 리스팅 경로. 생략하면 바이너리와 같은 이름의 `.lst` 생성 |
| `--no-listing` | 리스팅 생성 생략 |
| `--check` | 전체 검증을 수행하고 파일 저장은 생략 |

성공 시 종료 코드 0, 실패 시 1을 반환합니다. 오류에는 파일명과 행 번호가 포함됩니다. 어셈블 오류가 있으면 출력 파일을 새로 만들거나 교체하지 않으므로 기존 출력이 있는 경우 종료 코드를 확인해야 합니다.

## 메모리 배치

| 항목 | 주소 또는 계산 방식 |
| --- | --- |
| `TEXT_START` | `0x00010000`, text 시작과 진입 주소 |
| `_data_start` | text 끝을 16바이트 경계로 올린 주소 |
| `_bss_start` | data 끝을 16바이트 경계로 올린 주소 |
| `_bss_end` | bss 예약 영역 끝 |
| `_stack_top` | `0x00040000` |

바이너리는 `text + 0 패딩 + data` 순서의 리틀엔디언 이미지입니다. BSS는 주소와 크기만 계산하며 파일에 포함하지 않습니다. BSS를 사용하는 프로그램은 시작 코드에서 해당 영역을 초기화해야 합니다.

`li`는 값에 따라 4바이트 또는 8바이트로 확장됩니다. `la`는 항상 8바이트이며 첫 `auipc`의 PC를 기준으로 주소를 계산합니다. 단일 피연산자 `jal label`은 `jal ra, label`로 확장합니다.

## 예제와 검증

| 예제 | 주요 기능 | 바이너리 크기 |
| --- | --- | ---: |
| `asm_example1.s` | 스톱워치, 버튼·타이머 인터럽트 | 716바이트 |
| `asm_example2.s` | 반응 시간 측정, mtime, HEX·UART | 796바이트 |
| `asm_example3.s` | VGA 공 이동, 충돌·색·속도, 더블 버퍼링 | 884바이트 |
| `asm_example4.s` | UART 명령 셸, LED·HEX·SW·타이머 | 2,380바이트 |

기본 테스트 17개와 독립 디코더·실행 엔진 테스트 8개가 통과했습니다. 원본 예제 4개는 수정 없이 어셈블되며, 장치 모델을 사용한 실행 검증을 포함합니다. 실제 CPUlator UI에서의 실행은 아직 검증하지 않았습니다. 상세 결과와 모델의 범위는 [검증 문서](docs/validation.md)에서 확인할 수 있습니다.

독립 실행 검증에는 선택적 의존성이 필요합니다. 어셈블러 자체와 기본 테스트에는 필요하지 않습니다.

```shell
python -m pip install -r requirements-validation.txt
python tools/validate_runtime.py
```

## 프로젝트 구성

```text
assembler.py                  파서, 주소 배치, 인코더, CLI
base/                         원본 어셈블리 예제
build/                        생성된 바이너리와 리스팅
tests/test_assembler.py        인코딩·문법·오류·CLI 테스트
tools/build_examples.py        예제 일괄 빌드
tools/validate_runtime.py      Capstone·Unicorn 독립 검증
requirements-validation.txt   선택적 검증 의존성
```

## 문서

- [구현 구조와 명령 인코딩](docs/implementation.md)
- [설계 과정과 문제 해결](docs/process.md)
- [검증 결과](docs/validation.md)
- [CPUlator 사용법](docs/cpulator.md)
