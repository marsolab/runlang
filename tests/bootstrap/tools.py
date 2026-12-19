"""Exercise installed native tools, including interactive protocol framing."""
import argparse
import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]


class Session:
    def __init__(self, process):
        self.process = process

    async def send(self, message):
        data = json.dumps(message).encode()
        self.process.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
        await self.process.stdin.drain()

    async def receive(self):
        header = await asyncio.wait_for(self.process.stdout.readuntil(b"\r\n\r\n"), 30)
        length = int(header.decode().split(":")[1].strip())
        data = await asyncio.wait_for(self.process.stdout.readexactly(length), 10)
        return json.loads(data)

    async def exchange(self, message):
        await self.send(message)
        return await self.receive()


async def lsp(channel):
    doc = {"uri": "file:///unsaved.run"}
    source = "package main\nfun main() {\n    value := 42\n    fmt.println(value)\n}\n"

    async def call(method, params, seq=None):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if seq is not None:
            msg["id"] = seq
        return await channel.exchange(msg)

    init = await call("initialize", {}, 1)
    assert init["result"]["capabilities"]["hoverProvider"]
    opened = await call("textDocument/didOpen", {"textDocument": dict(doc, text=source)})
    assert opened["params"]["diagnostics"] == []
    pos = {"textDocument": doc, "position": {"line": 3, "character": 17}}
    definition = (await call("textDocument/definition", pos, 2))["result"]
    assert definition["uri"] == doc["uri"] and definition["range"]["start"]["line"] == 2
    hover = (await call("textDocument/hover", pos, 3))["result"]
    assert "variable" in hover["contents"]["value"]
    completion = (await call("textDocument/completion", pos, 4))["result"]
    assert any(item["label"] == "value" for item in completion)
    changed = await call("textDocument/didChange", {
        "textDocument": doc, "contentChanges": [{"text": "package main\nfun {"}]})
    assert changed["params"]["diagnostics"]
    closed = await call("textDocument/didClose", {"textDocument": doc})
    assert closed["params"]["diagnostics"] == []
    assert (await call("shutdown", {}, 5))["result"] is None


async def dap(channel, work, debug):
    sequence = 0

    async def request(command, **args):
        nonlocal sequence
        sequence += 1
        return await channel.exchange({"seq": sequence, "type": "request", "command": command, "arguments": args})

    assert (await request("initialize", adapterID="run"))["success"]
    assert (await channel.receive())["event"] == "initialized"
    assert not (await request("launch"))["success"]
    assert (await request("threads"))["body"]["threads"][0]["name"] == "main"
    if debug:
        source = work / "debug program.run"
        source.write_text('package main\nuse "fmt"\npub fun main() {\n    fmt.println(42)\n}\n')
        response = await request("launch", program=str(source))
        assert response["success"], response
        bp = await request("setBreakpoints", source={"path": str(source)}, breakpoints=[{"line": 4}])
        assert bp["body"]["breakpoints"][0]["verified"], bp
        assert (await request("configurationDone"))["success"]
        assert (await request("continue"))["success"]
        stop = await channel.receive()
        assert stop["event"] == "stopped" and stop["body"]["reason"] == "breakpoint", stop
    assert (await request("disconnect"))["success"]


async def protocol(compiler, command, work, debug):
    p = await asyncio.create_subprocess_exec(compiler, command, cwd=work,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        channel = Session(p)
        if command == "lsp":
            await lsp(channel)
        else:
            await dap(channel, work, debug)
        p.stdin.close()
        stdout, stderr = await asyncio.wait_for(p.communicate(), 15)
        assert (p.returncode, stdout, stderr) == (0, b"", b""), (p.returncode, stdout, stderr)
    finally:
        if p.returncode is None:
            p.stdin.close()
            await p.stdin.wait_closed()
            try:
                await asyncio.wait_for(p.communicate(), 3)
            except asyncio.TimeoutError:
                p.kill()
                await p.communicate()


def format_corpus(compiler, baseline, work):
    copies = []
    for i, exe in enumerate((baseline, compiler)):
        folder = work / str(i)
        shutil.copytree(ROOT / "tests/e2e/cases", folder / "cases")
        results = []
        for args in (["--check", "cases"], ["cases"], ["--check", "cases"]):
            result = subprocess.run([exe, "fmt", *args], cwd=folder, capture_output=True, timeout=180)
            results.append((result.returncode, sorted(result.stdout.splitlines()), sorted(result.stderr.splitlines())))
        copies.append((results, {f.name: f.read_bytes() for f in (folder / "cases").glob("*.run")}))
    assert copies[0] == copies[1], "formatter results diverged from baseline"
    print(f"Formatter matched on {len(copies[0][1])} files")


def format_goldens(compiler, golden_file, work):
    examples = json.loads(golden_file.read_text())
    for case in examples:
        source = work / "example.run"
        source.write_bytes(case["source"].encode())
        subprocess.run([compiler, "fmt", source], check=True, capture_output=True)
        assert source.read_bytes() == case["formatted"].encode(), case["name"]
        subprocess.run([compiler, "fmt", "--check", source], check=True, capture_output=True)
    print(f"Formatter matched {len(examples)} goldens")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--formatter-goldens", type=Path, default=ROOT / "tests/unit/formatter.json")
    parser.add_argument("--debugger", action="store_true", help="exercise an installed GDB or LLDB-MI with a source breakpoint")
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    with tempfile.TemporaryDirectory() as td:
        work = Path(td).resolve()
        for command in ("lsp", "debug"):
            asyncio.run(protocol(compiler, command, work, args.debugger))
            print(f"{command} passed")
        format_goldens(compiler, args.formatter_goldens, work)
        if args.baseline:
            format_corpus(compiler, args.baseline.resolve(), work)


if __name__ == "__main__":
    main()
