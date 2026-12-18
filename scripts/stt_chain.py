"""Provider-ordered speech-to-text with a 60-second skip and seconds-only usage.

MiMo ASR is tried first, then Groq, then the offline model. A provider that
fails, is rate limited, or returns no text is skipped for 60 seconds — never
retried in a loop inside one request. The key is read by name only and is
never printed, logged or stored.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

MIMO_BASE = os.environ.get("MIMO_ASR_BASE", "https://token-plan-sgp.xiaomimimo.com/v1")
MIMO_MODEL = "mimo-v2.5-asr"
MIMO_KEY_NAME = "MIMO_TOKENPLAN_API_KEY"
GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_MODELS = ("whisper-large-v3-turbo", "whisper-large-v3")
SKIP_SECONDS = 60
USAGE_LOG = Path.home() / ".master-ai-overseer" / "stt_usage.log"

_skipped_until: dict[str, float] = {}


class ProviderError(Exception):
    """One provider failed; rate-limited errors skip the whole provider."""

    def __init__(self, message: str, rate_limited: bool = False):
        super().__init__(message)
        self.rate_limited = rate_limited


def key_value(name: str, keychain: str | Path | None = None, env=None) -> str:
    """Read a named key from the environment, else the keychain, by name only."""
    source = env if env is not None else os.environ
    value = str(source.get(name) or "").strip()
    if value:
        return value
    path = Path(keychain or os.environ.get("MASTER_AI_KEYCHAIN")
                or (Path.home() / ".master_ai_keys"))
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return ""
    for line in lines:
        match = re.match(r"^\s*(?:export\s+)?([A-Za-z0-9_]+)=(.*)$", line)
        if match and match.group(1) == name:
            return match.group(2).strip().strip("\"'")
    return ""


def audio_seconds(path: str | Path) -> float:
    """Input length in seconds, for quota accounting only (no audio, no text)."""
    try:
        import wave

        with wave.open(str(path), "rb") as handle:
            return round(handle.getnframes() / float(handle.getframerate()), 2)
    except Exception:
        pass
    try:
        import subprocess

        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=5,
        )
        return round(float(result.stdout.strip()), 2) if result.returncode == 0 else 0.0
    except Exception:
        return 0.0


def log_audio_seconds(provider: str, seconds: float, now=None) -> None:
    """Append one accounting line: timestamp, provider and seconds. No text/key."""
    entry = {
        "ts": (now or time.time()),
        "provider": str(provider),
        "audio_seconds": round(float(seconds), 2),
    }
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with USAGE_LOG.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def is_skipped(provider: str, now=None) -> bool:
    return float(_skipped_until.get(provider, 0)) > float(now if now is not None else time.time())


def skip(provider: str, now=None) -> None:
    _skipped_until[provider] = float(now if now is not None else time.time()) + SKIP_SECONDS


def mimo_transcribe(
    path: str | Path,
    key: str | None = None,
    base: str | None = None,
    opener=None,
    auth_header: str = "api-key",
) -> str:
    """Send one WAV/MP3 to MiMo's OpenAI-compatible /chat/completions ASR."""
    source = Path(path)
    suffix = source.suffix.lower()
    mime = "audio/wav" if suffix == ".wav" else "audio/mpeg"
    if suffix not in (".wav", ".mp3"):
        raise ProviderError("unsupported audio format")
    token = key if key is not None else key_value(MIMO_KEY_NAME)
    if not token:
        raise ProviderError("no MiMo key")
    data_url = f"data:{mime};base64," + base64.b64encode(source.read_bytes()).decode("ascii")
    payload = {
        "model": MIMO_MODEL,
        "messages": [{
            "role": "user",
            "content": [{"type": "input_audio", "input_audio": {"data": data_url}}],
        }],
        "asr_options": {"language": "auto"},
    }
    url = (base or MIMO_BASE).rstrip("/") + "/chat/completions"
    headers = {
        "Content-Type": "application/json",
        auth_header: (f"Bearer {token}" if auth_header == "Authorization" else token),
    }
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=headers, method="POST"
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(request, timeout=60) as response:
            body = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise ProviderError("MiMo HTTP error", rate_limited=exc.code in (402, 429)) from None
    except Exception:
        raise ProviderError("MiMo request failed") from None
    try:
        return str(body["choices"][0]["message"]["content"]).strip()
    except (KeyError, IndexError, TypeError):
        raise ProviderError("MiMo response had no transcript") from None


def groq_transcribe(path, key=None, opener=None):
    """Sync Groq transcription: turbo first, large-v3 only on HTTP 429."""
    token = key if key is not None else key_value("GROQ_API_KEY")
    if not token:
        raise ProviderError("no Groq key")
    data = Path(path).read_bytes()
    name = Path(path).name
    for index, model in enumerate(GROQ_MODELS):
        boundary = "----sttchain" + os.urandom(12).hex()
        parts = []
        for field, value in (("model", model),):
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"\r\n\r\n"
                f"{value}\r\n".encode()
            )
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"{name}\"\r\nContent-Type: audio/wav\r\n\r\n".encode()
            + data + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode())
        request = urllib.request.Request(
            GROQ_URL, data=b"".join(parts), method="POST",
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        open_fn = opener or urllib.request.urlopen
        try:
            with open_fn(request, timeout=60) as response:
                body = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and index + 1 < len(GROQ_MODELS):
                continue
            raise ProviderError("Groq HTTP error", rate_limited=exc.code == 429) from None
        except Exception:
            raise ProviderError("Groq request failed") from None
        return str(body.get("text") or "").strip()
    raise ProviderError("Groq rate limited", rate_limited=True)


def transcribe_chain(path, providers, *, now=None, log=None):
    """Try providers in order; skip a failed one for 60 s and keep going.

    `providers` is an ordered list of `(name, callable)`; each callable takes
    the audio path and returns text or raises. Returns `(text, provider)`.
    """
    seconds = audio_seconds(path)
    if log is not None:
        log("chain", seconds)
    for name, call in providers:
        if is_skipped(name, now=now):
            continue
        try:
            text = str(call(path) or "").strip()
        except Exception:
            skip(name, now=now)
            continue
        if not text:
            skip(name, now=now)
            continue
        return text, name
    return "", ""
