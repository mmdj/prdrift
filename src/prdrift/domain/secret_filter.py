"""Secret filter: keep secrets in PR code away from the LLM and the embedder (PRD NFR-6).

A key committed by mistake would otherwise leave with the diff or with a code chunk and reach a
third-party provider. Two rules: a file whose name marks it as a secret store is dropped whole,
and in any other text the values of known secret formats are replaced by a marker. The rules are
our own regular expressions; a pattern that misses a format lets that secret through, so new
formats are added here.

Masking never moves a line: changed-line ranges of the diff and evidence quotes still point to the
right lines after it. A secret value never leaves this module: the result holds only the masked
text and how many values of each kind were masked.
"""

import re
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel

SecretKind = Literal[
    "private_key",
    "aws_access_key_id",
    "aws_secret_access_key",
    "github_token",
    "slack_token",
    "stripe_live_key",
    "google_api_key",
    "anthropic_api_key",
    "openai_api_key",
    "groq_api_key",
    "huggingface_token",
    "jwt",
]

# File names (lower case, any folder) that hold secrets and nothing a check needs.
SECRET_STORE_NAME_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_ed25519*",
    "*.keystore",
    "credentials.json",
)
# Templates of a .env file: they list the variable names without values, and the code reads them.
NOT_SECRET_STORE_NAMES = frozenset({".env.example", ".env.sample", ".env.template"})

# "-----BEGIN RSA PRIVATE KEY-----", "-----BEGIN OPENSSH PRIVATE KEY-----",
# "-----BEGIN PGP PRIVATE KEY BLOCK-----" and the plain "-----BEGIN PRIVATE KEY-----".
PRIVATE_KEY_BEGIN_PATTERN = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
PRIVATE_KEY_END_PATTERN = re.compile(r"-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
# Inside a key block only the key is masked: the indent and a diff marker ("+", "-" or a space)
# at the start of the line stay, so that a masked diff still parses as a diff. In a plain file a
# key line may start with "+", a base64 letter: one letter of a key is kept then, which is harmless.
LINE_PREFIX_PATTERN = re.compile(r"[+\- ]?\s*")
# A line of a diff that starts a new file or a new hunk is never part of a key. It ends a key block
# whose END line is outside the hunk, so that the rest of the diff is not masked away.
DIFF_STRUCTURE_PREFIXES = ("diff --git ", "@@ ")

# One-line secret formats, in the order they are tried. Order matters where one prefix starts
# another: an Anthropic key "sk-ant-..." must be masked before the OpenAI rule sees "sk-...".
# The edges "(?<![A-Za-z0-9_])" and "(?![A-Za-z0-9_-])" stop a match inside a longer word, such
# as a base64 line that happens to hold the same letters. A "-" before a value is allowed on
# purpose: it is the diff marker of a removed line, and a removed key must be masked too.
# A pattern with a group "name" keeps that group: only the value after the name is masked.
VALUE_PATTERNS: tuple[tuple[SecretKind, re.Pattern[str]], ...] = (
    (
        "aws_access_key_id",
        re.compile(r"(?<![A-Za-z0-9_])(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}(?![A-Za-z0-9_-])"),
    ),
    # The secret half of an AWS key pair has no prefix of its own: 40 base64 letters are found
    # only after their usual name, as in "AWS_SECRET_ACCESS_KEY=" or '"AwsSecretAccessKey": "'.
    (
        "aws_secret_access_key",
        re.compile(
            r"(?P<name>aws_?secret_?access_?key[\"']?\s*[:=]\s*[\"']?)"
            r"[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=])",
            re.IGNORECASE,
        ),
    ),
    (
        "github_token",
        re.compile(
            r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"
            r"(?![A-Za-z0-9_-])"
        ),
    ),
    ("slack_token", re.compile(r"(?<![A-Za-z0-9_])xox[a-z]-[A-Za-z0-9-]{10,}")),
    (
        "stripe_live_key",
        re.compile(r"(?<![A-Za-z0-9_])(?:sk|rk)_live_[A-Za-z0-9]{16,}(?![A-Za-z0-9_-])"),
    ),
    ("google_api_key", re.compile(r"(?<![A-Za-z0-9_])AIza[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])")),
    ("anthropic_api_key", re.compile(r"(?<![A-Za-z0-9_])sk-ant-[A-Za-z0-9_-]{20,}")),
    (
        "openai_api_key",
        re.compile(r"(?<![A-Za-z0-9_])sk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{32,}"),
    ),
    ("groq_api_key", re.compile(r"(?<![A-Za-z0-9_])gsk_[A-Za-z0-9]{48,}(?![A-Za-z0-9_-])")),
    # An identifier such as "hf_model_name" stays: the "_" after "hf_model" ends the run of letters.
    (
        "huggingface_token",
        re.compile(r"(?<![A-Za-z0-9_])hf_[A-Za-z0-9]{30,}(?![A-Za-z0-9_-])"),
    ),
    # Header and payload of a JWT are base64 of a JSON object, so both start with "eyJ" ('{"').
    (
        "jwt",
        re.compile(
            r"(?<![A-Za-z0-9_])eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
        ),
    ),
)


class MaskedText(BaseModel, frozen=True):
    """A text with its secrets masked, and how many values of each kind were masked."""

    text: str
    # Only kinds with at least one masked value; a private key block counts once, whatever its
    # number of lines.
    masked_counts: dict[SecretKind, int]

    @property
    def masked_total(self) -> int:
        """Return how many secret values were masked in the whole text."""
        return sum(self.masked_counts.values())


def make_marker(kind: SecretKind) -> str:
    """Return the marker that replaces a secret value of this kind."""
    return f"[REDACTED:{kind}]"


def is_secret_store_path(path: str) -> bool:
    """Return True when the file name marks the file as a secret store, which is never sent."""
    file_name = PurePosixPath(path.replace("\\", "/")).name.lower()
    if file_name in NOT_SECRET_STORE_NAMES:
        return False
    return any(fnmatchcase(file_name, pattern) for pattern in SECRET_STORE_NAME_PATTERNS)


def mask_secrets(text: str) -> MaskedText:
    """Return the text with every known secret value replaced by a marker, line for line."""
    masked_counts: Counter[SecretKind] = Counter()
    masked_lines = []
    is_inside_private_key = False
    # Only "\n" ends a line, as in split_into_lines(); a "\r" before it stays with its line, so
    # Windows line ends come back unchanged.
    for line in text.split("\n"):
        body = line.removesuffix("\r")
        line_end = line[len(body) :]
        if is_inside_private_key and body.startswith(DIFF_STRUCTURE_PREFIXES):
            is_inside_private_key = False
        if is_inside_private_key:
            body, is_inside_private_key = mask_private_key_inner_line(body, masked_counts)
        else:
            body, is_inside_private_key = mask_private_key_starts(body, masked_counts)
        # Text around a key marker, such as "API_KEY = " before a BEGIN line, may hold a value too.
        body = mask_secret_values(body, masked_counts)
        masked_lines.append(body + line_end)
    return MaskedText(text="\n".join(masked_lines), masked_counts=dict(masked_counts))


def mask_private_key_inner_line(body: str, masked_counts: Counter[SecretKind]) -> tuple[str, bool]:
    """Mask one line inside a private key block; return it and whether a block goes on."""
    marker = make_marker("private_key")
    # The pattern also matches an empty prefix, so match() always finds one; the "else" is only
    # there for the type checker, which cannot know it.
    prefix = LINE_PREFIX_PATTERN.match(body)
    prefix_end = prefix.end() if prefix else 0
    end_match = PRIVATE_KEY_END_PATTERN.search(body)
    if end_match is None:
        return body[:prefix_end] + marker, True
    # The prefix must stop where the END marker starts: its first "-" is part of the marker.
    # The text after the END marker, such as a closing quote, is not this key, but another key
    # may start in it.
    kept_start = body[: min(prefix_end, end_match.start())]
    rest, is_inside_private_key = mask_private_key_starts(body[end_match.end() :], masked_counts)
    return kept_start + marker + rest, is_inside_private_key


def mask_private_key_starts(body: str, masked_counts: Counter[SecretKind]) -> tuple[str, bool]:
    """Mask private key blocks that start on this line; return it and whether a block goes on."""
    marker = make_marker("private_key")
    masked_parts = []
    position = 0
    while True:
        begin_match = PRIVATE_KEY_BEGIN_PATTERN.search(body, position)
        if begin_match is None:
            masked_parts.append(body[position:])
            return "".join(masked_parts), False
        masked_counts["private_key"] += 1
        masked_parts.append(body[position : begin_match.start()] + marker)
        # A key written on one line, with "\n" escapes, as in a JSON string.
        end_match = PRIVATE_KEY_END_PATTERN.search(body, begin_match.end())
        if end_match is None:
            # The rest of this line and the next lines up to the END line belong to the key.
            return "".join(masked_parts), True
        position = end_match.end()


def mask_secret_values(body: str, masked_counts: Counter[SecretKind]) -> str:
    """Replace the one-line secret values in a line by their markers and count them."""
    for kind, pattern in VALUE_PATTERNS:
        replacement = make_marker(kind)
        if "name" in pattern.groupindex:
            replacement = r"\g<name>" + replacement
        body, replaced_count = pattern.subn(replacement, body)
        if replaced_count:
            masked_counts[kind] += replaced_count
    return body
