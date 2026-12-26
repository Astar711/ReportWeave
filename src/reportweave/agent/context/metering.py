"""Offline model-specific counting. No request or credentials leave this process."""
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import json
import logging
from math import ceil

from langchain_core.messages import convert_to_openai_messages
from langchain_core.utils.function_calling import convert_to_openai_tool

from .budget import TiktokenCounter

ROOT = Path("artifacts/tokenizers/v4-flash")
REVISION = "60d8d70770c6776ff598c94bb586a859a38244f1"
FILES = {
    "encoding/encoding_dsv4.py": "bdbd57c132a1b3725042323d02b98b9d1df28e5f388f134399555d041f5055e0",
    "tokenizer.json": "8f9f37ca37fdc4f5fd36d5cf4d3b0e8392edb4e894fd10cc0d70b4957c8633cf",
    "LICENSE": "f2c6c602815669d292889e5be8c802f2ed950653b77999b1584e8e6aed25d040",
}


def wire_messages(messages):
    wire = convert_to_openai_messages(list(messages))
    for msg in wire:
        if msg["role"] == "tool":
            msg.pop("name", None)
    return wire


def checked(name, data):
    if sha256(data).hexdigest() != FILES[name]:
        raise ValueError(f"Unexpected V4 asset hash: {name}")
    return data


def calibrated_margin(errors, cold=1024):
    """One-sided p99 of actual minus estimate, with a floor for schema/template drift."""
    if len(errors) < 32:
        return cold
    return max(128, sorted(errors)[ceil(.99 * len(errors))-1] + 64)


class V4Counter:
    """Count the pinned public chat template. Hosted model usage remains authoritative."""
    is_estimated = True

    def __init__(self, root=ROOT):
        from tokenizers import Tokenizer
        # Execute only the verified, immutable bytes, never a cached .pyc or unverified download.
        script = "encoding/encoding_dsv4.py"
        data = checked(script, (root / Path(script).name).read_bytes())
        namespace = {}
        exec(compile(data, script, "exec"), namespace)
        self.encode = namespace["encode_messages"]
        self.tokenizer = Tokenizer.from_buffer(checked("tokenizer.json", (root / "tokenizer.json").read_bytes()))
        self.margins = {}
        profile = root / "calibration.json"
        if profile.exists():
            saved = json.loads(profile.read_bytes())
            if saved.get("revision") == REVISION and saved.get("model") == "deepseek-v4-flash":
                self.margins = {k: calibrated_margin(v) for k,v in saved["errors"].items()}

    def size(self, text):
        return len(self.tokenizer.encode(text, add_special_tokens=False).ids)

    def count_wire(self, messages, *, tools=None, response_format=None):
        wire = [dict(m) for m in messages]
        if not wire or wire[0]["role"] != "system":
            wire.insert(0, {"role": "system", "content": ""})
        if tools:
            wire[0]["tools"] = tools
        if response_format:
            wire[0]["response_format"] = response_format
        return self.size(self.encode(wire, thinking_mode="chat"))

    def count_request(self, messages, tools=()):
        return self.count_wire(wire_messages(messages), tools=[convert_to_openai_tool(t) for t in tools])


@lru_cache(maxsize=1)
def v4_counter():
    return V4Counter()


def select_counter(model):
    if model == "deepseek-v4-flash":
        try:
            return v4_counter()
        except (ImportError, FileNotFoundError):
            logging.getLogger(__name__).warning("V4 assets unavailable, using cl100k_base with cold margin")
    return TiktokenCounter()


def count_payload(counter, messages, params):
    if isinstance(counter, V4Counter):
        return counter.count_wire(messages, tools=params.get("tools"), response_format=params.get("response_format"))
    raw = json.dumps([messages, params], ensure_ascii=False)
    return len(counter.encoding.encode_ordinary(raw))
