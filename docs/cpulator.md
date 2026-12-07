# CPUlator 사용법

생성한 raw binary를 [CPUlator RISC-V DE10-Lite](https://cpulator.01xz.net/?sys=rv32-de10-lite)에 로드하여 실행하는 방법입니다. 실제 CPUlator UI에서의 실행은 아직 검증하지 않았습니다.

## 빌드와 로드

```shell
python tools/build_examples.py
```

1. CPUlator에서 실행을 멈춥니다.
2. Memory 창의 오른쪽 위 버튼으로 파일 로드·저장 사이드바를 엽니다.
3. 파일 형식을 **Raw**로 선택하고 시작 주소를 `00010000`으로 지정합니다.
4. **Load from file**을 눌러 `build/asm_exampleN.bin`을 선택합니다.
5. Registers 창에서 `pc` 값을 `00010000`으로 설정합니다.
6. Disassembly 창에서도 `00010000`으로 이동해 첫 기계어를 대응하는 `.lst`와 비교합니다.
7. 실행을 계속하고 장치 동작을 확인합니다.

Raw 형식은 메모리 바이트를 그대로 읽으므로 Element size와 Radix 설정은 적용되지 않습니다. 로드 주소와 파일 선택 절차는 [CPUlator 공식 문서의 메모리 로드 설명](https://cpulator.01xz.net/doc/#memory)에 나와 있습니다.

`.bin`은 ELF 파일이 아니므로 **Load ELF Executable**메뉴를 사용하지 않습니다. 다른 예제로 전환할 때는 실행을 멈추고 보드 상태를 초기화한 뒤 새 파일을 로드하고 PC를 다시 설정합니다.

## 예제별 조작

| 예제 | 입력 | 기대 동작 |
| --- | --- | --- |
| 스톱워치 | KEY0 | 시간 증가 시작·정지 |
| 스톱워치 | KEY1 | 정지하고 00:00.00으로 초기화 |
| 반응 시간 | KEY0으로 시작 후 LEDR9 점등 뒤 KEY0 | HEX와 UART에 반응 시간 출력 |
| 반응 시간 | 준비 중 KEY0 | FAIL 표시 |
| 공 튀기기 | SW2-0 | 이동 속도 변경 |
| 공 튀기기 | KEY0 / KEY1 | 색 변경 / 튕김 횟수 초기화 |
| 명령 셸 | UART 명령 입력 | LED·HEX·스위치·타이머 제어 |

KEY 입력은 버튼을 눌렀다 뗄 때 에지가 발생합니다.

명령 셸의 입력 예:

```text
HELP
LED 0x155
HEX 1234
SW
TIMER 500
TIMER 0
```

## 기계어 확인

프로그램을 멈춘 상태에서 Disassembly의 주소와 기계어를 `.lst`와 비교합니다. `li`와 `la`는 여러 명령으로 확장될 수 있으므로 확장된 줄까지 확인합니다.

CPUlator의 **Compile and Load**는 자체 GNU 도구로 소스를 다시 컴파일합니다. 이 프로젝트의 출력을 확인할 때는 생성한 `.bin`을 직접 로드합니다. GNU 도구는 의사 명령의 확장 길이를 다르게 선택할 수 있어 두 결과의 주소 배치가 항상 같지는 않습니다.
