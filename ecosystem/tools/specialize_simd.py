"""Instantiate Run source for the fixed set of public SIMD types.

The scalar and vector types and the signature arities are the only parameters.
The Run compiler lowers the resulting source through its normal ABI emitter.
"""

from pathlib import Path
from string import Template
import sys


def specialize(source, dest):
    templates = {p.name.split(".")[0]: Template(p.read_text()) for p in source.glob("*.run.in")}
    parts = [(source / "host.run").read_text()]
    shapes = [("bool", n) for n in (2, 4, 8, 16, 32)]
    shapes += [(elem, width // int(elem[1:])) for width in (128, 256)
               for elem in ("f32", "f64", "i32", "i16", "i8")]
    parts.append("abi {\n" + "".join(f"    layout(v{n}{elem}, run_simd_v{n}{elem}_t)\n"
                                      for elem, n in shapes) + "}\n")
    for elem, n in shapes:
        args = dict(vec=f"v{n}{elem}", elem=elem, mask=f"v{n}bool", n=n, api=f"runSimdV{n}{elem}",
                    params=", ".join(f"x{i} {elem}" for i in range(n)),
                    selectors=", ".join(f"i{i} int" for i in range(n)),
                    init="\n    ".join(f"result[{i}] = x{i}" for i in range(n)),
                    shuffle="\n    ".join(f"result[{i}] = value[i{i}]" for i in range(n)),
                    suffix="f" if elem == "f32" else "")
        parts.append(templates["access"].substitute(args))
        if elem == "bool":
            continue
        parts.append(templates["numeric"].substitute(args, words=n * int(elem[1:]) // 64))
        if elem != "f32":
            parts.append(templates["extrema"].substitute(args))
        if elem.startswith("f"):
            parts.append(templates["real"].substitute(args))
            parts.append(templates[elem].substitute(args))
    dest.write_text("\n".join(parts))


if __name__ == "__main__":
    specialize(Path(sys.argv[1]), Path(sys.argv[2]))
