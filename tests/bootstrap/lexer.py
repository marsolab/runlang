from frontend import main


SAMPLES = {
    "empty": b"",
    "line_endings": b"// hello\r\n  a\r  b\r\nc\n",
    "numbers": b"1_000 0xFA_B 0o70 0B1 3.0e-2 4..5 6...7",
    "raw_bytes": bytes(range(256)),
    "characters": "'😀' '水' 'é' 'aa' '\\t'".encode(),
}


if __name__ == "__main__":
    main("tokens", SAMPLES)
