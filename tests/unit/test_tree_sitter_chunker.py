"""Tests for cutting source files into functions, classes and methods with tree-sitter.

The grammars are read from the local cache only. Without them every file would be cut into
windows and these tests would fail on wrong chunks, so a missing grammar fails them at once with
the command that downloads the grammars.
"""

import logging
import time
from itertools import pairwise

import pytest
from tree_sitter_language_pack import CacheMissError, DynamicLoadError

from prdrift.adapters.retrieval import tree_sitter_chunker
from prdrift.adapters.retrieval.tree_sitter_chunker import (
    GRAMMAR_LANGUAGES,
    chunk_source_file,
    get_grammar_pack,
    load_cached_grammar,
)


@pytest.fixture(autouse=True, scope="module")
def require_downloaded_grammars():
    missing = sorted(set(GRAMMAR_LANGUAGES) - set(get_grammar_pack().downloaded_languages()))
    if missing:
        pytest.fail(
            f"no grammars for {missing} in the local cache; "
            "run: uv run python scripts/download_grammars.py"
        )


def describe(chunks):
    return [(chunk.kind, chunk.symbol_name, chunk.start_line, chunk.end_line) for chunk in chunks]


def assert_chunks_do_not_overlap(chunks):
    for earlier, later in pairwise(chunks):
        assert later.start_line > earlier.end_line


PYTHON_CLASSES = """\
import logging

LIMIT = 10


@dataclass
class Invoice:
    \"\"\"An invoice.\"\"\"

    total: int = 0

    class Line:
        def price(self):
            return 1

    @property
    def is_paid(self):
        return False


def make_invoice():
    def add_line():
        return 2

    return Invoice()
"""


def test_an_empty_file_has_no_chunks():
    assert chunk_source_file("src/empty.py", "") == []


def test_a_file_of_blank_lines_has_no_chunks():
    assert chunk_source_file("src/blank.py", "\n\n   \n") == []


def test_a_file_with_only_imports_is_one_top_level_chunk():
    chunks = chunk_source_file("src/imports.py", "import os\nfrom pathlib import Path\n")

    assert describe(chunks) == [("top_level", None, 1, 2)]
    assert chunks[0].text == "import os\nfrom pathlib import Path"


def test_python_nested_classes_methods_and_decorators():
    chunks = chunk_source_file("src/billing.py", PYTHON_CLASSES)

    assert describe(chunks) == [
        ("top_level", None, 1, 3),
        ("class", "Invoice", 6, 10),
        ("class", "Invoice.Line", 12, 12),
        ("method", "Invoice.Line.price", 13, 14),
        ("method", "Invoice.is_paid", 16, 18),
        ("function", "make_invoice", 21, 25),
    ]
    assert_chunks_do_not_overlap(chunks)


def test_a_decorator_stays_with_its_function_and_class():
    chunks = chunk_source_file("src/billing.py", PYTHON_CLASSES)
    texts = {chunk.symbol_name: chunk.text for chunk in chunks}

    assert texts["Invoice"].startswith("@dataclass\nclass Invoice:")
    assert texts["Invoice.is_paid"].startswith("    @property\n    def is_paid")


def test_a_function_inside_a_function_stays_part_of_it():
    chunks = chunk_source_file("src/billing.py", PYTHON_CLASSES)

    make_invoice = next(chunk for chunk in chunks if chunk.symbol_name == "make_invoice")
    assert "def add_line" in make_invoice.text
    assert all(chunk.symbol_name != "add_line" for chunk in chunks)


def test_a_comment_right_above_a_function_belongs_to_it():
    text = "import os\n\n# Adds the tax.\n# Rounds down.\ndef add_tax(amount):\n    return amount\n"

    chunks = chunk_source_file("src/tax.py", text)

    assert describe(chunks) == [("top_level", None, 1, 1), ("function", "add_tax", 3, 6)]


def test_a_comment_at_the_end_of_a_code_line_stays_with_that_line():
    text = "LIMIT = 1  # the limit\ndef add_tax(amount):\n    return amount\n"

    chunks = chunk_source_file("src/tax.py", text)

    assert describe(chunks) == [("top_level", None, 1, 1), ("function", "add_tax", 2, 3)]


CSHARP_SAMPLE = """\
using System;

namespace Billing
{
    /// <summary>An invoice.</summary>
    public class Invoice
    {
        public int Total { get; set; }

        public Invoice() { }

        [Obsolete]
        public int Pay(int amount)
        {
            return amount;
        }

        private class Line
        {
            void Print() { }
        }
    }

    public interface IPayer
    {
        void Pay();
    }
}
"""


def test_csharp_classes_methods_and_attributes():
    chunks = chunk_source_file("src/Billing/Invoice.cs", CSHARP_SAMPLE)

    assert describe(chunks) == [
        ("top_level", None, 1, 4),
        ("class", "Invoice", 5, 8),
        ("method", "Invoice.Invoice", 10, 10),
        ("method", "Invoice.Pay", 12, 16),
        ("class", "Invoice.Line", 18, 19),
        ("method", "Invoice.Line.Print", 20, 20),
        # Lines of only closing braces carry no meaning and make no chunk.
        ("class", "IPayer", 24, 25),
        ("method", "IPayer.Pay", 26, 26),
    ]
    pay = next(chunk for chunk in chunks if chunk.symbol_name == "Invoice.Pay")
    assert pay.text.startswith("        [Obsolete]")


TYPESCRIPT_SAMPLE = """\
import { round } from "./math";

/** Adds the tax. */
export function addTax(amount: number): number {
  return round(amount * 1.17);
}

export class Cart {
  items: number[] = [];

  total(): number {
    return this.items.length;
  }
}

interface Payer {
  pay(): void;
}

export const discount = (amount: number) => amount * 0.9;
const LIMIT = 10;
"""


def test_typescript_functions_classes_and_arrow_functions():
    chunks = chunk_source_file("web/cart.ts", TYPESCRIPT_SAMPLE)

    assert describe(chunks) == [
        ("top_level", None, 1, 1),
        ("function", "addTax", 3, 6),
        ("class", "Cart", 8, 9),
        ("method", "Cart.total", 11, 13),
        ("class", "Payer", 16, 18),
        ("function", "discount", 20, 20),
        ("top_level", None, 21, 21),
    ]


def test_tsx_uses_the_typescript_table():
    text = "export function Badge() {\n  return <b>paid</b>;\n}\n"

    assert describe(chunk_source_file("web/Badge.tsx", text)) == [("function", "Badge", 1, 3)]


GO_SAMPLE = """\
package billing

import "fmt"

// Invoice is a bill.
type Invoice struct {
\tTotal int
}

// Pay pays the invoice.
func (invoice *Invoice) Pay() {
\tfmt.Println(invoice.Total)
}

func NewInvoice() *Invoice {
\treturn &Invoice{}
}
"""


def test_go_types_functions_and_methods_with_doc_comments():
    chunks = chunk_source_file("billing/invoice.go", GO_SAMPLE)

    assert describe(chunks) == [
        ("top_level", None, 1, 3),
        ("class", "Invoice", 5, 8),
        ("method", "Pay", 10, 13),
        ("function", "NewInvoice", 15, 17),
    ]


def test_go_types_declared_in_one_group_are_separate_chunks():
    # The "type ( ... )" group holds two types, so neither chunk may start at the group.
    text = "package billing\n\ntype (\n\tInvoice struct{}\n\tLine struct{}\n)\n"

    assert describe(chunk_source_file("billing/types.go", text)) == [
        ("top_level", None, 1, 3),
        ("class", "Invoice", 4, 4),
        ("class", "Line", 5, 5),
    ]


JAVASCRIPT_SAMPLE = """\
import { round } from "./math.js";

export default class {
  total() {
    return 1;
  }
}

const addTax = function (amount) {
  return round(amount * 1.17);
};

function* lines() {
  yield 1;
}
"""


def test_javascript_anonymous_class_function_values_and_generators():
    chunks = chunk_source_file("web/cart.js", JAVASCRIPT_SAMPLE)

    assert describe(chunks) == [
        ("top_level", None, 1, 1),
        ("class", "anonymous", 3, 3),
        ("method", "anonymous.total", 4, 6),
        ("function", "addTax", 9, 11),
        ("function", "lines", 13, 15),
    ]


def test_two_definitions_on_one_line_go_to_the_later_one():
    chunks = chunk_source_file(
        "web/min.js", "function first(){return 1} function second(){return 2}\n"
    )

    assert describe(chunks) == [("function", "second", 1, 1)]
    assert "first" in chunks[0].text


def test_java_class_constructor_and_method():
    text = "class Invoice {\n  Invoice() {}\n  int pay() { return 1; }\n}\n"

    assert describe(chunk_source_file("src/Invoice.java", text)) == [
        ("class", "Invoice", 1, 1),
        ("method", "Invoice.Invoice", 2, 2),
        ("method", "Invoice.pay", 3, 3),
    ]


def test_the_suffix_is_read_without_regard_to_case():
    chunks = chunk_source_file("SRC/INVOICE.PY", "def pay():\n    return 1\n")

    assert describe(chunks) == [("function", "pay", 1, 2)]


def test_non_ascii_names_and_hebrew_comments():
    text = (
        "# \u05d7\u05e9\u05d1\u05d5\u05df \u05de\u05e1\n"
        "def gr\u00f6\u00dfe(betrag):\n"
        "    return betrag  # \u05e1\u05db\u05d5\u05dd\n"
    )

    chunks = chunk_source_file("src/steuer.py", text)

    assert describe(chunks) == [("function", "gr\u00f6\u00dfe", 1, 3)]
    assert chunks[0].text == text.rstrip("\n")


def test_windows_line_ends_give_the_same_chunks_as_plain_ones():
    plain = chunk_source_file("src/billing.py", PYTHON_CLASSES)
    windows = chunk_source_file("src/billing.py", PYTHON_CLASSES.replace("\n", "\r\n"))

    assert windows == plain
    assert all("\r" not in chunk.text for chunk in windows)


def test_a_file_without_a_grammar_is_cut_into_windows():
    text = "\n".join(f"puts {number}" for number in range(100))

    chunks = chunk_source_file("scripts/report.rb", text)

    assert describe(chunks) == [("window", None, 1, 60), ("window", None, 51, 100)]


def test_a_file_without_a_suffix_is_cut_into_windows():
    assert describe(chunk_source_file("Makefile", "all:\n\techo done\n")) == [
        ("window", None, 1, 2)
    ]


def test_text_with_a_syntax_error_is_cut_into_windows():
    chunks = chunk_source_file("src/broken.py", "def pay(:\n    return 1\n")

    assert describe(chunks) == [("window", None, 1, 2)]


def test_a_grammar_missing_from_the_cache_gives_windows(monkeypatch):
    monkeypatch.setattr(tree_sitter_chunker, "load_cached_grammar", lambda language_name: None)

    chunks = chunk_source_file("src/pay.py", "def pay():\n    return 1\n")

    assert describe(chunks) == [("window", None, 1, 2)]


class PackWithBrokenGrammar:
    def language_cache_only(self, name):
        raise DynamicLoadError(f"cannot load the {name} library")


def test_a_grammar_that_cannot_be_loaded_gives_windows(monkeypatch, caplog):
    monkeypatch.setattr(tree_sitter_chunker, "get_grammar_pack", PackWithBrokenGrammar)
    load_cached_grammar.cache_clear()
    try:
        with caplog.at_level(logging.WARNING, logger=tree_sitter_chunker.__name__):
            chunks = chunk_source_file("src/pay.py", "def pay():\n    return 1\n")
    finally:
        load_cached_grammar.cache_clear()

    assert describe(chunks) == [("window", None, 1, 2)]
    assert "cannot load the python library" in caplog.text


class PackWithoutGrammars:
    def language_cache_only(self, name):
        raise CacheMissError(f"language {name!r} is not in the cache")


def test_a_missing_grammar_is_reported_once_per_language(monkeypatch, caplog):
    monkeypatch.setattr(tree_sitter_chunker, "get_grammar_pack", PackWithoutGrammars)
    load_cached_grammar.cache_clear()
    try:
        with caplog.at_level(logging.WARNING, logger=tree_sitter_chunker.__name__):
            assert load_cached_grammar("python") is None
            assert load_cached_grammar("python") is None
    finally:
        # The cached None must not reach the other tests.
        load_cached_grammar.cache_clear()

    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "download_grammars.py" in warnings[0].getMessage()


def test_a_long_function_is_cut_and_every_piece_keeps_its_name():
    body = "\n".join(f"    value_{number} = {number}" for number in range(200))
    text = f"def build_report():\n{body}\n"

    chunks = chunk_source_file("src/report.py", text, max_chunk_characters=500)

    assert len(chunks) > 1
    assert all(len(chunk.text) <= 500 for chunk in chunks)
    assert all(chunk.symbol_name == "build_report" for chunk in chunks)
    assert all(chunk.kind == "function" for chunk in chunks)
    assert chunks[0].start_line == 1
    assert chunks[-1].end_line == 201
    assert_chunks_do_not_overlap(chunks)


def test_text_that_cannot_be_encoded_does_not_raise():
    # A lone surrogate is what a byte that is not UTF-8 becomes when git output is decoded with
    # errors="surrogateescape".
    text = "def pay():\n    return '\udcff'\n"

    assert describe(chunk_source_file("src/pay.py", text)) == [("function", "pay", 1, 2)]


def test_a_path_that_cannot_be_encoded_does_not_raise():
    path = "src/pay\udcff.py"

    assert describe(chunk_source_file(path, "def pay():\n    return 1\n")) == [
        ("function", "pay", 1, 2)
    ]


def test_a_file_of_5000_lines_is_cut_quickly():
    text = "\n".join(
        f"def step_{number}(value):\n    total = value + {number}\n    return total\n"
        for number in range(1250)
    )
    assert text.count("\n") >= 4999

    started = time.perf_counter()
    chunks = chunk_source_file("src/steps.py", text)
    elapsed_seconds = time.perf_counter() - started

    assert len(chunks) == 1250
    # About 0.02 seconds on the owner's laptop; the limit leaves room for a slow CI machine.
    assert elapsed_seconds < 2.0
