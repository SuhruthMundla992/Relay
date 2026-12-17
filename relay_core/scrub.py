"""Removes secrets from prompts before they are shared. See scrub.md.

Pure: text in, cleaned text out. Runs on the laptop (relay hook), so a secret
never leaves it. Four kinds of secret, checked in this order:
1. values from the project's local .env (the most reliable: they're your real secrets);
2. known key formats (sk-..., ghp_..., AKIA..., private key blocks, JWTs...);
3. passwords in connection strings and after words like "password=" or "token:";
4. long random-looking strings that are probably keys (the backstop).

A wrongly removed string is harmless (only the shared copy changes; the agent
still sees the whole prompt), a leaked key isn't. So it leans towards removing,
except for things prompts mention all the time: file paths, git commit hashes,
UUIDs and code identifiers.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

REMOVED = "[secret removed]"
ENV_MIN = 8  # shorter .env values (DEBUG=1, PORT=8000) would match all over ordinary text

# Known formats. Each match is removed whole.
KNOWN = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.DOTALL),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"),  # Anthropic
    re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}"),  # OpenAI
    re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}"),  # Stripe
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),  # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}"),  # GitHub fine-grained tokens
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"),  # GitLab
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),  # AWS access key ids
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),  # Google API keys
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),  # Slack
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),  # Hugging Face
    re.compile(r"\bnpm_[A-Za-z0-9]{36}"),  # npm
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),  # JWTs (Supabase keys too)
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}=*"),
]

# Only part of the match is secret: group "s" is removed, the rest kept so the prompt still reads.
PARTS = [
    # scheme://user:PASSWORD@host
    re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:(?P<s>[^\s@/]+)@", re.IGNORECASE),
    # password=..., api_key: "...", SECRET_TOKEN = ...
    re.compile(r"(?i)\b[\w-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)"
               r"[\w-]*\s*[:=]\s*[\"']?(?P<s>[^\s\"']{4,})"),
    # "my password is hunter22", "the api key is ..."
    re.compile(r"(?i)\b(?:password|passcode|api key|secret key|access token|token)\s+is\s+[\"']?(?P<s>[^\s\"',;]{4,})"),
]

# The backstop: a long run of key-like characters (no "/" or ".", so paths and domains stay whole).
CANDIDATE = re.compile(r"[A-Za-z0-9_+=-]{20,}")
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
HEX = re.compile(r"[0-9a-fA-F]+")


@dataclass(frozen=True)
class Scrubbed:
    text: str
    removed: int  # how many secrets were taken out, so the hook can say so


def scrub(text: str, env_values: Iterable[str] = ()) -> Scrubbed:
    """The text with every secret replaced by REMOVED."""
    removed = 0

    # 1. Your .env values: longest first, so a value inside another is handled once.
    for value in sorted({v.strip() for v in env_values if v and len(v.strip()) >= ENV_MIN}, key=len, reverse=True):
        count = text.count(value)
        if count:
            text = text.replace(value, REMOVED)
            removed += count

    # 2. Known formats.
    for pattern in KNOWN:
        text, count = pattern.subn(REMOVED, text)
        removed += count

    # 3. The secret part of "password=..." and connection strings.
    for pattern in PARTS:
        text, count = _replace_group(pattern, text)
        removed += count

    # 4. Anything else that looks like a key.
    def backstop(match: re.Match) -> str:
        nonlocal removed
        if _looks_random(match.group()):
            removed += 1
            return REMOVED
        return match.group()

    text = CANDIDATE.sub(backstop, text)
    return Scrubbed(text=text, removed=removed)


def _replace_group(pattern: re.Pattern, text: str) -> tuple[str, int]:
    count = 0

    def swap(match: re.Match) -> str:
        nonlocal count
        secret = match.group("s")
        if secret.startswith(REMOVED[:7]):
            return match.group()  # already removed by an earlier rule
        count += 1
        start, end = match.span("s")
        whole = match.group()
        return whole[:start - match.start()] + REMOVED + whole[end - match.start():]

    return pattern.sub(swap, text), count


def _looks_random(token: str) -> bool:
    """A key, not a word, an identifier, a commit hash or a UUID."""
    core = token.strip("_-+=")
    if len(core) < 20 or UUID.fullmatch(core):
        return False
    if HEX.fullmatch(core) and len(core) <= 40:
        return False  # git commit hashes (and short hex ids) come up in prompts all the time
    pieces = [p for p in re.split(r"[_-]+", core) if p]
    if len(pieces) > 1 and all(p.isalpha() or p.isdigit() for p in pieces):
        return False  # snake_case or kebab-case words: test_the_login_page, my-cool-app-2
    digits = sum(c.isdigit() for c in core)
    letters = sum(c.isalpha() for c in core)
    if digits < 2 or letters < 2:
        return False  # 2026_12_17_20261217, or a long word
    return _entropy(core) >= 3.5


def _entropy(text: str) -> float:
    """Bits per character: about 4 to 6 for random keys, lower for words and repeats."""
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())
