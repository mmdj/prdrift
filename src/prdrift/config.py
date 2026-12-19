"""Project settings: the run mode, the LLM provider and the data folder, read from the environment,
and the per-repository settings file `.prdrift.yml` (PRD F-13).
"""

import logging
import os
from collections.abc import Sequence
from pathlib import Path, PureWindowsPath
from typing import Annotated, Literal, Protocol, Self

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    model_validator,
)

from prdrift.domain.models import Category

logger = logging.getLogger(__name__)

# Run mode comes from the environment (twelve-factor, AP-10).
# "development" logs time and tokens for every LLM call; "production" logs only warnings.
# Production deployments must set PRDRIFT_ENV=production explicitly.
RUN_MODE = os.environ.get("PRDRIFT_ENV", "development")
if RUN_MODE not in ("development", "production"):
    # Fail fast: a typo like "prod" must not silently switch modes.
    raise ValueError(f"PRDRIFT_ENV must be 'development' or 'production', got {RUN_MODE!r}")

if RUN_MODE == "development":
    LOG_LEVEL = "DEBUG"
else:
    LOG_LEVEL = "WARNING"

# 1 = the command line also prints the traceback of an expected error (a missing card, a database
# that is down). Off by default in both modes: the user gets one line, a developer asks for more.
SHOW_TRACEBACK = os.environ.get("PRDRIFT_SHOW_TRACEBACK") == "1"

# LLM provider for the command-line entry points. Not checked here: the provider list lives in
# adapters/llm/factory.py, and make_llm_client() rejects an unknown name before any LLM call.
# Checking at import time would break every program that imports config and never uses this
# value (a test, or an eval started with its own --provider).
# The default is a free cloud provider that works without a local server: Ollama Cloud is paid per
# token since late 2026 (an empty balance answers 402), and local models are too slow on a CPU.
DEFAULT_LLM_PROVIDER = "cloudflare"
LLM_PROVIDER = os.environ.get("PRDRIFT_LLM_PROVIDER", DEFAULT_LLM_PROVIDER)

# Longest wait for one LLM request, in seconds. Without a limit a slow provider hangs the program:
# on 2026-10-19 one Ollama Cloud call took 4 min 17 s. The limit must still fit the longest normal
# call, which is extracting requirements from a real PRD: on 2026-10-19 a 27 KB PRD took 46.5 s on
# gemma4:cloud (79 requirements, 7546 output tokens), and Opus writes about 87 tokens per second,
# so the same document needs 90 s or more there. 300 s leaves room for a larger PRD; a PR check
# normally takes 1-8 s, so the limit only decides how long we wait for a call that hangs.
# Kept as text here and checked by read_llm_timeout_seconds() before the first LLM call
# (ADR-0013), for the same reason as LLM_PROVIDER: a typo must not break programs that never
# call a model.
DEFAULT_LLM_TIMEOUT_SECONDS = 300.0
# Longest wait to open the connection, part of every timeout above. A server that is down or not
# reachable fails in these 10 s instead of the full LLM timeout; a working server connects in well
# under a second. Adapters use the smaller of this and the LLM timeout. Not in .env: no case for
# changing it yet.
LLM_CONNECT_TIMEOUT_SECONDS = 10.0
LLM_TIMEOUT_SECONDS_TEXT = os.environ.get(
    "PRDRIFT_LLM_TIMEOUT_SECONDS", str(DEFAULT_LLM_TIMEOUT_SECONDS)
)

# Shared secret of the GitHub webhook: GitHub signs every delivery with it, and the API rejects a
# delivery whose signature does not match (PRD NFR-1). None when unset or empty: the webhook route
# then answers 503 instead of accepting unsigned deliveries. Never log this value.
GITHUB_WEBHOOK_SECRET = os.environ.get("PRDRIFT_GITHUB_WEBHOOK_SECRET") or None

# Fine-grained personal access token for the GitHub REST API: reads the PR diff and files and
# writes the PR comment (PRD F-14; a GitHub App replaces it at M7). None when unset or empty, like
# the webhook secret. Never log this value, and never put it in an error message.
GITHUB_TOKEN = os.environ.get("PRDRIFT_GITHUB_TOKEN") or None

# SQLAlchemy URL of the PostgreSQL database, e.g. "postgresql+psycopg://prdrift:...@127.0.0.1:5432/
# prdrift" ("+psycopg" names the driver). None when unset or empty. Checked by read_database_url()
# only where the database is used (Alembic today), for the same reason as LLM_PROVIDER: programs
# that keep their state in data/ must still run without it. The URL holds the password, so never
# log it.
DATABASE_URL = os.environ.get("PRDRIFT_DATABASE_URL") or None
# The placeholder that .env.example puts where the password goes.
DATABASE_PASSWORD_PLACEHOLDER = "{password}"

# Where snapshots and requirement sets live: "files" under DATA_DIR (default) or "postgres" at
# DATABASE_URL. Checked here, like RUN_MODE: a typo must not silently keep the state in files.
STORAGE_KINDS = ("files", "postgres")
STORAGE = os.environ.get("PRDRIFT_STORAGE", "files")
if STORAGE not in STORAGE_KINDS:
    raise ValueError(f"PRDRIFT_STORAGE must be 'files' or 'postgres', got {STORAGE!r}")

# Jira Cloud, read only: the "Done when" section of a card becomes a document (PRD F-05, F-06).
# The site address (https://{site}.atlassian.net), the account's email and an API token of that
# account (id.atlassian.com -> Security -> API tokens). None when unset or empty; checked by
# read_jira_settings() only where Jira is used. Never log the token or put it in an error message.
JIRA_BASE_URL = os.environ.get("PRDRIFT_JIRA_BASE_URL") or None
JIRA_EMAIL = os.environ.get("PRDRIFT_JIRA_EMAIL") or None
JIRA_API_TOKEN = os.environ.get("PRDRIFT_JIRA_API_TOKEN") or None

# The Hugging Face model that turns text into vectors (adapters/retrieval/). It runs locally on the
# CPU and must place a requirement and its paraphrase in English, Hebrew or Russian close together.
# The default was chosen by measurement (experiments/embedding_models.py, ADR-0022): good on Hebrew
# (0.94 or more in every direction) and reads up to 8192 tokens, so a whole function fits. The fallback for a small machine is
# sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 (short texts only, 128 tokens).
DEFAULT_EMBEDDING_MODEL = "BAAI/bge-m3"
EMBEDDING_MODEL = os.environ.get("PRDRIFT_EMBEDDING_MODEL") or DEFAULT_EMBEDDING_MODEL

# Where texts are embedded (ADR-0023): "local" runs EMBEDDING_MODEL on this CPU (development,
# evals, zero egress); "cloudflare" sends them to bge-m3 on Cloudflare Workers AI (the cloud
# worker). The two never mix: vectors of one are never compared with vectors of the other.
EMBEDDER_VARIABLE = "PRDRIFT_EMBEDDER"
EMBEDDER_KINDS = ("local", "cloudflare")
DEFAULT_EMBEDDER = "local"

# Which model searches a PR's code for the code of each requirement (ADR-0025). "free" sends texts
# to Qwen3-Embedding-0.6B on Cloudflare Workers AI (the PRDRIFT_CLOUDFLARE_* keys); "paid" sends them
# to voyage-4 at Voyage AI (PRDRIFT_VOYAGE_API_KEY), a new third party that receives the code, so it
# is off by default. PRD sections keep PRDRIFT_EMBEDDER: the two settings choose different models.
CODE_SEARCH_MODE_VARIABLE = "PRDRIFT_CODE_SEARCH_MODE"
CODE_SEARCH_MODES = ("free", "paid")
DEFAULT_CODE_SEARCH_MODE = "free"

# How many chunks of a PR's code each requirement gets when the PR is over the size cap (ADR-0025,
# decision 5): 20 in both modes, as the judge measured it. The cap keeps one call under the 200,000
# characters of a check: a chunk is at most 4,000 characters, and 50 of them are 200,000.
CHUNKS_PER_REQUIREMENT_VARIABLE = "PRDRIFT_CHUNKS_PER_REQUIREMENT"
DEFAULT_CHUNKS_PER_REQUIREMENT = 20
MAX_CHUNKS_PER_REQUIREMENT = 50

# Repo root: this file is src/prdrift/, so go up 2 more folders.
REPO_ROOT = Path(__file__).parents[2]
# Generated data (snapshots, requirements, the LLM ledger), git-ignored. It lives here, not in a
# storage adapter, because both application and adapters need it and both may import config.
# Tests pass their own folder (pytest's tmp_path).
DATA_DIR = REPO_ROOT / "data"


def read_embedder_kind() -> str:
    """Return PRDRIFT_EMBEDDER, "local" when unset; fail fast on any other value."""
    # Read at call time, not at import: tests and the server start set it after config is loaded.
    embedder_kind = os.environ.get(EMBEDDER_VARIABLE) or DEFAULT_EMBEDDER
    if embedder_kind not in EMBEDDER_KINDS:
        allowed_kinds = " or ".join(EMBEDDER_KINDS)
        raise ValueError(f"{EMBEDDER_VARIABLE} must be {allowed_kinds}, got {embedder_kind!r}")
    return embedder_kind


def read_code_search_mode() -> str:
    """Return PRDRIFT_CODE_SEARCH_MODE, "free" when unset; fail fast on any other value."""
    # Read at call time, not at import, as read_embedder_kind() does.
    code_search_mode = os.environ.get(CODE_SEARCH_MODE_VARIABLE) or DEFAULT_CODE_SEARCH_MODE
    if code_search_mode not in CODE_SEARCH_MODES:
        allowed_modes = " or ".join(CODE_SEARCH_MODES)
        raise ValueError(
            f"{CODE_SEARCH_MODE_VARIABLE} must be {allowed_modes}, got {code_search_mode!r}"
        )
    return code_search_mode


def read_chunks_per_requirement() -> int:
    """Return PRDRIFT_CHUNKS_PER_REQUIREMENT, 20 when unset; fail fast on anything but 1 to 50."""
    # Read at call time, not at import, as read_embedder_kind() does.
    chunk_count_text = os.environ.get(CHUNKS_PER_REQUIREMENT_VARIABLE) or str(
        DEFAULT_CHUNKS_PER_REQUIREMENT
    )
    # Plain ASCII digits only: int() alone also reads " 20", "+20" and "2_0", and isdigit() alone
    # takes "²", which int() then refuses with an unclear error.
    is_whole_number = chunk_count_text.isascii() and chunk_count_text.isdigit()
    if not is_whole_number or not 1 <= int(chunk_count_text) <= MAX_CHUNKS_PER_REQUIREMENT:
        raise ValueError(
            f"{CHUNKS_PER_REQUIREMENT_VARIABLE} must be a whole number from 1 to "
            f"{MAX_CHUNKS_PER_REQUIREMENT}, got {chunk_count_text!r}"
        )
    return int(chunk_count_text)


def read_llm_timeout_seconds() -> float:
    """Return PRDRIFT_LLM_TIMEOUT_SECONDS as a positive number; fail fast on any other value."""
    try:
        timeout_seconds = float(LLM_TIMEOUT_SECONDS_TEXT)
    except ValueError:
        timeout_seconds = 0.0
    # "not > 0" also rejects "nan", which compares False with everything.
    if not timeout_seconds > 0:
        raise ValueError(
            "PRDRIFT_LLM_TIMEOUT_SECONDS must be a number of seconds above 0, "
            f"got {LLM_TIMEOUT_SECONDS_TEXT!r}"
        )
    return timeout_seconds


def read_database_url() -> str:
    """Return PRDRIFT_DATABASE_URL; fail fast when it is missing or still holds the placeholder."""
    if DATABASE_URL is None:
        # uv does not read .env by itself, so a forgotten --env-file looks like a missing URL.
        raise ValueError(
            "PRDRIFT_DATABASE_URL is not set; put the database URL in .env "
            "(see .env.example and 'Run the database' in README.md) "
            "and run with 'uv run --env-file .env ...'"
        )
    if DATABASE_PASSWORD_PLACEHOLDER in DATABASE_URL:
        # Without this check the database answers "password authentication failed", which
        # sends people looking for a wrong password instead of a missing one.
        raise ValueError(
            f"PRDRIFT_DATABASE_URL still contains {DATABASE_PASSWORD_PLACEHOLDER}; "
            "replace it with the database password"
        )
    return DATABASE_URL


class JiraSettings(BaseModel):
    """The address of a Jira Cloud site and the login PRDrift reads cards with."""

    model_config = ConfigDict(frozen=True)

    base_url: str
    email: str
    # Shown as "**********" if the settings are ever printed or logged.
    api_token: SecretStr


def require_settings(feature: str, named_settings: Sequence[tuple[str, str | None]]) -> list[str]:
    """Return the values of settings that must all be set; ValueError names every missing one.

    The values come back in the given order and typed as str, so the caller needs no None check
    of its own: the one list of names here is the only place that decides what is missing.
    """
    missing_names = [name for name, value in named_settings if value is None]
    if missing_names:
        raise ValueError(
            f"{feature} is not set up: {', '.join(missing_names)} missing; put them in .env "
            "(see .env.example) and run with 'uv run --env-file .env ...'"
        )
    return [value for name, value in named_settings if value is not None]


def read_jira_settings() -> JiraSettings:
    """Return the three PRDRIFT_JIRA_* settings; fail fast when one is missing or unsafe."""
    base_url, email, api_token = require_settings(
        "Jira",
        [
            ("PRDRIFT_JIRA_BASE_URL", JIRA_BASE_URL),
            ("PRDRIFT_JIRA_EMAIL", JIRA_EMAIL),
            ("PRDRIFT_JIRA_API_TOKEN", JIRA_API_TOKEN),
        ],
    )
    # Only https: the token is sent with every request. A login inside the address
    # (https://user:token@...) is refused, because the address is shown in error messages.
    if not base_url.startswith("https://") or "@" in base_url:
        raise ValueError(
            "PRDRIFT_JIRA_BASE_URL must look like https://{site}.atlassian.net, "
            "without a login in it"
        )
    return JiraSettings(base_url=base_url.rstrip("/"), email=email, api_token=SecretStr(api_token))


def read_optional_jira_settings() -> JiraSettings | None:
    """Return the Jira settings, or None when none of the three is set (Jira is not used)."""
    if JIRA_BASE_URL is None and JIRA_EMAIL is None and JIRA_API_TOKEN is None:
        return None
    # One or two of the three set is a mistake, not "no Jira": read_jira_settings() names it.
    return read_jira_settings()


def configure_logging() -> None:
    """Send log lines to stderr; verbose only for our own 'prdrift' package, not for libraries."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("prdrift").setLevel(LOG_LEVEL)
    # A module started with "python -m" is named "__main__", not "prdrift....", so its logger
    # needs the same level, or its INFO lines are lost.
    logging.getLogger("__main__").setLevel(LOG_LEVEL)


# --- Repository settings: .prdrift.yml (PRD F-13) ---
#
# The file lives in the client's repository, so it is untrusted input (rule 4): anyone who can
# open a PR can change it. It is read with yaml.safe_load only (yaml.load can build any Python
# object and run code), aliases, duplicate keys and deep nesting are refused, every model forbids
# unknown fields, and paths must stay inside the repo.

REPOSITORY_CONFIG_FILE_NAME = ".prdrift.yml"
# A real config is well under 2 KB; a bigger file is a mistake or an attack, and is refused before
# it is read.
MAX_REPOSITORY_CONFIG_BYTES = 64_000
# The deepest real config has 4 levels (documents, one document, its paths, one path); 10 leaves
# room. PyYAML builds values recursively and crashes with RecursionError at a few hundred levels.
MAX_YAML_NESTING = 10
# Python turns a glob into a regular expression that retries every way to split the text between
# the wildcards. The time grows steeply with their number, and the regular expression cannot be
# stopped once it runs. Measured on 250-character names: 3 wildcards take 2 ms, 8 stars in one name
# or 3 + 3 stars in two folders run for more than 15 s, three "**" on a deep path 1.7 s, two 5 ms.
# Real patterns such as "src/**/*.test.*" fit these limits.
MAX_GLOB_WILDCARDS = 3
MAX_GLOB_RECURSIVE_SEGMENTS = 2
# Every changed file is compared with every pattern. A real config has a handful of patterns.
MAX_REPOSITORY_PATTERNS = 100
# A registered document name is a short label like "pricing"; a long one is a mistake.
MAX_DOCUMENT_NAME_CHARACTERS = 200
# Jira cards are registered as "jira:{KEY}" ("prdrift ingest --jira", the PR's branch key), so no
# other document may take a name with this start.
JIRA_DOCUMENT_PREFIX = "jira:"
# A Jira project key: a capital letter, then capitals, digits or "_" ("DRIFT"). Jira allows up to
# 255 characters, but its default limit is 10.
JIRA_PROJECT_KEY_PATTERN = r"^[A-Z][A-Z0-9_]+$"
MAX_JIRA_PROJECT_KEY_CHARACTERS = 255


class RepositoryConfigError(ValueError):
    """The repository config file cannot be used; the message says where and why."""


def check_repository_path(path_text: str) -> str:
    """Return the path unchanged if it is relative and has no '..'; raise ValueError otherwise."""
    if not path_text.strip():
        raise ValueError("must not be empty")
    # GitHub paths always use "/": a path written with "\\" would never match and never be found.
    if "\\" in path_text:
        raise ValueError(f"must use '/' as the separator, got {path_text!r}")
    if path_text.endswith("/"):
        # A folder name matches no file, so the setting would silently do nothing.
        raise ValueError(
            f"must name files, not a folder; for a folder write 'folder/**', got {path_text!r}"
        )
    # PureWindowsPath reads "C:" as a drive, so a Windows path is caught too. A name like "a:b.md"
    # is refused as well, because Windows reads "a:" as a drive.
    path = PureWindowsPath(path_text)
    if path.anchor:
        raise ValueError(f"must be relative to the repository root, got {path_text!r}")
    if ".." in path.parts:
        # "../secrets" would point outside the repository (path traversal).
        raise ValueError(f"must not contain '..', got {path_text!r}")
    return path_text


def check_repository_glob(pattern: str) -> str:
    """Return the glob unchanged if it is a safe repository path; raise ValueError otherwise."""
    check_repository_path(pattern)
    segments = pattern.split("/")
    recursive_segments = segments.count("**")
    if recursive_segments > MAX_GLOB_RECURSIVE_SEGMENTS:
        raise ValueError(f"must have at most {MAX_GLOB_RECURSIVE_SEGMENTS} '**', got {pattern!r}")
    stars = sum(segment.count("*") for segment in segments if segment != "**")
    if recursive_segments + stars > MAX_GLOB_WILDCARDS:
        raise ValueError(f"must have at most {MAX_GLOB_WILDCARDS} wildcards, got {pattern!r}")
    return pattern


def check_document_name(name: str) -> str:
    """Return the registered document name unchanged if it is usable; raise ValueError otherwise."""
    if not name.strip():
        raise ValueError("must not be empty")
    # Refused, not trimmed: " pricing" would silently name another document than "pricing".
    if name != name.strip():
        raise ValueError(f"must not start or end with a space, got {name!r}")
    # A file under "jira:DRIFT-41" would become one more version of that card, and its approvals
    # would mix with the card's. casefold(): "Jira:DRIFT-41" reads as the same name to people.
    if name.casefold().startswith(JIRA_DOCUMENT_PREFIX):
        raise ValueError(
            f"must not start with '{JIRA_DOCUMENT_PREFIX}', which names Jira cards "
            f"('prdrift ingest --jira {{KEY}}'), got {name!r}"
        )
    if len(name) > MAX_DOCUMENT_NAME_CHARACTERS:
        raise ValueError(f"must be at most {MAX_DOCUMENT_NAME_CHARACTERS} characters long")
    return name


# A file path inside the repository, e.g. "docs/prd.md".
RepositoryPath = Annotated[str, AfterValidator(check_repository_path)]
# The name a document was registered under with "prdrift ingest {file} --name {name}".
DocumentName = Annotated[str, AfterValidator(check_document_name)]
# A glob pattern inside the repository, e.g. "src/**/*.py".
RepositoryGlob = Annotated[str, AfterValidator(check_repository_glob)]


class DocumentMapping(BaseModel):
    """One source PRD and the code it describes.

    The PRD is named in one of two ways (ADR-0017): document is the name it was registered under
    in PRDrift, prd is a file in this repository. Exactly one of the two is set.
    """

    model_config = ConfigDict(extra="forbid")

    # Name of a document registered with "prdrift ingest {file} --name {name}".
    document: DocumentName | None = None
    # Path of the source PRD inside the repository.
    prd: RepositoryPath | None = None
    # Glob patterns of the code this PRD covers; a PR that touches them is checked against it.
    paths: list[RepositoryGlob] = Field(min_length=1)

    @model_validator(mode="after")
    def require_one_source(self) -> Self:
        """Raise ValueError unless exactly one of document and prd is set."""
        if self.document is not None and self.prd is not None:
            raise ValueError(
                "set only one of 'document' (a registered name) and 'prd' (a file in the "
                "repository), not both"
            )
        if self.document is None and self.prd is None:
            raise ValueError(
                "needs 'document' (a registered name) or 'prd' (a file in the repository)"
            )
        return self


class JiraLink(BaseModel):
    """The Jira project whose cards a branch name may link a PR to (PRD F-06, R-17)."""

    model_config = ConfigDict(extra="forbid")

    # strict: YAML reads an unquoted key like 123 as a number; a key is always text.
    project: str = Field(
        pattern=JIRA_PROJECT_KEY_PATTERN, max_length=MAX_JIRA_PROJECT_KEY_CHARACTERS, strict=True
    )


class Triggers(BaseModel):
    """When a check starts (PRD F-05)."""

    model_config = ConfigDict(extra="forbid")

    # Check every pull request automatically when it is opened or updated.
    on_pull_request: bool = True
    # Allow the "/drift check" comment command in a pull request.
    comment_command: bool = True


class RepositoryConfig(BaseModel):
    """Settings of one repository from .prdrift.yml; every field has a default.

    There is no field for secrets (API keys, tokens), on purpose: this file is committed to the
    repository, where everyone with read access sees it. Secrets come from the environment (.env).
    Only Jira is a tracker so far: any other tracker field is unknown and fails, so a config
    written for a later version is not silently ignored.
    """

    model_config = ConfigDict(extra="forbid")

    # Format version of this file, so a later format can be told apart.
    version: Literal[1] = 1
    documents: list[DocumentMapping] = []
    # Glob patterns of files that neither link a PR to a PRD nor go into the checked diff, e.g.
    # generated code or docs (ADR-0015).
    ignored_paths: list[RepositoryGlob] = []
    # Requirements in these categories are always critical. Pydantic copies a list default for
    # every new object, so the list below is never shared between two configs.
    critical_categories: list[Category] = ["limit", "security"]
    # Most money one PR check may cost; the hard cap keeps a typo like 500 from costing $500.
    # strict: YAML reads "yes" as True, and without strict pydantic would turn True into $1.0.
    budget_usd_per_pr: float = Field(default=0.05, gt=0, le=5, strict=True)
    triggers: Triggers = Field(default_factory=Triggers)
    # The Jira project of this repository's cards; None: a branch name never links a card.
    jira: JiraLink | None = None

    @model_validator(mode="after")
    def refuse_too_many_patterns(self) -> Self:
        """Raise ValueError if the document and ignored patterns together are over the limit."""
        pattern_count = len(self.ignored_paths) + sum(
            len(document.paths) for document in self.documents
        )
        if pattern_count > MAX_REPOSITORY_PATTERNS:
            raise ValueError(
                f"{pattern_count} path patterns, more than the limit of {MAX_REPOSITORY_PATTERNS}"
            )
        return self


def describe_validation_error(error: ValidationError, file_name: str) -> str:
    """Return one line per problem, like 'documents.0.prd: Input should be a valid string'."""
    problem_lines = [
        f"  {'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        for problem in error.errors()
    ]
    return "\n".join([f"{file_name} is not a valid PRDrift config:", *problem_lines])


class YamlMark(Protocol):
    """A position in a YAML text; PyYAML has a Python and a C class of it with the same fields."""

    line: int


def describe_position(file_name: str, mark: YamlMark | None) -> str:
    """Return ".prdrift.yml: line 3" for an error message, or only the file name without a mark."""
    if mark is None:
        return file_name
    # PyYAML counts lines from 0, editors from 1.
    return f"{file_name}: line {mark.line + 1}"


def refuse_aliases_and_deep_nesting(text: str, file_name: str) -> None:
    """Raise RepositoryConfigError on an alias (*name) or on lists and mappings nested too deep.

    An alias repeats an anchored node (&name). Nested aliases let a file of a few lines expand
    into billions of values ("billion laughs"), and a config never needs them. Both checks read
    YAML events one by one, which is not recursive, so a deep file cannot crash this check itself.
    """
    nesting = 0
    for event in yaml.parse(text, Loader=yaml.SafeLoader):
        if isinstance(event, yaml.AliasEvent):
            raise RepositoryConfigError(
                f"{describe_position(file_name, event.start_mark)}: aliases (*name) are not allowed"
            )
        if isinstance(event, yaml.CollectionStartEvent):
            nesting += 1
            if nesting > MAX_YAML_NESTING:
                position = describe_position(file_name, event.start_mark)
                raise RepositoryConfigError(
                    f"{position}: nested deeper than {MAX_YAML_NESTING} levels"
                )
        elif isinstance(event, yaml.CollectionEndEvent):
            nesting -= 1


def refuse_duplicate_keys(node: yaml.Node, file_name: str) -> None:
    """Raise RepositoryConfigError if a mapping repeats a key; PyYAML would keep only the last one.

    Without this check a second "documents:" block would silently replace the first one.
    """
    if isinstance(node, yaml.MappingNode):
        seen_keys = set()
        for key_node, value_node in node.value:
            # Only plain keys are compared; a list used as a key fails later, when PyYAML builds
            # the values. The tag tells the number 1 from the text "1".
            if isinstance(key_node, yaml.ScalarNode):
                key = (key_node.tag, key_node.value)
                if key in seen_keys:
                    position = describe_position(file_name, key_node.start_mark)
                    raise RepositoryConfigError(f"{position}: duplicate key {key_node.value!r}")
                seen_keys.add(key)
            refuse_duplicate_keys(value_node, file_name)
    elif isinstance(node, yaml.SequenceNode):
        for item_node in node.value:
            refuse_duplicate_keys(item_node, file_name)


def refuse_too_big_config(size_in_bytes: int, file_name: str) -> None:
    """Raise RepositoryConfigError if the config is over the size limit."""
    if size_in_bytes > MAX_REPOSITORY_CONFIG_BYTES:
        raise RepositoryConfigError(
            f"{file_name}: {size_in_bytes} bytes, more than {MAX_REPOSITORY_CONFIG_BYTES}"
        )


def parse_repository_config(text: str, file_name: str) -> RepositoryConfig:
    """Check the text of a .prdrift.yml; empty text gives the defaults.

    The text may come from a file or from GitHub, so file_name is only used in messages.
    Raises RepositoryConfigError with the file name and the line or field of every problem.
    """
    refuse_too_big_config(len(text.encode("utf-8")), file_name)
    try:
        # Order matters: the event check runs first, so the steps below, which are recursive,
        # never see an alias or a deep file.
        refuse_aliases_and_deep_nesting(text, file_name)
        # compose() builds the tree of nodes with their line numbers, but no Python values yet.
        root_node = yaml.compose(text, Loader=yaml.SafeLoader)
        if root_node is not None:
            refuse_duplicate_keys(root_node, file_name)
        # safe_load builds only plain values: dict, list, str, int, float, bool, None.
        data = yaml.safe_load(text)
    except yaml.MarkedYAMLError as error:
        raise RepositoryConfigError(
            f"{describe_position(file_name, error.problem_mark)}: YAML syntax error: {error.problem}"
        ) from None
    except yaml.YAMLError as error:
        raise RepositoryConfigError(f"{file_name}: YAML error: {error}") from None

    if data is None or root_node is None:
        # Empty, or only comments (then compose() also gives no node).
        return RepositoryConfig()
    if not isinstance(data, dict):
        raise RepositoryConfigError(
            f"{describe_position(file_name, root_node.start_mark)}: the top level must be "
            f"settings in 'key: value' form, got {type(data).__name__}"
        )
    try:
        return RepositoryConfig.model_validate(data)
    except ValidationError as error:
        raise RepositoryConfigError(describe_validation_error(error, file_name)) from None


def load_repository_config(path: Path) -> RepositoryConfig:
    """Read .prdrift.yml from disk; a missing or empty file gives the defaults.

    Raises RepositoryConfigError with the file name and the line or field of every problem.
    """
    if not path.exists():
        logger.info("no %s, using the default settings", path)
        return RepositoryConfig()
    if not path.is_file():
        raise RepositoryConfigError(f"{path.name}: not a file")

    # The size comes from the file system, so a huge file is refused without reading it.
    refuse_too_big_config(path.stat().st_size, path.name)
    try:
        # "utf-8-sig" also drops the byte order mark that Windows Notepad may add.
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise RepositoryConfigError(f"{path.name}: not UTF-8 text ({error.reason})") from None

    return parse_repository_config(text, path.name)
