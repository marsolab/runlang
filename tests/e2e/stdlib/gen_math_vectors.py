#!/usr/bin/env python3
"""Reference results for math_values.run, generated with gmpy2 2.3.2.

Run without arguments to update math_vectors.json. For a larger comparison,
pass --verify PATH to a compiled math_values client and --random 100000.
The normal test suite reads the checked-in results and requires only Python.
"""
import argparse
import json
import math
from pathlib import Path
import random
import struct
import subprocess
import tempfile

import gmpy2 as mp


NAMES = ("abs floor ceil round trunc sqrt cbrt mod remainder hypot log log2 log10 "
         "exp exp2 pow min max copysign sin cos tan atan atan2 asin acos").split()
ROW = struct.Struct("<" + "q" * len(NAMES))


def bits(x):
    return struct.unpack("<q", struct.pack("<d", float(x)))[0]


def from_bits(n):
    return struct.unpack("<d", struct.pack("<q", n))[0]


def minimum(x, y):
    if x == -math.inf or y == -math.inf:
        return -math.inf
    if math.isnan(x) or math.isnan(y):
        return math.nan
    return x if x < y or (x == y and math.copysign(1, x) < 0) else y


def expected(x, y):
    a, b = mp.mpfr(x), mp.mpfr(y)
    if math.isfinite(x):
        floor, ceil, trunc = (math.copysign(f(x), x) for f in (math.floor, math.ceil, math.trunc))
        rounded = trunc + math.copysign(1, x) if abs(x - trunc) >= .5 else trunc
    else:
        floor = ceil = trunc = rounded = x
    return list(map(bits, (
        abs(x), floor, ceil, rounded, trunc, mp.sqrt(a), mp.cbrt(a), mp.fmod(a, b), mp.remainder(a, b),
        mp.hypot(a, b), mp.log(a), mp.log2(a), mp.log10(a), mp.exp(a), mp.exp2(a), a ** b,
        minimum(x, y), -minimum(-x, -y), math.copysign(x, y), mp.sin(a), mp.cos(a), mp.tan(a),
        mp.atan(a), mp.atan2(a, b), mp.asin(a), mp.acos(a),
    )))


def inputs(count):
    specials = [0., -0., 1., -1., math.nan, math.inf, -math.inf]
    for x in specials:
        for y in specials:
            yield x, y
    edge = [
        0.49999999999999994, .5, 1.5, 2.5, 3., 7., 1.0000000000000002, .9999999999999999,
        5e-324, 1e-300, 1e300, from_bits(1 << 52), from_bits((1 << 52) - 1), from_bits(0x7fefffffffffffff),
        2. ** 52, 2. ** 53, 2. ** 63, 1075., 1074., 1023., 1024., 746., 745., 709., 710.,
        math.pi, math.pi / 2, math.pi / 4, 773.61247816079594, 875.6455642238776,
    ]
    for x in edge:
        yield x, 2.
        yield -x, -3.
    yield 0.9999999999999999, 0.5
    yield 1.0000000000000002, 1e18
    yield 1e-300, 1e-300
    yield 1e300, -1e300
    rng = random.Random(5319)
    for j in range(count):
        if j % 10 < 4:
            yield tuple(from_bits(rng.getrandbits(64) - (1 << 63)) for _ in range(2))
        elif j % 10 < 6:
            yield rng.uniform(-1, 1), rng.uniform(-1, 1)
        elif j % 10 == 6:
            yield rng.uniform(-1100, 1100), rng.uniform(-1100, 1100)
        elif j % 10 == 7:
            x = 1 + rng.uniform(-1, 1) * 2 ** -rng.randrange(1, 54)
            yield x, rng.uniform(-740, 710) / (math.log(x) if x != 1 else 1)
        elif j % 10 == 8:
            yield rng.random() * 100, rng.uniform(-100, 100)
        else:
            yield 10 ** rng.uniform(-308, 308), rng.uniform(-2, 2)


def verify(exe, cases):
    with tempfile.TemporaryDirectory() as tmp:
        src, out = Path(tmp) / "in", Path(tmp) / "out"
        with src.open("wb") as f:
            for x, y in cases:
                f.write(ROW.pack(bits(x), bits(y), *([0] * (len(NAMES) - 2))))
        subprocess.run([exe.resolve(), src, out], check=True, timeout=300)
        result = out.read_bytes()
    if len(result) != ROW.size * len(cases):
        raise ValueError("unexpected result size")
    worst = dict.fromkeys(NAMES, 0)
    for (x, y), actual in zip(cases, ROW.iter_unpack(result)):
        for name, got, want in zip(NAMES, actual, expected(x, y)):
            if math.isnan(from_bits(want)) and math.isnan(from_bits(got)):
                continue
            distance = abs(want - got)
            worst[name] = max(worst[name], distance)
            exact = name in NAMES[:6] or name in ("mod", "remainder", "min", "max", "copysign")
            if distance > (0 if exact or not math.isfinite(from_bits(want)) else 1):
                raise ValueError((name, x, y, from_bits(want), from_bits(got), distance))
    print(len(cases), "pairs", worst)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--random", type=int, default=128)
    args = parser.parse_args()
    mp.get_context().precision = 185
    if args.verify:
        verify(args.verify, list(inputs(args.random)))
    else:
        rows = [json.dumps([bits(x), bits(y)] + expected(x, y)) for x, y in inputs(args.random)]
        Path(__file__).with_name("math_vectors.json").write_text("[\n" + ",\n".join(rows) + "\n]\n")
