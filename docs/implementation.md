# 구현 세부

## 구조와 주소 배치

`assembler.py`는 Python 표준 라이브러리만 사용합니다. 라이브러리로도 사용할 수 있습니다.

```python
from assembler import assemble

result = assemble("li a0, 42\nloop: j loop", "example.s")
binary = result.image
listing = result.listing
loop_address = result.symbols["loop"].value
```

1. 소스를 행별로 파싱하여 원본 행, 영역, 라벨, 연산자, 피연산자를 `Statement`에 저장합니다.
2. 영역별 위치 카운터로 주소와 크기를 배정합니다. 소스에서 영역을 전환해도 같은 영역의 내용을 이어 붙입니다.
3. `li`의 크기와 전방 상수 참조가 안정될 때까지 배치를 반복합니다.
4. 확정된 심볼을 사용해 명령과 데이터를 인코딩합니다.
5. 모든 소스 검증이 끝난 뒤 `.lst`와 `.bin`을 저장합니다.

명령 인코딩 단계는 한 번 수행합니다. 주소 배치 단계는 전방 참조에 따른 크기 변동 때문에 반복할 수 있습니다. 반복 상태를 감지하거나 128회를 넘으면 순환 의존 오류를 냅니다. `.equ`의 직접·간접 순환도 별도로 검사합니다.

| 심볼 | 값 |
| --- | --- |
| `TEXT_START` | `0x00010000` |
| `_data_start` | `align16(TEXT_START + text_size)` |
| `_bss_start` | `align16(_data_start + data_size)` |
| `_bss_end` | `_bss_start + bss_size` |
| `_stack_top` | `0x00040000` |

위 심볼은 재정의할 수 없습니다. `_start`는 일반 라벨이며, 실제 진입점은 파일 첫 바이트인 `0x00010000`입니다. `.globl`은 심볼 테이블에 `G`를 기록하고 정의 여부를 검증합니다. 링크나 진입점 재배치는 수행하지 않습니다.

파일 크기는 `_data_start - TEXT_START + data_size`입니다. text 끝부터 data 시작까지 0을 채웁니다. data 뒤에서 bss 시작까지의 패딩과 bss 본체는 파일에 기록하지 않습니다. 각 영역이 보드 SDRAM 끝인 `0x04000000`을 넘으면 오류입니다. 스택과 프로그램의 충돌 여부를 정적으로 판단하지는 않습니다.

## 문법

`#` 주석은 문자열·문자 리터럴 바깥에서만 시작합니다. 쉼표 구분 역시 따옴표와 괄호를 고려하므로 `','`, `"a,b#c"`, `(1 << IRQ)`를 처리할 수 있습니다. 레지스터와 심볼은 대소문자를 구분하고 명령·지시어는 소문자로 정규화합니다. UTF-8 BOM도 허용합니다.

라벨/상수 이름은 `[A-Za-z_.][A-Za-z0-9_.]*`입니다. 숫자는 10진수, `0x` 16진수, `0b` 2진수와 부호를 지원합니다. 문자 상수는 1바이트여야 합니다. 문자열은 UTF-8로 저장하고 `\n`, `\r`, `\t`, `\b`, `\0`, `\\`, `\"` 등을 처리합니다.

수식은 `+ - ~ * / // % << >> & ^ |`와 괄호를 지원합니다. 곱셈/나눗셈, 덧셈/뺄셈, 시프트, AND, XOR, OR 순의 일반적인 우선순위를 사용합니다. 나눗셈은 0 방향으로 버리고 나머지는 그 몫을 기준으로 구합니다. 시프트 수식의 이동량은 0~63입니다. 임의 코드를 실행하는 `eval()`은 사용하지 않습니다.

`.`는 현재 행의 주소를 뜻합니다. 분기·점프의 숫자 피연산자는 바이트 오프셋입니다. 심볼이 포함되면 수식의 값을 절대 대상 주소로 보고 현재 PC를 뺍니다. 예를 들어 `j -4`, `j label`, `j .-4`를 지원합니다. 이미 두 라벨의 차이로 계산한 오프셋 수식은 이 규칙상 다시 PC를 빼므로 분기 피연산자로 사용하지 않습니다.

## 실제 명령 56개

| 분류 | 명령 |
| --- | --- |
| R, RV32I 10개 | `add sub sll slt sltu xor srl sra or and` |
| R, M 8개 | `mul mulh mulhsu mulhu div divu rem remu` |
| I 연산 9개 | `addi slti sltiu xori ori andi slli srli srai` |
| I 로드/점프 6개 | `lb lh lw lbu lhu jalr` |
| S 3개 | `sb sh sw` |
| B 6개 | `beq bne blt bge bltu bgeu` |
| U/J 3개 | `lui auipc jal` |
| 시스템 3개 | `ecall ebreak fence` |
| CSR/특권 8개 | `csrrw csrrs csrrc csrrwi csrrsi csrrci mret wfi` |

인코딩은 32비트 정수를 구성한 후 `struct.pack('<I', word)`로 기록합니다. CSR 이름은 `mstatus mie mtvec mscratch mepc mcause mtval mip mhartid`를 지원합니다. 그 외에는 0~4095 숫자 CSR 주소를 받습니다.

| 항목 | 검사 범위 |
| --- | --- |
| I/S 즉시값 | -2048~2047 |
| 명령 시프트 | 0~31 |
| B 오프셋 | -4096~4094, 짝수 |
| J 오프셋 | -1048576~1048574, 짝수 |
| U 즉시값 | -524288~1048575, 20비트 표현 |
| CSR uimm | 0~31 |
| `li`, `.word` | -2147483648~4294967295 |
| `.byte` | -128~255 |
| `.half` | -32768~65535 |

`.half`, `.word`, 명령 주소는 각각 2·4·4바이트 정렬을 검사합니다. B/J 오프셋 인코딩은 2바이트 배수를 허용하지만 RV32IM 실제 실행에서 명령 목표 주소는 4바이트 정렬이어야 합니다. `fence`는 피연산자 없는 형태만 지원합니다.

메모리 피연산자는 `offset(base)`이며 `(base)`는 오프셋 0입니다. `jalr rd, base, imm`, `jalr base`도 허용합니다.

## 의사 명령

| 소스 | 확장 |
| --- | --- |
| `li rd, imm` | signed32 값이 12비트 범위면 `addi rd,zero,imm`, 아니면 `lui` + `addi` |
| `la rd, target` | 대상-PC를 이용한 `auipc` + `addi`, 항상 8바이트 |
| `mv`, `not`, `neg` | `addi ... 0`, `xori ... -1`, `sub rd,zero,rs` |
| `nop`, `ret` | `addi zero,zero,0`, `jalr zero,0(ra)` |
| `j`, `call`, `jal label` | `jal zero,label`, `jal ra,label`, `jal ra,label` |
| `jr rs` | `jalr zero,0(rs)` |
| `beqz bnez bltz bgez` | 대상 레지스터를 `zero`와 비교 |
| `bgtz blez` | `zero`를 대상 레지스터와 비교 |
| `bgt ble bgtu bleu` | 두 레지스터를 뒤집어 `blt bge bltu bgeu` |
| `csrr` | `csrrs rd,csr,zero` |
| `csrw csrs csrc` | `csrrw csrrs csrrc`의 rd를 zero로 지정 |
| `csrwi csrsi csrci` | `csrrwi csrrsi csrrci`의 rd를 zero로 지정 |

`li`의 32비트 비트 패턴은 부호 있는 값으로 정규화합니다. 따라서 `li rd,0xffffffff`는 -1을 넣는 한 명령입니다. 두 명령 확장에서는 `hi=(value+0x800)>>12`, `lo=value-(hi<<12)`를 사용하며 lo가 0이어도 두 번째 명령을 생략하지 않습니다. `la`는 두 명령 모두 첫 `auipc` 주소를 기준으로 계산합니다.

단일 피연산자 `jal label`은 `ra`에 복귀 주소를 저장하므로 `ret`과 짝을 이루는 서브루틴 호출에 사용할 수 있습니다.

## 지시어와 출력

`.bss`는 `.space`, `.align`으로만 저장 공간을 예약할 수 있습니다. 심볼 정의와 영역 전환은 허용하지만 초기값 데이터와 명령은 거부합니다. `.space`와 `.align`의 패딩은 text/data에서 0바이트로 기록합니다. `.align k`는 절대 주소를 `2**k`에 정렬합니다. `.asciz`의 여러 문자열은 각각 NUL로 끝납니다.

리스팅은 주소, 8자리 기계어, 원본 소스를 기록합니다. 의사 명령의 모든 확장 명령을 표시합니다. 데이터와 0 패딩, BSS 예약 영역도 표시하고 끝에 이름순 심볼 테이블을 붙입니다. 영역 표기는 T/D/B, 상수와 기본 심볼은 `=`입니다.

각 출력 파일은 같은 폴더의 임시 파일에 쓴 뒤 `os.replace()`로 교체합니다. 두 파일의 교체는 하나의 트랜잭션이 아니므로 파일시스템 오류가 두 번째 저장 시 발생하면 리스팅과 바이너리의 생성 시점이 달라질 수 있습니다. 모든 어셈블 오류는 저장 전에 처리합니다. 입력·바이너리·리스팅 경로가 겹치면 거부합니다.

## 제외 기능과 참고 자료

링킹·재배치, ELF 출력, 실수·원자·압축 명령, `.section`, 매크로, `.include`, `%hi/%lo`, 숫자 지역 라벨, 세미콜론으로 묶은 여러 명령은 지원하지 않습니다. 알려지지 않은 명령/지시어는 오류입니다.

- 인코딩 참고: [RISC-V ISA 공식 문서](https://docs.riscv.org/reference/isa/)
- 명령 문법 참고: [RISC-V Assembly Programmer's Manual](https://github.com/riscv-non-isa/riscv-asm-manual)
- 로드/디버깅 참고: [CPUlator 공식 문서](https://cpulator.01xz.net/doc/)
