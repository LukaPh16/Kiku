"""Run Ollama only while Kiku runs: start `ollama serve` if nothing answers, stop it on exit.

If Ollama is already up (e.g. the system service), Kiku uses it and leaves it running;
Llm.close() still unloads the model so it doesn't sit in RAM after Kiku quits.
"""
import ctypes
import os
import signal
import subprocess
import time
import urllib.request

import config

PR_SET_PDEATHSIG = 1


def _log(msg):
    print(f"[KIKU] ollama: {msg}", flush=True)


def is_up():
    try:
        urllib.request.urlopen(config.OLLAMA_HOST + "/api/version", timeout=0.5).close()
        return True
    except Exception:
        return False


def _die_with_kiku():
    """In the child: the kernel sends SIGTERM if Kiku dies, even on a crash or kill -9."""
    ctypes.CDLL("libc.so.6", use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)


class OllamaServer:
    def __init__(self):
        """Start the server (call from the main thread: the death signal follows the thread that forks)."""
        self.proc = None
        if not config.OLLAMA_MANAGE:
            return
        if is_up():
            _log(f"already running at {config.OLLAMA_HOST} (system service?); using it, "
                 f"not stopping it on exit")
            return
        env = dict(os.environ, OLLAMA_HOST=config.OLLAMA_HOST, OLLAMA_NOPRUNE="1")
        if config.OLLAMA_MODELS:
            env["OLLAMA_MODELS"] = config.OLLAMA_MODELS
        os.makedirs(os.path.dirname(config.OLLAMA_LOG), exist_ok=True)
        try:
            with open(config.OLLAMA_LOG, "w") as logf:
                self.proc = subprocess.Popen([config.OLLAMA_BIN, "serve"], env=env, stdin=subprocess.DEVNULL,
                                             stdout=logf, stderr=subprocess.STDOUT,
                                             start_new_session=True,   # Ctrl+C goes to Kiku only
                                             preexec_fn=_die_with_kiku)
        except OSError as e:
            _log(f"WARNING: could not start {config.OLLAMA_BIN} ({e!r})")
            return
        _log(f"started ollama serve (pid {self.proc.pid}, log {config.OLLAMA_LOG})")

    def wait_ready(self):
        """Block until the server answers (or OLLAMA_START_TIMEOUT_S). Safe from any thread."""
        if self.proc is None:
            return
        t = time.monotonic()
        while time.monotonic() - t < config.OLLAMA_START_TIMEOUT_S:
            if self.proc.poll() is not None:
                _log(f"WARNING: ollama serve exited ({self.proc.returncode}); see {config.OLLAMA_LOG}")
                return
            if is_up():
                _log(f"up in {(time.monotonic() - t) * 1000:.0f} ms")
                return
            time.sleep(0.1)
        _log(f"WARNING: not answering after {config.OLLAMA_START_TIMEOUT_S} s; see {config.OLLAMA_LOG}")

    def close(self):
        """Stop the server Kiku started (its model runner goes with it). No-op if Kiku didn't start it."""
        if self.proc is None or self.proc.poll() is not None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        _log("stopped ollama serve")
