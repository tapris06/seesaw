#!/usr/bin/env python3
"""Single-file RV32IM + Zicsr assembler. Runtime dependencies: Python 3.10+."""

from __future__ import annotations

import argparse
import ast
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Callable

TEXT_START = 0x00010000
STACK_TOP = 0x00040000
# A malformed .space must not allocate gigabytes. This is the board's SDRAM end.
IMAGE_LIMIT = 0x04000000
BUILTINS = {"TEXT_START", "_data_start", "_bss_start", "_bss_end", "_stack_top"}
NAME = r"[A-Za-z_.][A-Za-z0-9_.]*"
TOKEN = re.compile(
    r"\s*(0[xX][0-9a-fA-F]+|0[bB][01]+|[0-9]+|'(?:\\.|[^'\\])*'|"
    + NAME + r"|<<|>>|//|[()+\-*/%&|^~])"
)
REGISTERS = {f"x{i}": i for i in range(32)}
REGISTERS.update(dict(zip(
    "zero ra sp gp tp t0 t1 t2 s0 s1 a0 a1 a2 a3 a4 a5 a6 a7 "
    "s2 s3 s4 s5 s6 s7 s8 s9 s10 s11 t3 t4 t5 t6".split(), range(32)
)))
REGISTERS["fp"] = 8
CSRS = dict(zip(
    "mstatus mie mtvec mscratch mepc mcause mtval mip mhartid".split(),
    (0x300, 0x304, 0x305, 0x340, 0x341, 0x342, 0x343, 0x344, 0xF14),
))
R_OPS = {
    "add": (0, 0), "sub": (0, 0x20), "sll": (1, 0), "slt": (2, 0),
    "sltu": (3, 0), "xor": (4, 0), "srl": (5, 0), "sra": (5, 0x20),
    "or": (6, 0), "and": (7, 0),
    **{name: (i, 1) for i, name in enumerate(
        "mul mulh mulhsu mulhu div divu rem remu".split())},
}
I_OPS = {"addi": 0, "slti": 2, "sltiu": 3, "xori": 4, "ori": 6, "andi": 7}
SHIFTS = {"slli": (1, 0), "srli": (5, 0), "srai": (5, 0x400)}
LOADS = {"lb": 0, "lh": 1, "lw": 2, "lbu": 4, "lhu": 5}
STORES = {"sb": 0, "sh": 1, "sw": 2}
BRANCHES = {"beq": 0, "bne": 1, "blt": 4, "bge": 5, "bltu": 6, "bgeu": 7}
CSR_OPS = {"csrrw": 1, "csrrs": 2, "csrrc": 3,
           "csrrwi": 5, "csrrsi": 6, "csrrci": 7}
FIXED = {"ecall": 0x00000073, "ebreak": 0x00100073, "fence": 0x0FF0000F,
         "mret": 0x30200073, "wfi": 0x10500073}
PSEUDOS = set("li la mv nop not neg j jr call ret beqz bnez bgt ble bgtu bleu "
              "bltz bgtz blez bgez csrr csrw csrs csrc csrwi csrsi csrci".split())
INSTRUCTIONS = (set(R_OPS) | set(I_OPS) | set(SHIFTS) | set(LOADS) | set(STORES)
                | set(BRANCHES) | set(CSR_OPS) | set(FIXED)
                | {"lui", "auipc", "jal", "jalr"} | PSEUDOS)
DIRECTIVES = set(".text .data .bss .globl .global .equ .byte .half .word "
                 ".ascii .asciz .space .align".split())


class AssemblyError(ValueError):
    """User-facing error, already annotated with a source location when available."""


class Unresolved(AssemblyError):
    pass


def expression(text: str, lookup: Callable[[str], int]) -> tuple[int, bool]:
    """Evaluate integer expressions without eval; return (value, contains_symbol)."""
    text = text.strip()
    tokens = []
    end = 0
    while end < len(text):
        match = TOKEN.match(text, end)
        if not match:
            raise AssemblyError(f"invalid expression near {text[end:]!r}")
        tokens.append(match[1])
        end = match.end()
    pos = 0
    symbolic = False
    precedence = {"|": 1, "^": 2, "&": 3, "<<": 4, ">>": 4,
                  "+": 5, "-": 5, "*": 6, "/": 6, "//": 6, "%": 6}

    def parse(minimum: int = 0) -> int:
        nonlocal pos, symbolic
        if pos == len(tokens):
            raise AssemblyError("expected expression operand")
        token = tokens[pos]
        pos += 1
        if token in ("+", "-", "~"):
            operand = parse(7)
            value = {"+": lambda: operand, "-": lambda: -operand,
                     "~": lambda: ~operand}[token]()
        elif token == "(":
            value = parse()
            if pos == len(tokens) or tokens[pos] != ")":
                raise AssemblyError("unclosed expression parenthesis")
            pos += 1
        elif token.startswith("'"):
            try:
                char = ast.literal_eval(token)
            except (ValueError, SyntaxError) as exc:
                raise AssemblyError("invalid character literal") from exc
            if len(char) != 1 or ord(char) > 255:
                raise AssemblyError("character literal must contain one byte")
            value = ord(char)
        elif token[0].isdigit():
            try:
                value = int(token, 16 if token.lower().startswith("0x") else
                            2 if token.lower().startswith("0b") else 10)
            except ValueError as exc:
                raise AssemblyError("invalid or excessively long integer literal") from exc
        elif re.fullmatch(NAME, token):
            symbolic = True
            value = lookup(token)
        else:
            raise AssemblyError(f"unexpected expression token {token!r}")
        while pos < len(tokens) and precedence.get(tokens[pos], -1) >= minimum:
            op = tokens[pos]
            pos += 1
            right = parse(precedence[op] + 1)
            if op in ("/", "//", "%"):
                if right == 0:
                    raise AssemblyError("division by zero in expression")
                # Integer division truncates toward zero, like the RISC-V div.
                quotient = (abs(value) // abs(right)) * (-1 if (value < 0) != (right < 0) else 1)
                value = value - quotient * right if op == "%" else quotient
            elif op in ("<<", ">>"):
                if not 0 <= right <= 63:
                    raise AssemblyError("expression shift count must be in 0..63")
                value = value << right if op == "<<" else value >> right
            elif op == "+": value += right
            elif op == "-": value -= right
            elif op == "*": value *= right
            elif op == "&": value &= right
            elif op == "|": value |= right
            elif op == "^": value ^= right
        return value

    try:
        value = parse()
    except RecursionError as exc:
        raise AssemblyError("expression or symbol nesting is too deep") from exc
    if pos != len(tokens):
        raise AssemblyError(f"unexpected expression token {tokens[pos]!r}")
    return value, symbolic


def strip_comment(text: str) -> str:
    quote = None
    escaped = False
    for i, char in enumerate(text):
        if escaped:
            escaped = False
        elif char == "\\" and quote:
            escaped = True
        elif quote:
            if char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
        elif char == "#":
            return text[:i]
    if quote:
        raise AssemblyError("unterminated string or character literal")
    return text


def operands(text: str) -> list[str]:
    if not text.strip():
        return []
    result, start, depth, quote, escaped = [], 0, 0, None, False
    for i, char in enumerate(text):
        if escaped:
            escaped = False
        elif char == "\\" and quote:
            escaped = True
        elif quote:
            if char == quote: quote = None
        elif char in ("'", '"'): quote = char
        elif char == "(": depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0: raise AssemblyError("unmatched closing parenthesis")
        elif char == "," and depth == 0:
            result.append(text[start:i].strip())
            start = i + 1
    if depth or quote:
        raise AssemblyError("unclosed operand parenthesis or quote")
    result.append(text[start:].strip())
    if any(not arg for arg in result):
        raise AssemblyError("empty operand")
    return result


@dataclass
class Statement:
    line: int
    source: str
    section: str
    labels: list[str]
    op: str
    args: list[str]
    address: int = 0
    size: int = 0


@dataclass(frozen=True)
class Symbol:
    value: int
    section: str
    global_: bool = False


@dataclass
class AssemblyResult:
    image: bytes
    listing: str
    symbols: dict[str, Symbol]
    text_size: int
    data_size: int
    bss_size: int
    instructions: dict[int, int] = field(default_factory=dict)


def bounded(value: int, low: int, high: int, what: str) -> int:
    if not low <= value <= high:
        raise AssemblyError(f"{what} {value} out of range ({low}..{high})")
    return value


def reg(name: str) -> int:
    if name not in REGISTERS:
        raise AssemblyError(f"invalid register {name!r}")
    return REGISTERS[name]


def count(args: list[str], expected: int) -> None:
    if len(args) != expected:
        raise AssemblyError(f"expected {expected} operand(s), got {len(args)}")


def iword(opcode: int, rd: int, funct3: int, rs1: int, imm: int) -> int:
    return ((imm & 0xFFF) << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) | opcode


def uword(opcode: int, rd: int, imm: int) -> int:
    return ((imm & 0xFFFFF) << 12) | (rd << 7) | opcode


def signed32(value: int) -> int:
    bounded(value, -0x80000000, 0xFFFFFFFF, "32-bit immediate")
    return (value + 0x80000000) % 0x100000000 - 0x80000000


def split_hi_lo(value: int) -> tuple[int, int]:
    hi = (value + 0x800) >> 12
    return hi, value - (hi << 12)


class Assembler:
    def __init__(self, source: str, filename: str = "<string>"):
        self.filename = filename
        self.statements: list[Statement] = []
        self.equ: dict[str, Statement] = {}
        self.label_sections: dict[str, str] = {}
        self.globals: set[str] = set()
        self.values = {"TEXT_START": TEXT_START, "_stack_top": STACK_TOP,
                       "_data_start": TEXT_START, "_bss_start": TEXT_START,
                       "_bss_end": TEXT_START}
        self.sizes = {"T": 0, "D": 0, "B": 0}
        self._parse(source)

    def error(self, st: Statement, error: Exception) -> AssemblyError:
        return AssemblyError(f"{self.filename}:{st.line}: error: {error}\n    {st.source.strip()}")

    def _parse(self, source: str) -> None:
        section = "T"
        definitions = set(BUILTINS) | {"."}
        for lineno, raw in enumerate(source.splitlines(), 1):
            st = Statement(lineno, raw, section, [], "", [])
            try:
                text = strip_comment(raw).strip()
                while match := re.match(r"^(" + NAME + r")\s*:\s*", text):
                    label = match[1]
                    if label in definitions: raise AssemblyError(f"duplicate symbol {label!r}")
                    definitions.add(label)
                    st.labels.append(label)
                    self.label_sections[label] = section
                    text = text[match.end():]
                if text:
                    fields = text.split(None, 1)
                    st.op = fields[0].lower()
                    st.args = operands(fields[1] if len(fields) == 2 else "")
                    if st.op not in INSTRUCTIONS | DIRECTIVES:
                        raise AssemblyError(f"unsupported instruction/directive {st.op!r}")
                    if st.op in (".text", ".data", ".bss"):
                        count(st.args, 0)
                        # Any label on a section directive belongs to the old section.
                        section = {".text": "T", ".data": "D", ".bss": "B"}[st.op]
                    elif st.op == ".equ":
                        count(st.args, 2)
                        name = st.args[0]
                        if not re.fullmatch(NAME, name): raise AssemblyError("invalid constant name")
                        if name in definitions: raise AssemblyError(f"duplicate symbol {name!r}")
                        definitions.add(name)
                        self.equ[name] = st
                    elif st.op in (".globl", ".global"):
                        if not st.args: raise AssemblyError("expected a global symbol name")
                        for name in st.args:
                            if not re.fullmatch(NAME, name): raise AssemblyError("invalid global symbol name")
                            self.globals.add(name)
                if st.labels or st.op:
                    self.statements.append(st)
            except AssemblyError as exc:
                raise self.error(st, exc) from exc

    def lookup(self, name: str, trail: tuple[str, ...] = ()) -> int:
        if name in self.equ:
            if name in trail:
                raise AssemblyError("cyclic .equ definition: " + " -> ".join((*trail, name)))
            st = self.equ[name]
            return expression(st.args[1], lambda n: st.address if n == "." else
                              self.lookup(n, (*trail, name)))[0]
        if name in self.values: return self.values[name]
        raise Unresolved(f"undefined symbol {name!r}")

    def evaluate(self, text: str, st: Statement) -> tuple[int, bool]:
        return expression(text, lambda n: st.address if n == "." else self.lookup(n))

    def strings(self, st: Statement) -> bytes:
        if not st.args: raise AssemblyError("expected a quoted string")
        result = bytearray()
        for arg in st.args:
            if not arg.startswith('"') or not arg.endswith('"'):
                raise AssemblyError("expected a double-quoted string")
            try:
                value = ast.literal_eval(arg)
            except (ValueError, SyntaxError) as exc:
                raise AssemblyError("invalid string literal") from exc
            if not isinstance(value, str): raise AssemblyError("expected a string")
            result.extend(value.encode("utf-8"))
            if st.op == ".asciz": result.append(0)
        return bytes(result)

    def statement_size(self, st: Statement) -> int:
        op, args = st.op, st.args
        if st.section == "B" and (op in INSTRUCTIONS or op in
                                  (".byte", ".half", ".word", ".ascii", ".asciz")):
            raise AssemblyError(".bss only reserves zero-initialized storage; use .space/.align")
        if op in INSTRUCTIONS:
            if st.section != "T": raise AssemblyError("instructions are only allowed in .text")
            if op == "la":
                count(args, 2)
                return 8
            if op == "li":
                count(args, 2)
                try: value = signed32(self.evaluate(args[1], st)[0])
                except Unresolved: return 8
                return 4 if -2048 <= value <= 2047 else 8
            return 4
        if op in (".byte", ".half", ".word"):
            if not args: raise AssemblyError("expected at least one data value")
            width = {".byte": 1, ".half": 2, ".word": 4}[op]
            return width * len(args)
        if op in (".ascii", ".asciz"): return len(self.strings(st))
        if op in (".space", ".align"):
            count(args, 1)
            try: value = self.evaluate(args[0], st)[0]
            except Unresolved: return st.size
            if op == ".space": return bounded(value, 0, IMAGE_LIMIT - TEXT_START, ".space size")
            bounded(value, 0, 26, ".align exponent")
            return (-st.address) % (1 << value)
        return 0

    def layout(self) -> None:
        # Forward li/.equ references can affect instruction size. Iterate address
        # assignment to a fixed point, then perform one fully resolved encoding pass.
        seen = set()
        for _ in range(128):
            before = (tuple(sorted(self.values.items())), tuple(st.size for st in self.statements))
            for section in ("T", "D", "B"):
                base = TEXT_START if section == "T" else self.values[
                    "_data_start" if section == "D" else "_bss_start"]
                cursor = base
                for st in self.statements:
                    if st.section != section: continue
                    st.address = cursor
                    for label in st.labels: self.values[label] = cursor
                    try: st.size = self.statement_size(st)
                    except AssemblyError as exc: raise self.error(st, exc) from exc
                    cursor += st.size
                    if cursor > IMAGE_LIMIT:
                        raise self.error(st, AssemblyError("section exceeds the board's SDRAM address range"))
                self.sizes[section] = cursor - base
                if section == "T": self.values["_data_start"] = (cursor + 15) & ~15
                elif section == "D": self.values["_bss_start"] = (cursor + 15) & ~15
                else: self.values["_bss_end"] = cursor
            after = (tuple(sorted(self.values.items())), tuple(st.size for st in self.statements))
            if after == before: break
            if after in seen:
                raise AssemblyError(f"{self.filename}: error: layout does not converge; circular size/address dependency")
            seen.add(after)
        else:
            raise AssemblyError(f"{self.filename}: error: layout did not converge after 128 passes")
        for name, st in self.equ.items():
            try: self.lookup(name)
            except AssemblyError as exc: raise self.error(st, exc) from exc
        for st in self.statements:
            if st.op in (".space", ".align"):
                try: self.evaluate(st.args[0], st)
                except AssemblyError as exc: raise self.error(st, exc) from exc
            # Check final addresses, since forward size expressions can temporarily
            # misalign a later statement while layout is still being resolved.
            width = 4 if st.op in INSTRUCTIONS else {".half": 2, ".word": 4}.get(st.op, 1)
            if st.address % width:
                raise self.error(st, AssemblyError(f"{st.op} address must be {width}-byte aligned"))
        for name in sorted(self.globals):
            if name not in self.values and name not in self.equ:
                st = next(st for st in self.statements if st.op in (".global", ".globl") and name in st.args)
                raise self.error(st, AssemblyError(f"undefined global symbol {name!r}"))

    def encode(self, st: Statement) -> list[int]:
        op, args, pc = st.op, st.args.copy(), st.address
        val = lambda text: self.evaluate(text, st)[0]

        def imm(text: str, low: int = -2048, high: int = 2047, what: str = "immediate") -> int:
            return bounded(val(text), low, high, what)

        def memory(text: str) -> tuple[int, int]:
            match = re.fullmatch(r"(.*?)\(\s*(" + NAME + r")\s*\)", text)
            if not match: raise AssemblyError("expected offset(base) memory operand")
            return reg(match[2]), imm(match[1].strip() or "0")

        def offset(text: str, bits: int) -> int:
            target, symbolic = self.evaluate(text, st)
            value = target - pc if symbolic else target
            bounded(value, -(1 << (bits - 1)), (1 << (bits - 1)) - 2, "PC-relative offset")
            if value % 2: raise AssemblyError("PC-relative offset must be even")
            return value

        if op in ("li", "la"):
            count(args, 2)
            rd = reg(args[0])
            value = signed32(val(args[1])) if op == "li" else signed32(val(args[1]) - pc)
            if op == "li" and -2048 <= value <= 2047:
                return [iword(0x13, rd, 0, 0, value)]
            hi, lo = split_hi_lo(value)
            return [uword(0x37 if op == "li" else 0x17, rd, hi), iword(0x13, rd, 0, rd, lo)]
        if op == "nop": count(args, 0); op, args = "addi", ["x0", "x0", "0"]
        elif op == "ret": count(args, 0); op, args = "jalr", ["x0", "0(ra)"]
        elif op in ("mv", "not", "neg"):
            count(args, 2)
            op, args = ({"mv": "addi", "not": "xori", "neg": "sub"}[op],
                        [args[0], "x0", args[1]] if op == "neg" else
                        [*args, "-1" if op == "not" else "0"])
        elif op in ("j", "call"):
            count(args, 1); op, args = "jal", ["x0" if op == "j" else "ra", args[0]]
        elif op == "jr":
            count(args, 1); reg(args[0]); op, args = "jalr", ["x0", f"0({args[0]})"]
        elif op in ("beqz", "bnez", "bltz", "bgez", "bgtz", "blez"):
            count(args, 2)
            if op in ("bgtz", "blez"):
                op, args = ("blt" if op == "bgtz" else "bge"), ["x0", args[0], args[1]]
            else:
                op, args = {"beqz": "beq", "bnez": "bne", "bltz": "blt", "bgez": "bge"}[op], [args[0], "x0", args[1]]
        elif op in ("bgt", "ble", "bgtu", "bleu"):
            count(args, 3)
            op, args = {"bgt": "blt", "ble": "bge", "bgtu": "bltu", "bleu": "bgeu"}[op], [args[1], args[0], args[2]]
        elif op == "csrr":
            count(args, 2); op, args = "csrrs", [*args, "x0"]
        elif op in ("csrw", "csrs", "csrc", "csrwi", "csrsi", "csrci"):
            count(args, 2)
            op, args = {"csrw": "csrrw", "csrs": "csrrs", "csrc": "csrrc", "csrwi": "csrrwi",
                        "csrsi": "csrrsi", "csrci": "csrrci"}[op], ["x0", *args]
        if op in R_OPS:
            count(args, 3)
            rd, rs1, rs2 = map(reg, args)
            funct3, funct7 = R_OPS[op]
            return [(funct7 << 25) | (rs2 << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) | 0x33]
        if op in I_OPS or op in SHIFTS:
            count(args, 3)
            rd, rs1 = map(reg, args[:2])
            if op in SHIFTS:
                funct3, prefix = SHIFTS[op]
                value = imm(args[2], 0, 31, "shift amount") | prefix
            else: funct3, value = I_OPS[op], imm(args[2])
            return [iword(0x13, rd, funct3, rs1, value)]
        if op in LOADS or op == "jalr":
            if op == "jalr" and len(args) == 1:
                args = ["ra", f"0({args[0]})"]
            if op == "jalr" and len(args) == 3:
                rd, rs1, value = reg(args[0]), reg(args[1]), imm(args[2])
            else:
                count(args, 2)
                rd = reg(args[0]); rs1, value = memory(args[1])
            return [iword(0x67 if op == "jalr" else 0x03, rd, LOADS.get(op, 0), rs1, value)]
        if op in STORES:
            count(args, 2)
            rs2 = reg(args[0]); rs1, value = memory(args[1]); value &= 0xFFF
            return [((value >> 5) << 25) | (rs2 << 20) | (rs1 << 15) | (STORES[op] << 12) | ((value & 31) << 7) | 0x23]
        if op in BRANCHES:
            count(args, 3)
            rs1, rs2 = reg(args[0]), reg(args[1]); value = offset(args[2], 13) & 0x1FFF
            return [((value >> 12) << 31) | (((value >> 5) & 63) << 25) | (rs2 << 20) | (rs1 << 15) |
                    (BRANCHES[op] << 12) | (((value >> 1) & 15) << 8) | (((value >> 11) & 1) << 7) | 0x63]
        if op in ("lui", "auipc"):
            count(args, 2)
            return [uword(0x37 if op == "lui" else 0x17, reg(args[0]), imm(args[1], -0x80000, 0xFFFFF, "U immediate"))]
        if op == "jal":
            if len(args) == 1: args = ["ra", args[0]]
            count(args, 2)
            rd = reg(args[0]); value = offset(args[1], 21) & 0x1FFFFF
            return [((value >> 20) << 31) | (((value >> 1) & 1023) << 21) | (((value >> 11) & 1) << 20) |
                    (((value >> 12) & 255) << 12) | (rd << 7) | 0x6F]
        if op in CSR_OPS:
            count(args, 3)
            rd = reg(args[0]); csr = CSRS[args[1]] if args[1] in CSRS else imm(args[1], 0, 4095, "CSR address")
            rs1 = imm(args[2], 0, 31, "CSR immediate") if op.endswith("i") else reg(args[2])
            return [iword(0x73, rd, CSR_OPS[op], rs1, csr)]
        if op in FIXED:
            count(args, 0)
            return [FIXED[op]]
        raise AssemblyError(f"unsupported instruction {op!r}")

    def assemble(self) -> AssemblyResult:
        self.layout()
        end = self.values["_data_start"] + self.sizes["D"]
        image = bytearray(end - TEXT_START)
        rows: list[tuple[int, str]] = []
        instructions = {}
        for st in self.statements:
            try:
                if st.op in INSTRUCTIONS:
                    words = self.encode(st)
                    data = b"".join(struct.pack("<I", word) for word in words)
                    for i, word in enumerate(words):
                        address = st.address + 4 * i
                        instructions[address] = word
                        rows.append((address, f"{address:08X}  {word:08X}  {st.source if i == 0 else '    ; expansion'}"))
                elif st.op in (".byte", ".half", ".word"):
                    width = {".byte": 1, ".half": 2, ".word": 4}[st.op]
                    values = [bounded(self.evaluate(arg, st)[0], -(1 << (width * 8 - 1)),
                                      (1 << (width * 8)) - 1, st.op + " value") for arg in st.args]
                    data = b"".join((value & ((1 << (width * 8)) - 1)).to_bytes(width, "little") for value in values)
                elif st.op in (".ascii", ".asciz"): data = self.strings(st)
                else: data = b""  # .space/.align are already zero-filled.
                if data:
                    if len(data) != st.size: raise AssemblyError("internal error: encoding/layout size mismatch")
                    start = st.address - TEXT_START
                    image[start:start + len(data)] = data
                if st.size and st.op not in INSTRUCTIONS:
                    if st.section == "B":
                        rows.append((st.address, f"{st.address:08X}  <BSS {st.size} bytes>  {st.source}"))
                    elif not data:
                        rows.append((st.address, f"{st.address:08X}  <zero {st.size} bytes>  {st.source}"))
                    else:
                        for i in range(0, len(data), 4):
                            chunk = data[i:i + 4]
                            encoded = f"{int.from_bytes(chunk, 'little'):08X}" if len(chunk) == 4 else chunk.hex(' ').upper()
                            rows.append((st.address + i, f"{st.address+i:08X}  {encoded:<8}  {st.source if i == 0 else ''}"))
            except AssemblyError as exc:
                raise self.error(st, exc) from exc
        pad = self.values["_data_start"] - TEXT_START - self.sizes["T"]
        if pad:
            address = TEXT_START + self.sizes["T"]
            rows.append((address, f"{address:08X}  <zero {pad} bytes>  ; .data alignment"))
        symbols = {name: Symbol(value, self.label_sections.get(name, "="), name in self.globals)
                   for name, value in self.values.items()}
        symbols.update({name: Symbol(self.lookup(name), "=", name in self.globals) for name in self.equ})
        listing = "ADDRESS   MACHINE   SOURCE\n" + "\n".join(row for _, row in sorted(rows, key=lambda row: row[0]))
        listing += "\n\nSYMBOLS\nNAME                     VALUE     SECTION GLOBAL\n"
        listing += "\n".join(f"{name:<24} {symbol.value & 0xFFFFFFFF:08X}  {symbol.section}       {'G' if symbol.global_ else ''}"
                             for name, symbol in sorted(symbols.items())) + "\n"
        return AssemblyResult(bytes(image), listing, symbols, self.sizes["T"], self.sizes["D"],
                              self.sizes["B"], instructions)


def assemble(source: str, filename: str = "<string>") -> AssemblyResult:
    return Assembler(source, filename).assemble()


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists(): temporary.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="UTF-8 assembly source (.s)")
    parser.add_argument("-o", "--output", type=Path, help="raw binary path (default: source.bin)")
    parser.add_argument("-l", "--listing", type=Path, help="listing path (default: source.lst)")
    parser.add_argument("--no-listing", action="store_true", help="do not write a listing")
    parser.add_argument("--check", action="store_true", help="validate without writing any files")
    args = parser.parse_args(argv)
    output = args.output or args.source.with_suffix(".bin")
    listing = args.listing or output.with_suffix(".lst")
    try:
        paths = [args.source.resolve(), output.resolve()]
        if not args.no_listing: paths.append(listing.resolve())
        if len(paths) != len(set(paths)):
            raise AssemblyError("source, binary and listing paths must be different")
        source = args.source.read_text(encoding="utf-8-sig")
        result = assemble(source, str(args.source))
        if not args.check:
            if not args.no_listing: atomic_write(listing, result.listing.encode("utf-8"))
            atomic_write(output, result.image)
        action = "checked" if args.check else f"wrote {output}"
        print(f"{action}: {len(result.image)} bytes, text={result.text_size}, "
              f"data={result.data_size}, bss={result.bss_size}, entry=0x{TEXT_START:08X}")
        return 0
    except (AssemblyError, OSError, UnicodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
