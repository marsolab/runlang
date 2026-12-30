"""Local DNS oracle using only Python's standard library."""
from contextlib import contextmanager
import ipaddress
import socketserver
from struct import pack, unpack_from
import threading


def wire(name):
    return b"".join(bytes([len(s)]) + s.encode() for s in name.split(".")) + b"\0"


def reply(query, stream, requests):
    xid, flags, questions, answers, authority, extra = unpack_from("!6H", query)
    assert (flags, questions, answers, authority, extra) == (256, 1, 0, 0, 1)
    assert query[-11:] == pack("!BHHIH", 0, 41, 1232, 0, 0)
    pos = 12
    labels = []
    while query[pos]:
        n = query[pos]
        pos += 1
        labels.append(query[pos:pos+n].decode())
        pos += n
    name = ".".join(labels)
    qtype, klass = unpack_from("!HH", query, pos + 1)
    assert klass == 1
    question = query[12:pos+5]
    ptr = b"\xc0\x0c"
    requests.append((name, qtype, stream))
    flags = 0x8180
    rr = []

    def add(kind, data, owner=ptr):
        rr.append(owner + pack("!HHIH", kind, 1, 600, len(data)) + data)

    if name == "stream.example" and not stream:
        flags |= 0x0200
    elif name == "alias.example":
        add(5, wire("middle.example"))
    elif name == "middle.example":
        add(5, wire("dual.example"))
        if qtype == 1:
            add(1, b"\x01\x02\x03\x04", wire("unrelated.example"))
    elif name == "cycle.example":
        add(5, ptr)
    elif name in {"dual.example", "short.example"}:
        if qtype == 1:
            for _ in range(2):
                add(1, ipaddress.ip_address("192.0.2.1").packed)
        elif qtype == 28 and name == "dual.example":
            add(28, ipaddress.ip_address("2001:db8::1").packed)
        elif qtype == 15:
            for pref, host in [(20, b"mail2"), (10, b"mail1")]:
                add(15, pack("!HB", pref, len(host)) + host + ptr)
        elif qtype == 16:
            add(16, b"\x03abc\x00\x03def")
            add(16, b"\x03xyz")
            add(65534, b"ignored")
        elif qtype == 2:
            add(2, b"\x02ns" + ptr)
    elif name == "_chat._tcp.dual.example" and qtype == 33:
        for i in [2, 1]:
            add(33, pack("!HHH", 10 * i, i, 8080 + i) + wire(f"server{i}.example"))
    elif name == ipaddress.ip_address("198.51.100.7").reverse_pointer and qtype == 12:
        add(12, wire("v4.example"))
    elif name == ipaddress.ip_address("2001:db8::1").reverse_pointer and qtype == 12:
        add(12, wire("v6.example"))
    elif name.startswith("cut-"):
        add(16, b"\x03abc\x03def")
    elif name in {"stream.example", "ignore.example"}:
        add(16, b"\x02ok")
    elif name == "nodata.example":
        pass
    elif name == "fail.example":
        flags |= 2
    elif name == "timeout.example":
        return []
    elif name == "pointer.example":
        add(16, b"\x01x", pack("!H", 0xC000 + 12 + len(question)))
    elif name == "short-label.example":
        add(16, b"\x01x", b"\x3fshort")
    elif name == "short-data.example":
        add(16, b"\x01x")
        rr[-1] = rr[-1][:-1]
    elif name == "short-txt.example":
        add(16, b"\x03x")
    elif name == "bad-question.example":
        question = b"\x01x\0\0\x10\0\x01"
    elif name == "bad-qr.example":
        flags &= 0x7fff
    else:
        flags |= 3
    packet = pack("!6H", xid, flags, 1, len(rr), 0, 0) + question + b"".join(rr)
    if name == "ignore.example":
        return [pack("!H", xid ^ 1) + packet[2:], packet]
    if name.startswith("cut-"):
        return [packet[:int(labels[0][4:])]]
    return [packet]


@contextmanager
def server():
    requests = []
    errors = []

    class Stream(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                self.connection.settimeout(5)
                n = unpack_from("!H", self.rfile.read(2))[0]
                for packet in reply(self.rfile.read(n), True, requests):
                    self.wfile.write(pack("!H", len(packet)))
                    self.wfile.write(packet)
            except Exception as exc:
                errors.append(exc)

    class Datagram(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                query, sock = self.request
                for packet in reply(query, False, requests):
                    sock.sendto(packet, self.client_address)
            except Exception as exc:
                errors.append(exc)

    with socketserver.TCPServer(("127.0.0.1", 0), Stream) as tcp, \
            socketserver.UDPServer(tcp.server_address, Datagram) as udp:
        threads = [threading.Thread(target=s.serve_forever, args=(0.03,), daemon=True) for s in [tcp, udp]]
        for thread in threads:
            thread.start()
        try:
            yield tcp.server_address[1], requests
        finally:
            for s in [tcp, udp]:
                s.shutdown()
            for thread in threads:
                thread.join()
    assert not errors, errors
