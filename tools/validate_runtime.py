"""Independent RV32 execution and decoding checks using Unicorn and Capstone.

Install optional dependencies with requirements-validation.txt, then run this file.
This is a deterministic device model, not a substitute for CPUlator UI testing.
"""

from collections import deque
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import capstone
    import unicorn as u
    from unicorn import riscv_const as r
except ImportError as exc:
    raise SystemExit("Install optional dependencies: python -m pip install -r requirements-validation.txt") from exc

from assembler import assemble, TEXT_START  # noqa: E402

LED = 0xFF200000
HEX = 0xFF200020
KEY = 0xFF200050
SW = 0xFF200040
UART = 0xFF201000
TIMER = 0xFF202000
MTIME = 0xFF202100
VGA = 0xFF203020
SEG = [0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F]


def display(number, digits=4):
    return sum(SEG[int(digit)] << (8 * i) for i, digit in enumerate(f"{number:0{digits}d}"[::-1]))


class Machine:
    """Real Unicorn instruction execution with small, scripted board peripherals."""

    def __init__(self, example=None, source=None):
        if example:
            path = next((ROOT / "base").rglob(f"asm_example{example}.s"))
            source = path.read_text(encoding="utf-8")
        self.result = assemble(source)
        self.cpu = u.Uc(u.UC_ARCH_RISCV, u.UC_MODE_RISCV32)
        for start, size in ((0, 0x04000000), (0x08000000, 0x20000),
                            (0x09000000, 0x4000), (0xFF200000, 0x4000)):
            self.cpu.mem_map(start, size)
        self.cpu.mem_write(TEXT_START, self.result.image)
        self.cpu.reg_write(r.UC_RISCV_REG_PC, TEXT_START)
        self.mmio = {}
        self.key = 0
        self.switches = 0
        self.time = 0
        self.front, self.back = 0x08000000, 0x03F00000
        self.swaps = 0
        self.output = bytearray()
        self.input = deque()
        self.irqmask = 0
        self.cpu.hook_add(u.UC_HOOK_MEM_READ, self.read_device, begin=0xFF200000, end=0xFF203FFF)
        self.cpu.hook_add(u.UC_HOOK_MEM_WRITE, self.write_device, begin=0xFF200000, end=0xFF203FFF)
        self.cpu.hook_add(u.UC_HOOK_CODE, self.platform_csr,
                          begin=TEXT_START, end=TEXT_START + self.result.text_size - 1)

    def platform_csr(self, cpu, address, size, _):
        # Unicorn masks implementation-specific mie[31:16]. CPUlator uses those
        # bits for board IRQs. Model this one platform CSR; other CSR instructions
        # and mret still execute in Unicorn. Decode only emitted 32-bit words.
        word = self.result.instructions.get(address, 0)
        funct3 = (word >> 12) & 7
        if word & 0x7F != 0x73 or word >> 20 != 0x304 or funct3 == 0:
            return
        rs1, rd = (word >> 15) & 31, (word >> 7) & 31
        value = rs1 if funct3 & 4 else cpu.reg_read(r.UC_RISCV_REG_X0 + rs1)
        old = self.irqmask
        operation = funct3 & 3
        if operation == 1: self.irqmask = value
        elif operation == 2: self.irqmask |= value
        elif operation == 3: self.irqmask &= ~value
        if rd: cpu.reg_write(r.UC_RISCV_REG_X0 + rd, old)
        cpu.reg_write(r.UC_RISCV_REG_PC, address + 4)

    def address(self, name): return self.result.symbols[name].value

    def read_word(self, address):
        if isinstance(address, str): address = self.address(address)
        return int.from_bytes(self.cpu.mem_read(address, 4), "little")

    def write_word(self, address, value):
        if isinstance(address, str): address = self.address(address)
        self.cpu.mem_write(address, (value & 0xFFFFFFFF).to_bytes(4, "little"))

    def read_device(self, cpu, access, address, size, value, _):
        if address == KEY + 12: value = self.key
        elif address == SW: value = self.switches
        elif address == UART: value = 0x8000 | self.input.popleft() if self.input else 0
        elif address == UART + 4: value = 0x10000
        elif address == MTIME: value = self.time & 0xFFFFFFFF
        elif address == MTIME + 4: value = self.time >> 32
        elif address == VGA: value = self.front
        elif address == VGA + 4: value = self.back
        elif address == VGA + 12: value = 0  # Swap completes immediately in this model.
        else: value = self.mmio.get(address, 0)
        cpu.mem_write(address, value.to_bytes(size, "little"))

    def write_device(self, cpu, access, address, size, value, _):
        self.mmio[address] = value
        if address == KEY + 12: self.key &= ~value
        elif address == UART: self.output.append(value & 255)
        elif address == VGA + 4: self.back = value
        elif address == VGA and value == 1:
            self.front, self.back = self.back, self.front
            self.swaps += 1

    def run_until(self, condition, limit=1_000_000, skip_first=False):
        reached = False
        steps = 0

        def stop(cpu, address, size, _):
            nonlocal reached, steps
            if (steps or not skip_first) and condition(address):
                reached = True
                cpu.emu_stop()
            steps += 1

        hook = self.cpu.hook_add(u.UC_HOOK_CODE, stop)
        try:
            self.cpu.emu_start(self.cpu.reg_read(r.UC_RISCV_REG_PC), 0, count=limit)
        finally:
            self.cpu.hook_del(hook)
        if not reached:
            pc = self.cpu.reg_read(r.UC_RISCV_REG_PC)
            raise AssertionError(f"execution did not reach condition within {limit} instructions; PC={pc:08X}")

    def run_to(self, label, skip_first=False):
        target = self.address(label)
        self.run_until(lambda pc: pc == target, skip_first=skip_first)

    def interrupt(self, irq):
        status = self.cpu.reg_read(r.UC_RISCV_REG_MSTATUS)
        assert status & 8, "global interrupts are disabled"
        assert self.irqmask & (1 << irq), "IRQ is masked"
        previous = self.cpu.reg_read(r.UC_RISCV_REG_PC)
        self.cpu.reg_write(r.UC_RISCV_REG_MEPC, previous)
        self.cpu.reg_write(r.UC_RISCV_REG_MCAUSE, 0x80000000 | irq)
        # Machine-mode trap entry: MPP=M, MPIE=old MIE, MIE=0.
        self.cpu.reg_write(r.UC_RISCV_REG_MSTATUS, (status & ~0x1888) | 0x1880)
        self.cpu.reg_write(r.UC_RISCV_REG_PC, self.cpu.reg_read(r.UC_RISCV_REG_MTVEC) & ~3)
        self.run_until(lambda pc: pc == previous)

    def command(self, text):
        self.input.extend((text + "\n").encode("ascii"))
        self.run_to("MAIN_LOOP", skip_first=True)


class IndependentTests(unittest.TestCase):
    def test_capstone_decodes_every_original_instruction(self):
        decoder = capstone.Cs(capstone.CS_ARCH_RISCV, capstone.CS_MODE_RISCV32)
        for number in range(1, 5):
            machine = Machine(number)
            decoded = list(decoder.disasm(machine.result.image[:machine.result.text_size], TEXT_START))
            self.assertEqual(len(decoded), len(machine.result.instructions))
            self.assertTrue(all(insn.size == 4 for insn in decoded))
            for insn in decoded:
                self.assertEqual(int.from_bytes(insn.bytes, "little"), machine.result.instructions[insn.address])

    def test_real_opcodes_have_expected_capstone_mnemonics(self):
        decoder = capstone.Cs(capstone.CS_ARCH_RISCV, capstone.CS_MODE_RISCV32)
        groups = [
            ("add sub sll slt sltu xor srl sra or and mul mulh mulhsu mulhu div divu rem remu", "a0,a1,a2"),
            ("addi slti sltiu xori ori andi", "a0,a1,-16"),
            ("slli srli srai", "a0,a1,7"),
            ("lb lh lw lbu lhu jalr", "a0,-16(sp)"),
            ("sb sh sw", "a0,-16(sp)"),
            ("beq bne blt bge bltu bgeu", "a0,a1,8"),
            ("lui auipc", "a0,0x12345"), ("jal", "a0,8"),
            ("ecall ebreak fence mret wfi", ""),
            ("csrrw csrrs csrrc", "a0,mstatus,a1"),
            ("csrrwi csrrsi csrrci", "a0,mstatus,7"),
        ]
        checked = 0
        for names, args in groups:
            for name in names.split():
                with self.subTest(instruction=name):
                    result = assemble(name + " " + args)
                    insn = next(decoder.disasm(result.image[:4], TEXT_START))
                    self.assertEqual(insn.mnemonic, name)
                    checked += 1
        self.assertEqual(checked, 56)

    def test_li_la_and_multiply_divide_execution(self):
        machine = Machine(source="""li a0,0x12345fff
li a1,0xffffffff
li a2,0x80000000
li a3,0x7fffffff
la a4,data
lw a5,(a4)
li t0,-7
li t1,3
div s0,t0,t1
rem s1,t0,t1
mulh s2,t0,t1
divu s3,t0,t1
done:j done
.data
data:.word 0xCAFEBABE
""")
        machine.run_to("done")
        expected = {"A0": 0x12345FFF, "A1": 0xFFFFFFFF, "A2": 0x80000000,
                    "A3": 0x7FFFFFFF, "A4": machine.address("data"), "A5": 0xCAFEBABE,
                    "S0": 0xFFFFFFFE, "S1": 0xFFFFFFFF, "S2": 0xFFFFFFFF, "S3": 1431655763}
        for name, value in expected.items():
            self.assertEqual(machine.cpu.reg_read(getattr(r, "UC_RISCV_REG_" + name)), value)

    def test_pc_relative_bit_boundaries_execute_to_expected_address(self):
        # One instruction only: verify the engine's PC without fetching at the
        # destination. This checks scattered B/J bits independently of the encoder.
        for mnemonic, offsets in (("beq a0,a0,", (-4096, -2048, -4, 4, 2048, 4092)),
                                   ("jal ra,", (-65536, -4096, -4, 4, 2048, 4096, 1048572))):
            for offset in offsets:
                with self.subTest(mnemonic=mnemonic, offset=offset):
                    machine = Machine(source=mnemonic + str(offset))
                    machine.cpu.emu_start(TEXT_START, 0xFFFFFFFF, count=1)
                    self.assertEqual(machine.cpu.reg_read(r.UC_RISCV_REG_PC), TEXT_START + offset)
                    if mnemonic.startswith("jal"):
                        self.assertEqual(machine.cpu.reg_read(r.UC_RISCV_REG_RA), TEXT_START + 4)

    def test_stopwatch_interrupts_rollover_pause_and_reset(self):
        machine = Machine(1)
        machine.run_to("IDLE")
        self.assertEqual(machine.mmio[HEX], display(0))
        machine.key = 1
        machine.interrupt(18)
        self.assertEqual(machine.read_word("RUNNING"), 1)
        self.assertEqual(machine.mmio[LED], 1)
        machine.interrupt(16)
        self.assertEqual(machine.read_word("CENTIS"), 1)
        for name, value in (("CENTIS", 99), ("SECONDS", 59), ("MINUTES", 99)):
            machine.write_word(name, value)
        machine.interrupt(16)
        self.assertEqual([machine.read_word(n) for n in ("CENTIS", "SECONDS", "MINUTES")], [0, 0, 0])
        machine.key = 1; machine.interrupt(18)
        machine.interrupt(16)
        self.assertEqual(machine.read_word("CENTIS"), 0)
        machine.write_word("CENTIS", 55)
        machine.key = 2; machine.interrupt(18)
        self.assertEqual(machine.read_word("CENTIS"), 0)
        self.assertEqual(machine.read_word("RUNNING"), 0)

    def test_reaction_timer_success_and_early_failure(self):
        machine = Machine(2)
        machine.run_to("WAIT_START")
        self.assertIn(b"Press KEY0", machine.output)
        machine.key = 1
        machine.time = 0xFFFFFF00  # Deliberately cross the 32-bit mtime boundary.
        machine.run_to("WAIT_DELAY")
        machine.time += machine.cpu.reg_read(r.UC_RISCV_REG_S1)
        machine.run_to("WAIT_REACT")
        self.assertEqual(machine.mmio[LED], 0x200)
        machine.time += 123 * 50000
        machine.key = 1
        machine.run_to("ROUND")
        self.assertIn(b"Reaction time: 123 ms", machine.output)
        self.assertEqual(machine.mmio[HEX], display(123))
        self.assertEqual(machine.mmio[LED], 0)
        machine.run_to("WAIT_START")
        machine.key = 1
        machine.run_to("WAIT_DELAY")
        machine.key = 1  # No elapsed time; an early second release must fail.
        machine.run_to("ROUND")
        self.assertIn(b"FAIL: too early!", machine.output)
        self.assertEqual(machine.mmio[HEX], 0x71770638)

    def test_bouncing_ball_pixels_speed_color_collision_and_swap(self):
        machine = Machine(3)
        machine.run_to("MAIN_LOOP")
        self.assertEqual(bytes(machine.cpu.mem_read(0x09000081, 7)), b"BOUNCE:")
        machine.switches = 7  # speed = 8
        machine.key = 1  # next color = green
        machine.run_to("MAIN_LOOP", skip_first=True)
        self.assertEqual(machine.cpu.reg_read(r.UC_RISCV_REG_S1), 48)
        self.assertEqual(machine.cpu.reg_read(r.UC_RISCV_REG_S2), 38)
        self.assertEqual(machine.cpu.reg_read(r.UC_RISCV_REG_S8), 8)
        self.assertEqual(machine.cpu.reg_read(r.UC_RISCV_REG_S7), 1)
        pixel = machine.front + (38 << 9) + (48 << 1)
        self.assertEqual(bytes(machine.cpu.mem_read(pixel, 2)), b"\xe0\x07")
        for _ in range(18): machine.run_to("MAIN_LOOP", skip_first=True)
        self.assertGreater(machine.cpu.reg_read(r.UC_RISCV_REG_S6), 0)
        self.assertLessEqual(machine.cpu.reg_read(r.UC_RISCV_REG_S1), 152)
        self.assertLessEqual(machine.cpu.reg_read(r.UC_RISCV_REG_S2), 112)
        machine.key = 2
        machine.run_to("MAIN_LOOP", skip_first=True)
        self.assertEqual(machine.cpu.reg_read(r.UC_RISCV_REG_S6), 0)
        self.assertEqual(machine.swaps, 21)

    def test_shell_help_led_hex_switch_timer_and_errors(self):
        machine = Machine(4)
        machine.run_to("MAIN_LOOP")
        machine.command("help")
        self.assertIn(b"commands: HELP", machine.output)
        machine.command("LED 0x155")
        self.assertEqual(machine.mmio[LED], 0x155)
        machine.command("HEX 1234")
        self.assertEqual(machine.mmio[HEX], display(1234))
        machine.switches = 0x155
        machine.command("SW")
        self.assertIn(b"SW9-0 = 0x155 (341)", machine.output)
        machine.command("TIMER 500")
        ticks = 500 * 50000 - 1
        self.assertEqual(machine.mmio[TIMER + 8], ticks)
        self.assertEqual(machine.mmio[TIMER + 12], ticks >> 16)
        self.assertEqual(machine.mmio[TIMER + 4], 7)
        machine.interrupt(16)
        self.assertEqual(machine.mmio[LED], 0x355)
        machine.interrupt(16)
        self.assertEqual(machine.mmio[LED], 0x155)
        machine.command("TIMER 0")
        self.assertEqual(machine.mmio[TIMER + 4], 8)
        self.assertIn(b"timer stopped", machine.output)
        machine.command("invalid")
        self.assertIn(b"unknown command: invalid", machine.output)
        machine.command("LED nope")
        self.assertIn(b"usage: LED", machine.output)


if __name__ == "__main__":
    print(f"Unicorn {u.__version__}; Capstone {capstone.__version__}", flush=True)
    unittest.main(verbosity=2)
