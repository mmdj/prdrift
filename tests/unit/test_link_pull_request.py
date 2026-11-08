import pytest

from prdrift.application.link_pull_request import find_linked_documents
from prdrift.config import RepositoryConfig

PRICING_DOCUMENT = {"prd": "docs/pricing.md", "paths": ["src/pricing/**/*.py"]}
CHECKOUT_DOCUMENT = {"prd": "docs/checkout.md", "paths": ["src/checkout/*.py"]}


def make_config(documents, ignored_paths=()) -> RepositoryConfig:
    """Return a repository config with the given documents and ignored paths."""
    return RepositoryConfig(documents=documents, ignored_paths=list(ignored_paths))


def linked_prds(repository_config, changed_files) -> list[str]:
    """Return the PRD paths linked to the changed files."""
    return [document.prd for document in find_linked_documents(repository_config, changed_files)]


@pytest.mark.parametrize(
    "changed_file",
    ["src/pricing/rules.py", "src/pricing/discount/rules.py", "src/pricing/a/b/c/rules.py"],
)
def test_two_stars_match_any_number_of_folders_including_none(changed_file):
    assert linked_prds(make_config([PRICING_DOCUMENT]), [changed_file]) == ["docs/pricing.md"]


def test_one_star_stays_inside_one_folder():
    repository_config = make_config([CHECKOUT_DOCUMENT])

    assert linked_prds(repository_config, ["src/checkout/cart.py"]) == ["docs/checkout.md"]
    assert linked_prds(repository_config, ["src/checkout/deep/cart.py"]) == []


def test_ignored_paths_win_over_document_paths():
    repository_config = make_config(
        [{"prd": "docs/pricing.md", "paths": ["src/**"]}], ignored_paths=["src/generated/**"]
    )

    assert linked_prds(repository_config, ["src/generated/client.py"]) == []


def test_an_ignored_file_does_not_hide_a_file_that_counts():
    repository_config = make_config(
        [{"prd": "docs/pricing.md", "paths": ["src/**"]}], ignored_paths=["src/generated/**"]
    )
    changed_files = ["src/generated/client.py", "src/pricing.py"]

    assert linked_prds(repository_config, changed_files) == ["docs/pricing.md"]


def test_no_match_gives_an_empty_list():
    assert linked_prds(make_config([PRICING_DOCUMENT]), ["README.md"]) == []


def test_no_changed_files_gives_an_empty_list():
    assert linked_prds(make_config([PRICING_DOCUMENT]), []) == []


def test_a_config_without_documents_gives_an_empty_list():
    assert linked_prds(make_config([]), ["src/pricing/rules.py"]) == []


def test_two_documents_come_back_in_config_order():
    repository_config = make_config([PRICING_DOCUMENT, CHECKOUT_DOCUMENT])
    changed_files = ["src/checkout/cart.py", "src/pricing/rules.py"]

    assert linked_prds(repository_config, changed_files) == ["docs/pricing.md", "docs/checkout.md"]


def test_a_document_is_listed_once_when_many_files_match():
    repository_config = make_config([PRICING_DOCUMENT])
    changed_files = ["src/pricing/a.py", "src/pricing/b.py"]

    assert linked_prds(repository_config, changed_files) == ["docs/pricing.md"]


def test_one_of_several_patterns_is_enough():
    repository_config = make_config([{"prd": "prd.md", "paths": ["lib/*.py", "pricing.py"]}])

    assert linked_prds(repository_config, ["pricing.py"]) == ["prd.md"]


def test_matching_is_case_sensitive_like_git():
    assert linked_prds(make_config([CHECKOUT_DOCUMENT]), ["SRC/checkout/cart.py"]) == []


def test_a_hebrew_file_name_is_matched():
    repository_config = make_config([CHECKOUT_DOCUMENT])

    assert linked_prds(repository_config, ["src/checkout/\u05e2\u05d2\u05dc\u05d4.py"]) == [
        "docs/checkout.md"
    ]
