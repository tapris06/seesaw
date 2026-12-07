"""Assemble the four original examples into build/ without modifying base/."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from assembler import assemble, atomic_write  # noqa: E402


def main():
    examples = sorted((ROOT / "base").rglob("asm_example*.s"))
    if len(examples) != 4:
        raise SystemExit("Expected the four original examples under base/.")
    # Validate every input before replacing any example output.
    results = [(path, assemble(path.read_text(encoding="utf-8"), str(path))) for path in examples]
    for path, result in results:
        output = ROOT / "build" / path.with_suffix(".bin").name
        atomic_write(output.with_suffix(".lst"), result.listing.encode("utf-8"))
        atomic_write(output, result.image)
        print(f"{path.name}: {len(result.image)} bytes -> {output.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
