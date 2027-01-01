# Demo page

A public page that shows PRDrift in two minutes. It is temporary: a real front end replaces it later,
so nothing in `src/` knows about it. It runs on Streamlit Community Cloud at
<https://prdrift.streamlit.app> and follows the branch `main`.

```bash
uv run --env-file .env streamlit run demo/streamlit_app.py
```

The buttons "Extract the requirements" and "Check with the AI model" make one real call of Claude
Haiku 5.5 each, about $0.0006. They need
`ANTHROPIC_API_KEY`; on a public server use a separate key with a low spending limit, because a restart
resets the page's own daily limit ($0.10). Without the key, over a limit, or when Anthropic refuses the key, a ready bug shows a saved
answer from `examples/`, but only with the ready English requirements: after an edit the page says how to
get them back. No database is needed.

| File | What it is |
|---|---|
| `streamlit_app.py`, `page.py`, `style.css`, `page_icon.svg` | the page and its icon in the browser tab |
| `inside.html` | the cards "What is inside" |
| `prds/*.md`, `prds/*.json`, `saved_prds.py` | the ready PRDs in English and Hebrew and the requirements extracted from them |
| `prices.py` | the list prices of the Cloudflare models |
| `live_check.py`, `limits.py` | the live extraction and check, and their limits |
| `saved_examples.py`, `examples/*.json` | the saved answers and how they are read |
| `eval_numbers.py` | the numbers from `evals/reports/` |
| `eval_cases.py`, `case_table.py` | the table "Case by case": who failed where, from the CSV and the report of the same runs |
| `measured_decisions.py` | three decisions a measurement made, copied from ADR-0025 and the method of the code search; a test compares them |
| `quote_check.py` | the ready answers of "Code checks the model"; the check is the product's `apply_status_gate()` |
| `breakages.py`, `build_examples.py` | the breakages of the shop and the script that asks the models |
| `draw_scheme.py`, `how_it_works_*.svg` | the picture "How it works"; `how_it_works_readme.svg` is the one in the main `README.md` |
| `requirements.txt` | the dependencies for the hosting |
| `demo.gif` | the recording in the main `README.md`, made without a key, so it shows saved answers |

## Build the examples again

Needed after a change of the shop, a breakage or the prompt version. The files are never edited by hand.

```bash
uv run --env-file .env python -m demo.build_examples --provider anthropic
```

It costs about $0.11 for the six examples. Without `--provider` only the texts are written again.

The same for the PRDs, after a change of their text or of the extraction prompt; about $0.0015:

```bash
uv run --env-file .env python -m demo.build_prds
```

## Delete the page

1. Delete `demo/` and `.streamlit/`.
2. In `pyproject.toml`, remove the `demo` dependency group, `default-groups`, `demo/tests` in
   `testpaths`, `demo` in the mypy `files`, `demo.tests.*` in the mypy overrides, and in the
   `no-experiments` contract `demo` and `streamlit` with their comment and "no demo page" in the name.
3. Run `uv lock`, then remove the page from `README.md`, `docs/FLOW.md` and `.gitignore`.
