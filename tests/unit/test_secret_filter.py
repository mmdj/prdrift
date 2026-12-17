"""Tests for the secret filter: secret-store file names and masked secret values.

Every made-up key is built here from parts, so that no real-looking key is ever one literal in the
repository (secret scanners and GitHub push protection would flag it).
"""

import time

import pytest

from prdrift.domain.diff import ChangedFile, parse_unified_diff
from prdrift.domain.secret_filter import (
    filter_diff,
    is_secret_store_change,
    is_secret_store_path,
    mask_secrets,
)

AWS_KEY_ID = "AKIA" + "Z7QX" + "PLMN" * 3
GITHUB_TOKEN = "ghp" + "_" + "a1B2c3D4e5" * 4
AWS_SECRET_KEY = "wJalrXUtnFEMI" + "/K7MDENG" + "/bPxRfiCYEXAMPLEKEY"
GITHUB_TOKEN_BODY = "a1B2c3D4e5" * 4
GITHUB_FINE_GRAINED_TOKEN = "github" + "_pat_" + "11ABCDEFG0" * 3
SLACK_TOKEN = "xox" + "b-" + "1234567890-" + "abcdefABCDEF"
STRIPE_LIVE_KEY = "sk" + "_live_" + "51HqZt" * 4
STRIPE_RESTRICTED_KEY = "rk" + "_live_" + "51HqZt" * 4
GOOGLE_API_KEY = "AI" + "za" + "SyD-" + "q7Wm2Kx9Lp" * 3 + "R"
ANTHROPIC_KEY = "sk" + "-ant-" + "api03-" + "Zq8Xw7Vu6T" * 4
GROQ_KEY = "gsk" + "_" + "Rt5Yu7Io9P" * 5 + "a1"
HUGGINGFACE_TOKEN = "hf" + "_" + "QwErTyUiOp" * 3 + "Asdf"
OPENAI_KEY = "sk" + "-proj-" + "Hk3Lm9Nq2R" * 4
JWT = (
    "ey"
    + "JhbGciOiJIUzI1NiJ9"
    + "."
    + "ey"
    + "JzdWIiOiIxMjM0NTY3ODkwIn0"
    + "."
    + "dBjftJeZ4CVP" * 2
)
PRIVATE_KEY_BEGIN = "-----BEGIN RSA " + "PRIVATE KEY-----"
PRIVATE_KEY_END = "-----END RSA " + "PRIVATE KEY-----"
KEY_BODY_LINE = "MIIEpAIBAAKCAQEA" + "x9Lq" * 10


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "deploy/.env",
        ".env.production",
        "config/.ENV.local",
        "certs/server.pem",
        "tls.key",
        "keys/store.P12",
        "client.pfx",
        "home/.ssh/id_rsa",
        "id_rsa.pub",
        "id_ed25519",
        "android/release.keystore",
        "gcp/credentials.json",
        "windows\\folder\\.env",
    ],
)
def test_a_secret_store_file_is_found_by_name(path: str):
    assert is_secret_store_path(path)


@pytest.mark.parametrize(
    "path",
    [
        ".env.example",
        "app/.env.sample",
        ".env.TEMPLATE",
        "src/env.py",
        "src/keys.py",
        "docs/credentials.md",
        "my.environment",
        "",
    ],
)
def test_an_ordinary_file_is_not_a_secret_store(path: str):
    assert not is_secret_store_path(path)


@pytest.mark.parametrize(
    ("secret", "kind"),
    [
        (AWS_KEY_ID, "aws_access_key_id"),
        (GITHUB_TOKEN, "github_token"),
        ("gho" + "_" + GITHUB_TOKEN_BODY, "github_token"),
        ("ghs" + "_" + GITHUB_TOKEN_BODY, "github_token"),
        ("ghu" + "_" + GITHUB_TOKEN_BODY, "github_token"),
        ("ghr" + "_" + GITHUB_TOKEN_BODY, "github_token"),
        (GITHUB_FINE_GRAINED_TOKEN, "github_token"),
        (SLACK_TOKEN, "slack_token"),
        (STRIPE_LIVE_KEY, "stripe_live_key"),
        (STRIPE_RESTRICTED_KEY, "stripe_live_key"),
        (GOOGLE_API_KEY, "google_api_key"),
        (ANTHROPIC_KEY, "anthropic_api_key"),
        (OPENAI_KEY, "openai_api_key"),
        (GROQ_KEY, "groq_api_key"),
        (HUGGINGFACE_TOKEN, "huggingface_token"),
        (JWT, "jwt"),
    ],
)
def test_each_known_secret_format_is_masked(secret: str, kind: str):
    result = mask_secrets(f'API_KEY = "{secret}"\n')

    assert result.text == f'API_KEY = "[REDACTED:{kind}]"\n'
    assert result.masked_counts == {kind: 1}
    assert secret not in repr(result)


@pytest.mark.parametrize(
    ("line", "masked_line"),
    [
        (
            f"AWS_SECRET_ACCESS_KEY={AWS_SECRET_KEY}",
            "AWS_SECRET_ACCESS_KEY=[REDACTED:aws_secret_access_key]",
        ),
        (
            f'aws_secret_access_key = "{AWS_SECRET_KEY}"',
            'aws_secret_access_key = "[REDACTED:aws_secret_access_key]"',
        ),
        (
            f'"AwsSecretAccessKey": "{AWS_SECRET_KEY}",',
            '"AwsSecretAccessKey": "[REDACTED:aws_secret_access_key]",',
        ),
    ],
)
def test_an_aws_secret_access_key_is_masked_after_its_name(line: str, masked_line: str):
    result = mask_secrets(line)

    assert result.text == masked_line
    assert result.masked_counts == {"aws_secret_access_key": 1}


def test_a_secret_at_the_start_of_a_removed_diff_line_is_masked():
    result = mask_secrets(f"-{GITHUB_TOKEN}\n+token = os.environ['GITHUB_TOKEN']")

    assert result.text == "-[REDACTED:github_token]\n+token = os.environ['GITHUB_TOKEN']"


@pytest.mark.parametrize(
    ("line", "masked_line"),
    [
        (f"-{JWT}", "-[REDACTED:jwt]"),
        (f"+{JWT}", "+[REDACTED:jwt]"),
        (f"Authorization: Bearer {JWT}", "Authorization: Bearer [REDACTED:jwt]"),
        (f"token=-{JWT}", "token=-[REDACTED:jwt]"),
    ],
)
def test_a_jwt_is_masked_after_a_diff_marker_a_space_or_a_sign(line: str, masked_line: str):
    assert mask_secrets(line).text == masked_line


def test_a_jwt_glued_to_a_word_by_a_dash_stays():
    # The price of a JWT rule that never reads a line twice: "abc-eyJ..." is one word, not a token.
    line = f"id = 'abc-{JWT}'"

    assert mask_secrets(line).text == line


@pytest.mark.parametrize(
    "unit", ["-eyJ", "--eyJ", "=-eyJ", " -eyJ", "-eyJabcdefghijk.", "-ghp_", "-sk-"]
)
def test_a_long_hostile_line_is_masked_in_linear_time(unit: str):
    # One line of 400 000 characters, twice the diff limit. A rule that scans to the end of the
    # line from each start takes minutes here; every rule must stay well under a second.
    line = unit * (400_000 // len(unit))

    started = time.perf_counter()
    mask_secrets(line)

    assert time.perf_counter() - started < 1.0


def test_a_secret_after_a_dash_in_a_name_is_masked():
    assert mask_secrets(f"key-{AWS_KEY_ID}").text == "key-[REDACTED:aws_access_key_id]"


def test_a_text_without_secrets_comes_back_unchanged():
    text = "def total(invoice):\n    return sum(line.amount for line in invoice.lines)\n"

    result = mask_secrets(text)

    assert result.text == text
    assert result.masked_counts == {}
    assert result.masked_total == 0


def test_an_empty_text_comes_back_unchanged():
    assert mask_secrets("").text == ""


def test_two_secrets_on_one_line_are_both_masked():
    result = mask_secrets(f"keys = ['{AWS_KEY_ID}', '{GITHUB_TOKEN}']")

    assert result.text == "keys = ['[REDACTED:aws_access_key_id]', '[REDACTED:github_token]']"
    assert result.masked_counts == {"aws_access_key_id": 1, "github_token": 1}
    assert result.masked_total == 2


def test_the_same_kind_twice_is_counted_twice():
    result = mask_secrets(f"{AWS_KEY_ID}\n{AWS_KEY_ID}\n")

    assert result.masked_counts == {"aws_access_key_id": 2}


def test_secrets_at_the_very_start_and_end_of_the_text_are_masked():
    result = mask_secrets(f"{SLACK_TOKEN} and {STRIPE_LIVE_KEY}")

    assert result.text == "[REDACTED:slack_token] and [REDACTED:stripe_live_key]"


def test_windows_line_ends_are_kept():
    text = f"first line\r\ntoken = {GITHUB_TOKEN}\r\nlast line\r\n"

    result = mask_secrets(text)

    assert result.text == "first line\r\ntoken = [REDACTED:github_token]\r\nlast line\r\n"


def test_unicode_text_around_a_secret_stays():
    shalom = "\N{HEBREW LETTER SHIN}\N{HEBREW LETTER LAMED}\N{HEBREW LETTER VAV}\N{HEBREW LETTER FINAL MEM}"
    left_quote = "\N{LEFT DOUBLE QUOTATION MARK}"
    right_quote = "\N{RIGHT DOUBLE QUOTATION MARK}"

    result = mask_secrets(f"# {shalom} {left_quote}{OPENAI_KEY}{right_quote} {shalom}")

    assert result.text == f"# {shalom} {left_quote}[REDACTED:openai_api_key]{right_quote} {shalom}"


def test_an_anthropic_key_is_not_counted_as_an_openai_key():
    result = mask_secrets(ANTHROPIC_KEY)

    assert result.masked_counts == {"anthropic_api_key": 1}


def test_a_private_key_block_keeps_its_number_of_lines():
    text = "\n".join(
        [
            "before",
            f'KEY = """{PRIVATE_KEY_BEGIN}',
            KEY_BODY_LINE,
            KEY_BODY_LINE,
            f'{PRIVATE_KEY_END}"""',
            "after",
        ]
    )

    result = mask_secrets(text)

    assert result.text.split("\n") == [
        "before",
        'KEY = """[REDACTED:private_key]',
        "[REDACTED:private_key]",
        "[REDACTED:private_key]",
        '[REDACTED:private_key]"""',
        "after",
    ]
    assert result.masked_counts == {"private_key": 1}


def test_a_private_key_block_in_a_diff_keeps_the_diff_markers():
    text = "\n".join(
        [
            "@@ -0,0 +1,3 @@",
            f"+{PRIVATE_KEY_BEGIN}",
            f"+{KEY_BODY_LINE}",
            f"+{PRIVATE_KEY_END}",
            " unchanged = 1",
            f"-{PRIVATE_KEY_BEGIN}",
            f"-{PRIVATE_KEY_END}",
        ]
    )

    result = mask_secrets(text)

    assert result.text.split("\n") == [
        "@@ -0,0 +1,3 @@",
        "+[REDACTED:private_key]",
        "+[REDACTED:private_key]",
        "+[REDACTED:private_key]",
        " unchanged = 1",
        "-[REDACTED:private_key]",
        "-[REDACTED:private_key]",
    ]
    assert result.masked_counts == {"private_key": 2}


def test_a_private_key_block_with_windows_line_ends_keeps_them():
    text = f"{PRIVATE_KEY_BEGIN}\r\n{KEY_BODY_LINE}\r\n{PRIVATE_KEY_END}\r\nafter\r\n"

    result = mask_secrets(text)

    assert result.text == (
        "[REDACTED:private_key]\r\n[REDACTED:private_key]\r\n[REDACTED:private_key]\r\nafter\r\n"
    )


def test_a_private_key_on_one_line_is_masked_and_the_rest_of_the_line_stays():
    line = f'{{"private_key": "{PRIVATE_KEY_BEGIN}\\n{KEY_BODY_LINE}\\n{PRIVATE_KEY_END}\\n", "id": 7}}'

    result = mask_secrets(line)

    assert result.text == '{"private_key": "[REDACTED:private_key]\\n", "id": 7}'
    assert result.masked_counts == {"private_key": 1}


def test_a_private_key_without_an_end_line_is_masked_to_the_end_of_the_text():
    text = f"before\n{PRIVATE_KEY_BEGIN}\n{KEY_BODY_LINE}\n{KEY_BODY_LINE}"

    result = mask_secrets(text)

    assert result.text.split("\n") == [
        "before",
        "[REDACTED:private_key]",
        "[REDACTED:private_key]",
        "[REDACTED:private_key]",
    ]
    assert result.masked_counts == {"private_key": 1}


def test_a_private_key_block_without_an_end_in_its_hunk_stops_at_the_next_hunk_or_file():
    diff = "\n".join(
        [
            "diff --git a/settings.py b/settings.py",
            "@@ -1,2 +1,2 @@",
            f' KEY = """{PRIVATE_KEY_BEGIN}',
            f"-{KEY_BODY_LINE}",
            f"+{KEY_BODY_LINE}",
            "@@ -40 +40 @@ def load():",
            "-timeout = 1",
            "+timeout = 2",
            "diff --git a/billing.py b/billing.py",
            "@@ -1 +1 @@",
            "-rate = 1",
            "+rate = 2",
        ]
    )

    masked_lines = mask_secrets(diff).text.split("\n")

    assert masked_lines[2:5] == [
        ' KEY = """[REDACTED:private_key]',
        "-[REDACTED:private_key]",
        "+[REDACTED:private_key]",
    ]
    assert masked_lines[5:] == diff.split("\n")[5:]


def test_a_second_private_key_starting_on_the_end_line_of_the_first_is_masked():
    text = "\n".join(
        [
            PRIVATE_KEY_BEGIN,
            KEY_BODY_LINE,
            f"{PRIVATE_KEY_END} {PRIVATE_KEY_BEGIN}",
            KEY_BODY_LINE,
            PRIVATE_KEY_END,
            "after",
        ]
    )

    result = mask_secrets(text)

    assert result.text.split("\n") == [
        "[REDACTED:private_key]",
        "[REDACTED:private_key]",
        "[REDACTED:private_key] [REDACTED:private_key]",
        "[REDACTED:private_key]",
        "[REDACTED:private_key]",
        "after",
    ]
    assert result.masked_counts == {"private_key": 2}


def test_a_value_next_to_a_private_key_block_is_masked_too():
    result = mask_secrets(f"{AWS_KEY_ID} {PRIVATE_KEY_BEGIN}\n{KEY_BODY_LINE}\n{PRIVATE_KEY_END}")

    assert result.text.split("\n")[0] == "[REDACTED:aws_access_key_id] [REDACTED:private_key]"
    assert result.masked_counts == {"aws_access_key_id": 1, "private_key": 1}


def test_a_public_key_block_is_not_masked():
    text = "-----BEGIN PUBLIC KEY-----\nMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8A\n-----END PUBLIC KEY-----"

    assert mask_secrets(text).text == text


@pytest.mark.parametrize(
    "text",
    [
        "commit 3f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39",
        "request_id = '123e4567-e89b-12d3-a456-426614174000'",
        "logo = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='",
        "password = os.environ['DB_PASSWORD']",
        "aws_secret_access_key = os.environ['AWS_SECRET_ACCESS_KEY']",
        "# Never log the password.",
        "AKIA is the prefix of an AWS key id",
        "stripe_key = 'sk_test_" + "51HqZt" * 4 + "'",
        "css = 'sk-button-large'",
        "model = load(hf_model_name, gsk_settings)",
    ],
)
def test_look_alikes_stay(text: str):
    result = mask_secrets(text)

    assert result.text == text
    assert result.masked_counts == {}


def test_a_secret_inside_a_longer_word_is_not_cut_out_of_it():
    # The same letters inside a longer base64 run are not a key on their own.
    text = "blob = 'Qm9vay" + AWS_KEY_ID + "Zz0'"

    assert mask_secrets(text).text == text


# --- filter_diff ---


def make_file_section(path: str, added_lines: list[str], header_lines: tuple[str, ...] = ()) -> str:
    """Return one file section of a git diff that adds these lines to a new file."""
    hunk = [f"@@ -0,0 +1,{len(added_lines)} @@", *(f"+{line}" for line in added_lines)]
    lines = [
        f"diff --git a/{path} b/{path}",
        *header_lines,
        "--- /dev/null",
        f"+++ b/{path}",
        *hunk,
    ]
    return "\n".join(lines) + "\n"


CODE_SECTION = make_file_section("src/pricing.py", ["def price(total):", "    return total * 0.9"])


def test_a_diff_without_secrets_comes_back_unchanged():
    result = filter_diff(CODE_SECTION)

    assert result.text == CODE_SECTION
    assert result.masked_counts == {}
    assert result.secret_store_paths == ()
    assert result.kept_file_count == 1


def test_windows_line_ends_of_a_diff_come_back_unchanged():
    diff = CODE_SECTION.replace("\n", "\r\n")

    assert filter_diff(diff).text == diff


def test_an_empty_diff_stays_empty():
    result = filter_diff("")

    assert result.text == ""
    assert result.kept_file_count == 0
    assert result.secret_store_paths == ()


def test_a_secret_store_section_is_dropped_and_the_rest_is_masked():
    env_section = make_file_section(".env", [f"AWS_KEY={AWS_KEY_ID}"], ("new file mode 100644",))
    code_section = make_file_section("src/client.py", [f'TOKEN = "{GITHUB_TOKEN}"'])

    result = filter_diff(CODE_SECTION + env_section + code_section)

    assert result.secret_store_paths == (".env",)
    assert result.kept_file_count == 2
    assert result.masked_counts == {"github_token": 1}
    assert "diff --git a/.env" not in result.text
    assert AWS_KEY_ID not in result.text
    assert GITHUB_TOKEN not in result.text
    assert '+TOKEN = "[REDACTED:github_token]"' in result.text
    assert result.text.startswith(CODE_SECTION)


def test_a_diff_of_only_secret_stores_keeps_no_file():
    env_section = make_file_section("deploy/.env.production", [f"KEY={AWS_KEY_ID}"])
    pem_section = make_file_section("certs/server.pem", [PRIVATE_KEY_BEGIN])

    result = filter_diff(env_section + pem_section)

    assert result.kept_file_count == 0
    assert result.secret_store_paths == ("deploy/.env.production", "certs/server.pem")
    assert result.text == ""
    assert result.masked_counts == {}


def test_a_secret_store_renamed_to_an_ordinary_name_is_still_dropped():
    renamed_section = "\n".join(
        [
            "diff --git a/config/.env b/config/env.txt",
            "similarity index 90%",
            "rename from config/.env",
            "rename to config/env.txt",
            "@@ -1 +1 @@",
            f"-KEY={AWS_KEY_ID}",
            f"+KEY={AWS_KEY_ID}x",
        ]
    )

    result = filter_diff(renamed_section)

    assert result.secret_store_paths == ("config/env.txt",)
    assert AWS_KEY_ID not in result.text


def test_a_deleted_secret_store_is_dropped_too():
    deleted_section = "\n".join(
        [
            "diff --git a/.env b/.env",
            "deleted file mode 100644",
            "--- a/.env",
            "+++ /dev/null",
            "@@ -1 +0,0 @@",
            f"-KEY={AWS_KEY_ID}",
        ]
    )

    result = filter_diff(deleted_section)

    assert result.secret_store_paths == (".env",)
    assert result.text == ""


def test_a_template_of_a_secret_store_is_kept():
    template_section = make_file_section(".env.example", ["AWS_KEY="])

    result = filter_diff(template_section)

    assert result.text == template_section
    assert result.secret_store_paths == ()


def test_a_masked_secret_keeps_the_changed_line_ranges_of_its_file():
    # The masked diff still parses to the same lines, so retrieval marks the same chunks.
    section = make_file_section(
        "src/keys.py", ["import os", PRIVATE_KEY_BEGIN, KEY_BODY_LINE, PRIVATE_KEY_END, "x = 1"]
    )

    result = filter_diff(section)

    [masked_file] = parse_unified_diff(result.text)
    [original_file] = parse_unified_diff(section)
    # Only the patch text differs: it carries the mask, not the key.
    assert masked_file.model_dump(exclude={"patch"}) == original_file.model_dump(exclude={"patch"})
    assert masked_file.patch is not None
    assert KEY_BODY_LINE not in masked_file.patch
    assert KEY_BODY_LINE not in result.text
    assert result.masked_counts == {"private_key": 1}


def test_filtering_a_filtered_diff_changes_nothing():
    env_section = make_file_section(".env", [f"KEY={AWS_KEY_ID}"])
    code_section = make_file_section("src/client.py", [f"KEY = '{AWS_KEY_ID}'", JWT])
    filtered_once = filter_diff(env_section + code_section)

    filtered_twice = filter_diff(filtered_once.text)

    assert filtered_twice.text == filtered_once.text
    assert filtered_twice.masked_counts == {}
    assert filtered_twice.secret_store_paths == ()


def test_text_before_the_first_file_header_is_kept_and_masked():
    diff = f"note {GITHUB_TOKEN}\n" + CODE_SECTION

    result = filter_diff(diff)

    assert result.text == "note [REDACTED:github_token]\n" + CODE_SECTION


@pytest.mark.parametrize(
    ("path", "previous_path", "change_kind", "is_secret_store"),
    [
        ("src/app.py", None, "modified", False),
        (".env", None, "added", True),
        ("config/env.txt", "config/.env", "renamed", True),
        ("config/.env", "config/env.txt", "renamed", True),
        ("src/new.py", "src/old.py", "renamed", False),
    ],
)
def test_a_change_is_a_secret_store_by_its_new_or_its_previous_name(
    path: str, previous_path: str | None, change_kind: str, is_secret_store: bool
):
    changed_file = ChangedFile.model_validate(
        {
            "path": path,
            "previous_path": previous_path,
            "change_kind": change_kind,
            "is_binary": False,
            "changed_line_ranges": (),
        }
    )

    assert is_secret_store_change(changed_file) is is_secret_store
