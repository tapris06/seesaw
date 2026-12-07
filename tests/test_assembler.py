"""Run with: python -m unittest discover -s tests -v"""

import contextlib
import io
from pathlib import Path
import struct
import tempfile
import unittest

from assembler import AssemblyError, TEXT_START, assemble, expression, main

ROOT = Path(__file__).resolve().parents[1]


def words(source):
    return list(assemble(source).instructions.values())


class EncodingTests(unittest.TestCase):
    # Fixed reference words, checked separately by Capstone and Unicorn.
    def test_all_56_real_instructions(self):
        cases = {
            "add a0,a1,a2": 0x00C58533, "sub a0,a1,a2": 0x40C58533,
            "sll a0,a1,a2": 0x00C59533, "slt a0,a1,a2": 0x00C5A533,
            "sltu a0,a1,a2": 0x00C5B533, "xor a0,a1,a2": 0x00C5C533,
            "srl a0,a1,a2": 0x00C5D533, "sra a0,a1,a2": 0x40C5D533,
            "or a0,a1,a2": 0x00C5E533, "and a0,a1,a2": 0x00C5F533,
            "mul a0,a1,a2": 0x02C58533, "mulh a0,a1,a2": 0x02C59533,
            "mulhsu a0,a1,a2": 0x02C5A533, "mulhu a0,a1,a2": 0x02C5B533,
            "div a0,a1,a2": 0x02C5C533, "divu a0,a1,a2": 0x02C5D533,
            "rem a0,a1,a2": 0x02C5E533, "remu a0,a1,a2": 0x02C5F533,
            "addi a0,a1,-16": 0xFF058513, "slti a0,a1,-16": 0xFF05A513,
            "sltiu a0,a1,-16": 0xFF05B513, "xori a0,a1,-16": 0xFF05C513,
            "ori a0,a1,-16": 0xFF05E513, "andi a0,a1,-16": 0xFF05F513,
            "slli a0,a1,7": 0x00759513, "srli a0,a1,7": 0x0075D513,
            "srai a0,a1,7": 0x4075D513,
            "lb a0,-16(sp)": 0xFF010503, "lh a0,-16(sp)": 0xFF011503,
            "lw a0,-16(sp)": 0xFF012503, "lbu a0,-16(sp)": 0xFF014503,
            "lhu a0,-16(sp)": 0xFF015503, "jalr a0,-16(sp)": 0xFF010567,
            "sb a0,-16(sp)": 0xFEA10823, "sh a0,-16(sp)": 0xFEA11823,
            "sw a0,-16(sp)": 0xFEA12823,
            "beq a0,a1,8": 0x00B50463, "bne a0,a1,8": 0x00B51463,
            "blt a0,a1,8": 0x00B54463, "bge a0,a1,8": 0x00B55463,
            "bltu a0,a1,8": 0x00B56463, "bgeu a0,a1,8": 0x00B57463,
            "lui a0,0x12345": 0x12345537, "auipc a0,0x12345": 0x12345517,
            "jal a0,8": 0x0080056F, "ecall": 0x00000073,
            "ebreak": 0x00100073, "fence": 0x0FF0000F,
            "csrrw a0,mstatus,a1": 0x30059573, "csrrs a0,mstatus,a1": 0x3005A573,
            "csrrc a0,mstatus,a1": 0x3005B573,
            "csrrwi a0,mstatus,7": 0x3003D573, "csrrsi a0,mstatus,7": 0x3003E573,
            "csrrci a0,mstatus,7": 0x3003F573,
            "mret": 0x30200073, "wfi": 0x10500073,
        }
        self.assertEqual(len(cases), 56)
        for source, expected in cases.items():
            with self.subTest(source=source): self.assertEqual(words(source), [expected])

    def test_document_encoding_examples(self):
        self.assertEqual(words("sw t0,8(sp)"), [0x00512423])
        self.assertEqual(words("li sp,_stack_top"), [0x00040137, 0x00010113])
        self.assertEqual(words("li t0,0x12345fff"), [0x123462B7, 0xFFF28293])
        self.assertEqual(words("li t0,0xFF200000"), [0xFF2002B7, 0x00028293])

    def test_li_boundaries_and_sign_extension(self):
        cases = {
            "-2048": [0x80000293], "2047": [0x7FF00293],
            "2048": [0x000012B7, 0x80028293],
            "-2049": [0xFFFFF2B7, 0x7FF28293],
            "0xffffffff": [0xFFF00293],
            "0x80000000": [0x800002B7, 0x00028293],
            "0x7fffffff": [0x800002B7, 0xFFF28293],
            "4096": [0x000012B7, 0x00028293],
        }
        for value, expected in cases.items():
            with self.subTest(value=value): self.assertEqual(words("li t0," + value), expected)

    def test_la_uses_auipc_address(self):
        self.assertEqual(words("la t0,item\n.data\nitem:.word 0"), [0x00000297, 0x01028293])
        result = assemble("first:nop\n.space 4092\nla t0,first")
        self.assertEqual(list(result.instructions.values())[-2:], [0xFFFFF297, 0x00028293])

    def test_all_pseudo_expansions(self):
        cases = {
            "nop": "addi x0,x0,0", "mv a0,a1": "addi a0,a1,0",
            "not a0,a1": "xori a0,a1,-1", "neg a0,a1": "sub a0,x0,a1",
            "j 8": "jal x0,8", "call 8": "jal ra,8", "jal 8": "jal ra,8",
            "jr a0": "jalr x0,0(a0)", "ret": "jalr x0,0(ra)",
            "beqz a0,8": "beq a0,x0,8", "bnez a0,8": "bne a0,x0,8",
            "bgt a0,a1,8": "blt a1,a0,8", "ble a0,a1,8": "bge a1,a0,8",
            "bgtu a0,a1,8": "bltu a1,a0,8", "bleu a0,a1,8": "bgeu a1,a0,8",
            "bltz a0,8": "blt a0,x0,8", "bgtz a0,8": "blt x0,a0,8",
            "blez a0,8": "bge x0,a0,8", "bgez a0,8": "bge a0,x0,8",
            "csrr a0,mcause": "csrrs a0,0x342,x0", "csrw mtvec,a0": "csrrw x0,0x305,a0",
            "csrs mie,a0": "csrrs x0,0x304,a0", "csrc mie,a0": "csrrc x0,0x304,a0",
            "csrwi mstatus,7": "csrrwi x0,0x300,7", "csrsi mstatus,8": "csrrsi x0,0x300,8",
            "csrci mstatus,8": "csrrci x0,0x300,8",
        }
        for pseudo, real in cases.items():
            with self.subTest(pseudo=pseudo): self.assertEqual(words(pseudo), words(real))

    def test_branch_and_jump_endpoints(self):
        for source in ("beq a0,a1,-4096", "beq a0,a1,4094", "jal ra,-1048576", "jal ra,1048574"):
            with self.subTest(source=source): self.assertEqual(len(words(source)), 1)
        self.assertEqual(words("back:nop\nbeq a0,a1,back")[-1], 0xFEB50EE3)
        self.assertEqual(words("jal ra,next\nnop\nnext:nop")[0], 0x008000EF)

    def test_register_aliases_and_memory_variants(self):
        self.assertEqual(words("add fp,zero,t6"), words("add x8,x0,x31"))
        self.assertEqual(words("lw t0,(a0)"), words("lw x5,0(x10)"))
        self.assertEqual(words("jalr ra,a0,-8"), words("jalr ra,-8(a0)"))
        self.assertEqual(words("jalr a0"), words("jalr ra,0(a0)"))


class LayoutTests(unittest.TestCase):
    def test_sections_symbols_padding_and_no_bss_bytes(self):
        result = assemble(""".global _start
_start: li sp,_stack_top
la a0,message
.data
message: .asciz "ab"
.align 2
pointer: .word _start
.bss
buffer: .space 33
.align 4
last: .space 4
.text
ret
.data
.byte 0xAA
""")
        self.assertEqual((result.text_size, result.data_size, result.bss_size), (20, 9, 52))
        self.assertEqual(result.symbols["_data_start"].value, 0x10020)
        self.assertEqual(result.symbols["_bss_start"].value, 0x10030)
        self.assertEqual(result.symbols["_bss_end"].value, 0x10064)
        self.assertEqual(result.symbols["last"].value, 0x10060)
        self.assertEqual(len(result.image), 41)
        self.assertEqual(result.image[20:32], b"\0" * 12)
        self.assertEqual(result.image[32:], b"ab\0\0\0\0\x01\0\xAA")
        self.assertTrue(result.symbols["_start"].global_)
        self.assertEqual(result.symbols["buffer"].section, "B")
        self.assertIn("; expansion", result.listing)

    def test_little_endian_data_and_escapes(self):
        result = assemble(r'''.data
.byte -128,255,'#',','
.half -32768,65535
.word -2147483648,0xFFFFFFFF
.ascii "#,:\"\\\n\t\0"
.asciz "x", "y"
''')
        self.assertEqual(result.image[:16], bytes.fromhex("80ff232c0080ffff00000080ffffffff"))
        self.assertEqual(result.image[16:], b'#,:"\\\n\t\0x\0y\0')

    def test_expressions_and_forward_constants(self):
        source = """li a0,N
.equ N, M + 1
.equ M, (1 << 3) | 2
li a1,SCREEN_H * 512 / 4
.equ SCREEN_H,120
li a2,-'a' + 10
"""
        self.assertEqual(words(source), words("li a0,11\nli a1,15360\nli a2,-87"))
        self.assertEqual(expression("~0 & 0xff ^ 3", lambda name: 0)[0], 252)
        self.assertEqual(expression("-7 / 3", lambda name: 0)[0], -2)
        self.assertEqual(expression("-7 % 3", lambda name: 0)[0], -1)

    def test_forward_address_in_li_and_word(self):
        result = assemble("li a0,end-TEXT_START\nend:nop\n.data\n.word end,_bss_end\n.bss\n.space 4")
        self.assertEqual(result.text_size, 8)
        self.assertEqual(result.symbols["end"].value, TEXT_START + 4)
        self.assertEqual(result.image[16:24], struct.pack("<II", TEXT_START + 4, 0x10024))
        # The first placement is temporarily unaligned until the forward label
        # difference resolves. Only the final address should be validated.
        result = assemble(".data\n.byte 1\n.space N\n.word 42\nend:\n.equ N,3+(end-end)")
        self.assertEqual(result.image, bytes.fromhex("010000002a000000"))

    def test_all_original_examples(self):
        paths = sorted((ROOT / "base").rglob("asm_example*.s"))
        self.assertEqual(len(paths), 4)
        expected = [(716, 170), (796, 166), (884, 200), (2380, 479)]
        for path, (size, instructions) in zip(paths, expected):
            with self.subTest(path=path.name):
                result = assemble(path.read_text(encoding="utf-8"), str(path))
                self.assertEqual((len(result.image), len(result.instructions)), (size, instructions))
                self.assertEqual(result.symbols["_start"].value, TEXT_START)


class ErrorTests(unittest.TestCase):
    def test_invalid_sources(self):
        cases = {
            "j missing": "undefined symbol", "label:nop\nlabel:nop": "duplicate symbol",
            ".equ A,1\n.equ A,2": "duplicate symbol", "TEXT_START:nop": "duplicate symbol",
            "addi a0,a0,2048": "out of range", "addi a0,a0,-2049": "out of range",
            "lw a0,4096(sp)": "out of range", "sw a0,-2049(sp)": "out of range",
            "slli a0,a0,32": "out of range", "srli a0,a0,-1": "out of range",
            "beq a0,a1,4096": "out of range", "beq a0,a1,-4098": "out of range",
            "beq a0,a1,3": "must be even", "jal ra,1048576": "out of range",
            "jal ra,3": "must be even", "add a0,a1": "expected 3",
            "add x32,a1,a2": "invalid register", "add t7,a1,a2": "invalid register",
            "lw a0,sp": "memory operand", "lui a0,0x100000": "out of range",
            "csrrwi a0,mstatus,32": "out of range", "csrrw a0,4096,a1": "out of range",
            "fence iorw,iorw": "expected 0", "fadd.s a0,a1,a2": "unsupported",
            ".section .text": "unsupported", ".bss\n.word 0": ".bss only",
            ".data\nnop": "only allowed in .text", ".byte 256": "out of range",
            ".half -32769": "out of range", ".word 0x100000000": "out of range",
            ".byte 1\n.word 0": "aligned", ".byte 1\nnop": "aligned",
            ".space -1": "out of range", ".align 27": "out of range",
            ".equ A,B\n.equ B,A\nli a0,A": "cyclic",
            ".equ A,missing": "undefined symbol", ".space missing": "undefined symbol",
            ".globl missing": "undefined global", "li a0,1/0": "division by zero",
            "li a0,1<<64": "shift count", "li a0,0x100000000": "out of range",
            "li a0,1,,2": "empty operand", ' .ascii "open': "unterminated",
            "li a0,0b102": "unexpected expression", "li a0,'ab'": "one byte",
            "lw a0,0(sp": "unclosed", "li a0,(1+2))": "unmatched",
        }
        for source, message in cases.items():
            with self.subTest(source=source), self.assertRaisesRegex(AssemblyError, message):
                assemble(source, "bad.s")

    def test_nonconverging_layout_is_rejected(self):
        with self.assertRaisesRegex(AssemblyError, "converge"):
            assemble(".equ N,12-(end-TEXT_START)\n.space N\nend:")

    def test_error_includes_filename_and_line(self):
        with self.assertRaisesRegex(AssemblyError, "bad.s:3: error:"):
            assemble("# comment\nnop\naddi x32,a0,1", "bad.s")


class CliTests(unittest.TestCase):
    def test_write_check_and_failure_without_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.s"
            output = Path(directory) / "out.bin"
            listing = Path(directory) / "out.lst"
            source.write_text("nop", encoding="utf-8-sig")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(source), "-o", str(output)]), 0)
            self.assertEqual(output.read_bytes()[:4], bytes.fromhex("13000000"))
            self.assertTrue(listing.exists())
            output.unlink(); listing.unlink()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(source), "-o", str(output), "--check"]), 0)
            self.assertFalse(output.exists())
            source.write_text("j nowhere", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main([str(source), "-o", str(output)]), 1)
            self.assertFalse(output.exists()); self.assertFalse(listing.exists())

    def test_refuses_to_overwrite_source(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.s"
            source.write_text("nop", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main([str(source), "-o", str(source)]), 1)
            self.assertEqual(source.read_text(encoding="utf-8"), "nop")


if __name__ == "__main__":
    unittest.main()
