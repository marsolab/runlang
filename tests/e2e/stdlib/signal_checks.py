"""Deliver signals only to the instrumented subprocess running this fixture."""
from contextlib import contextmanager
import os
import selectors
import signal
import subprocess


@contextmanager
def process(app, mode, workers):
    with subprocess.Popen([app, mode], bufsize=0, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=dict(os.environ, RUN_MAXPROCS=str(workers))) as proc:
        try:
            def receive(expected):
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    if not selector.select(6):
                        raise AssertionError(f"{mode}: timed out waiting for {expected}")
                    line = proc.stdout.readline().decode().strip()
                    if line != expected:
                        message = proc.stderr.read().decode() if proc.poll() is not None else ""
                        raise AssertionError((mode, expected, line, proc.poll(), message))

            receive("ready")
            yield proc, receive
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def check(test, app):
    def finish(proc, status=0):
        stdout, stderr = proc.communicate(timeout=8)
        test.assertEqual((proc.returncode, stdout, stderr), (status, b"", b""))

    test.assertEqual(subprocess.check_output([app, "cancel"], timeout=12), b"cancelled\n")
    for workers in (1, 4):
        with process(app, "all", workers) as (p, read):
            for signo, name in [
                (signal.SIGINT, "interrupt"), (signal.SIGTERM, "terminate"), (signal.SIGHUP, "hangup"),
                (signal.SIGUSR1, "usr1"), (signal.SIGUSR2, "usr2"), (signal.SIGPIPE, "pipe"),
                (signal.SIGALRM, "alarm"), (signal.SIGCHLD, "child"), (signal.SIGCONT, "cont"),
                (signal.SIGTSTP, "stop"), (signal.SIGQUIT, "quit"),
            ]:
                p.send_signal(signo)
                read(name)
            read("default")
            p.send_signal(signal.SIGUSR1)
            finish(p, -signal.SIGUSR1)
        with process(app, "context", workers) as (p, read):
            p.send_signal(signal.SIGTERM)
            read("cancelled")
            read("default")
            p.send_signal(signal.SIGTERM)
            finish(p, -signal.SIGTERM)
        for mode in ("ignore", "reset"):
            with process(app, mode, workers) as (p, read):
                p.send_signal(signal.SIGUSR1)
                p.send_signal(signal.SIGUSR2)
                read("usr2")
                read("default")
                p.send_signal(signal.SIGUSR1)
                finish(p, -signal.SIGUSR1)
        with process(app, "two", workers) as (p, read):
            p.send_signal(signal.SIGUSR1)
            read("usr1")
            read("usr1")
            read("pipe")
            p.send_signal(signal.SIGUSR2)
            read("usr2")
            p.send_signal(signal.SIGUSR1)
            read("usr1")
            finish(p)
        with process(app, "full", workers) as (p, read):
            for _ in range(5):
                p.send_signal(signal.SIGUSR1)
            p.send_signal(signal.SIGUSR2)
            read("usr2")
            read("hangup")
            finish(p)
