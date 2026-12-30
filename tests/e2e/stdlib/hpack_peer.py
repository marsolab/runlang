"""Compare successive Run header blocks with the independent Python hpack codec."""
import random
import subprocess
import sys
import unittest

import hpack


def execute(args):
    result = subprocess.run([APP, *args], text=True, capture_output=True, timeout=60)
    if result.returncode or result.stderr:
        raise AssertionError((result.returncode, result.stderr[:1000]))
    return result.stdout.splitlines()


class HeaderCodec(unittest.TestCase):
    def test_appendix_c(self):
        # RFC 7541 C.2 through C.6. Set the advertised dynamic table
        # size to 256 before the first response in each response group.
        groups = [
            [
                "400a637573746f6d2d6b65790d637573746f6d2d686561646572",
                "040c2f73616d706c652f70617468",
                "100870617373776f726406736563726574",
                "82",
            ],
            [
                "828684410f7777772e6578616d706c652e636f6d",
                "828684be58086e6f2d6361636865",
                "828785bf400a637573746f6d2d6b65790c637573746f6d2d76616c7565",
            ],
            [
                "828684418cf1e3c2e5f23a6ba0ab90f4ff",
                "828684be5886a8eb10649cbf",
                "828785bf408825a849e95ba97d7f8925a849e95bb8e8b4bf",
            ],
            [
                "4803333032580770726976617465611d4d6f6e2c203231204f637420323031332032303a31333a323120474d546e1768747470733a2f2f7777772e6578616d706c652e636f6d",
                "4803333037c1c0bf",
                "88c1611d4d6f6e2c203231204f637420323031332032303a31333a323220474d54c05a04677a69707738666f6f3d4153444a4b48514b425a584f5157454f50495541585157454f49553b206d61782d6167653d333630303b2076657273696f6e3d31",
            ],
            [
                "488264025885aec3771a4b6196d07abe941054d444a8200595040b8166e082a62d1bff6e919d29ad171863c78f0b97c8e9ae82ae43d3",
                "4883640effc1c0bf",
                "88c16196d07abe941054d444a8200595040b8166e084a62d1bffc05a839bd9ab77ad94e7821dd7f2e6c7b335dfdfcd5b3960d5af27087f3672c1ab270fb5291f9587316065c003ed4ee5b1063d5007",
            ],
        ]
        for index, group in enumerate(groups):
            if index >= 3:
                group[0] = "3fe101" + group[0]
            decoder = hpack.Decoder()
            expected = []
            for raw in group:
                fields = decoder.decode(bytes.fromhex(raw), raw=True)
                expected.append("".join(("+" if f.indexable else "!") + f[0].hex() + ":" + f[1].hex() for f in fields))
            results = execute(group)
            self.assertEqual([line.partition("|")[0] for line in results], expected)
            if index == 2:
                self.assertEqual([line.partition("|")[2] for line in results], group)

    def test_sequences(self):
        rng = random.Random(821)
        for limit in (0, 73, 256, 4096) * 25:
            source = hpack.Encoder()
            source.header_table_size = limit
            encoded = ["=" + str(limit)]
            expected = []
            for i in range(100):
                fields = [(b":method", b"POST"), (b":path", b"/a"), (b"x-test", str(i % 3).encode()),
                          (rng.choice([b"cookie", b"authorization", b"set-cookie", b"x-secret"]),
                           bytes([i, 255, 0, 128]), True),
                          (b"x-repeat", b"low entropy data" * (i % 4)),
                          (b"x-random", rng.randbytes(i))]
                if i == 11:
                    fields.append((b"all", bytes(range(256))))
                if i == 17:
                    source.header_table_size = 0
                    source.header_table_size = limit
                    encoded.extend(["=0", "=" + str(limit)])
                encoded.append(source.encode(fields, huffman=i % 3 != 0).hex())
                expected.append(fields)
            result = execute(encoded)
            self.assertEqual(len(result), len(expected))
            sink = hpack.Decoder()
            sink.max_allowed_table_size = limit
            for i, (line, fields) in enumerate(zip(result, expected)):
                with self.subTest(limit=limit, block=i):
                    want = "".join(("!" if len(f) == 3 else "+") + f[0].hex() + ":" + f[1].hex() for f in fields)
                    shown, sep, data = line.partition("|")
                    self.assertTrue(sep, line[:100])
                    self.assertEqual(shown, want)
                    decoded = sink.decode(bytes.fromhex(data), raw=True)
                    self.assertEqual(decoded, [f[:2] for f in fields])
                    self.assertFalse(decoded[3].indexable)

    def test_sensitive(self):
        fields = [(name, b"example") for name in (b"authorization", b"cookie", b"set-cookie", b"proxy-authorization")]
        data = hpack.Encoder().encode(fields)
        reply = execute([data.hex()])[0].split("|")[1]
        decoded = hpack.Decoder().decode(bytes.fromhex(reply), raw=True)
        self.assertEqual(fields, decoded)
        self.assertFalse(any(field.indexable for field in decoded))

    def test_invalid(self):
        bad = [
            "80", "be", "ff", "ff8080808010", "ff808080808000", "00", "0001", "4000",
            "0081ff00", "0084ffffffff00", "00810000", "00811800", "40820100",
            "3fe21f", "8220", "202020", "2120", "00036162630500", "82" * 400,
        ]
        self.assertEqual(execute([arg for block in bad for arg in ("-", block)]),
                         ["Http2Error.compressionError"] * len(bad))


if __name__ == "__main__":
    APP = sys.argv.pop(1)
    unittest.main()
