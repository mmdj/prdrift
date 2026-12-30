"""Read the numbers of the eval runs from the committed reports in evals/reports/."""

import logging
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from demo.prices import compute_list_price

logger = logging.getLogger(__name__)

REPORTS_FOLDER = Path(__file__).parents[1] / "evals" / "reports"

MODEL_LABELS = {
    "claude-opus-5-6": "Claude Opus 5.6",
    "@cf/openai/gpt-oss-120b": "gpt-oss-120b",
    "claude-sonnet-5-6": "Claude Sonnet 5.6",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "@cf/openai/gpt-oss-20b": "gpt-oss-20b",
    "@cf/zai-org/glm-4.7-flash": "GLM-4.7 Flash",
}

# How far below the best quality a model may be and still win by its price.
VALUE_MARGIN = 0.05

# "7 of 9 = 0.78 (0.45-0.96)": the count, the share and its 90% interval.
SHARE = r"(\d+) of (\d+) = [\d.]+ \(([\d.]+)-([\d.]+)\)"

MODEL_PATTERN = re.compile(r"^# Eval report: (?P<provider>[^,]+), (?P<model>.+)$", re.MULTILINE)
CASES_PATTERN = re.compile(r"^- Cases: (\d+)$", re.MULTILINE)
# The "drift" row of the totals: cases, precision, recall, F1. Only the recall is read.
FOUND_GAPS_PATTERN = re.compile(rf"^\| drift \| \d+ \| [^|]+ \| {SHARE} \|", re.MULTILINE)
# The "extraction" row of the totals: cases, precision, recall, F1. Only the precision is read.
RIGHT_REQUIREMENTS_PATTERN = re.compile(rf"^\| extraction \| \d+ \| {SHARE} \|", re.MULTILINE)
EXTRA_BEHAVIOUR_PATTERN = re.compile(
    rf"^- Right yes or no on undocumented behaviour: {SHARE}$", re.MULTILINE
)
FALSE_ALARMS_PATTERN = re.compile(
    # A pull request without a usable answer is left out of the count, and the line then goes on.
    r"^- False alarms per PR where [^:]+: [\d.]+ \((\d+) in (\d+) PRs?\)",
    re.MULTILINE,
)
# The "drift" row of the cost table: cases, tokens, total $, median $, median s. A model without a
# bill has "n/a" for the price.
COST_PATTERN = re.compile(
    r"^\| drift \| (?P<cases>\d+) \| (?P<input>\d+) / (?P<output>\d+) \| (?:\$(?P<usd>[\d.]+)|n/a)"
    r" \| [^|]+ \| (?P<seconds>[\d.]+) \|",
    re.MULTILINE,
)


class Share(BaseModel):
    """How many of how many, with the 90% interval of the true share."""

    model_config = ConfigDict(frozen=True)

    right: int
    total: int
    low: float
    high: float


class EvalNumbers(BaseModel):
    """What the page says about one eval run."""

    model_config = ConfigDict(frozen=True)

    model: str
    # The name of the files of this run in evals/reports/, without the extension.
    run_name: str
    case_count: int
    right_requirements: Share
    found_gaps: Share
    extra_behaviour: Share
    false_alarm_count: int
    correct_pull_request_count: int
    # The average price of one pull request without any free allowance.
    cost_usd: float
    median_seconds: float

    @property
    def quality(self) -> float:
        """The average of the three shares, each with the same weight."""
        shares = (self.extra_behaviour, self.found_gaps, self.right_requirements)
        return sum(share.right / share.total for share in shares) / len(shares)


def get_model_label(model: str) -> str:
    """Return the short name of the model."""
    return MODEL_LABELS.get(model, model)


def make_share(match: re.Match[str]) -> Share:
    """Return the share a pattern with SHARE has found."""
    right, total, low, high = match.groups()
    return Share(right=int(right), total=int(total), low=float(low), high=float(high))


def parse_report(report: str, run_name: str) -> EvalNumbers:
    """Return the numbers of one report; raise ValueError when one of them is not there."""
    model = MODEL_PATTERN.search(report)
    cases = CASES_PATTERN.search(report)
    right_requirements = RIGHT_REQUIREMENTS_PATTERN.search(report)
    found_gaps = FOUND_GAPS_PATTERN.search(report)
    extra_behaviour = EXTRA_BEHAVIOUR_PATTERN.search(report)
    false_alarms = FALSE_ALARMS_PATTERN.search(report)
    cost = COST_PATTERN.search(report)
    if (
        model is None
        or cases is None
        or right_requirements is None
        or found_gaps is None
        or extra_behaviour is None
        or false_alarms is None
        or cost is None
    ):
        raise ValueError("the report lacks one of the numbers of the demo page")
    cost_usd = (
        compute_list_price(model["model"], int(cost["input"]), int(cost["output"]))
        if cost["usd"] is None
        else float(cost["usd"])
    )
    if cost_usd is None:
        raise ValueError(f"the price of {model['model']} is not known")
    return EvalNumbers(
        model=model["model"],
        run_name=run_name,
        case_count=int(cases[1]),
        right_requirements=make_share(right_requirements),
        found_gaps=make_share(found_gaps),
        extra_behaviour=make_share(extra_behaviour),
        false_alarm_count=int(false_alarms[1]),
        correct_pull_request_count=int(false_alarms[2]),
        cost_usd=cost_usd / int(cost["cases"]),
        median_seconds=float(cost["seconds"]),
    )


def is_clearly_different(shares: list[Share]) -> bool:
    """Say whether the best and the worst share differ by more than chance explains.

    A strict rule: their 90% intervals must not overlap.
    """
    return max(share.low for share in shares) > min(share.high for share in shares)


def find_best_value(models: list[EvalNumbers]) -> EvalNumbers:
    """Return the cheapest model whose quality is close to the best one.

    Not quality divided by price: with that rule a very cheap model wins however bad it is.
    """
    best_quality = max(numbers.quality for numbers in models)
    good_models = [numbers for numbers in models if numbers.quality >= best_quality - VALUE_MARGIN]
    return min(good_models, key=lambda numbers: numbers.cost_usd)


def load_newest_numbers(reports_folder: Path = REPORTS_FOLDER) -> dict[str, EvalNumbers]:
    """Return the numbers of the newest readable report of every model, by model name."""
    numbers_by_model: dict[str, EvalNumbers] = {}
    # The file name starts with the UTC time of the run, so a later report replaces an earlier one.
    for path in sorted(reports_folder.glob("*.md")):
        try:
            numbers = parse_report(path.read_text(encoding="utf-8"), path.stem)
        except (ValueError, OSError) as error:
            logger.warning("eval report %s is not shown: %s", path.name, error)
            continue
        numbers_by_model[numbers.model] = numbers
    return numbers_by_model
