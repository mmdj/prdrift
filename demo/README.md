# Demo page

A public page that shows PRDrift in two minutes. It is temporary: a real front end replaces it later,
so nothing in `src/` knows about it.

```bash
uv run --env-file .env streamlit run demo/streamlit_app.py
```

The button "Check with the AI model" makes a real call of Claude Haiku 5.5, about $0.0006. It needs
`ANTHROPIC_API_KEY`; on a public server use a separate key with a low spending limit, because a restart
resets the page's own daily limit ($0.10). Without the key, or over a limit, the
ready bugs show a saved answer from `examples/`. No database is needed.

| File | What it is |
|---|---|
| `streamlit_app.py`, `page.py`, `style.css` | the page |
| `inside.html` | the cards "What is inside" |
| `prices.py` | the list prices of the Cloudflare models |
| `live_check.py`, `limits.py` | the live check and its limits |
| `saved_examples.py`, `examples/*.json` | the saved answers and how they are read |
| `eval_numbers.py` | the numbers from `evals/reports/` |
| `breakages.py`, `build_examples.py` | the breakages of the shop and the script that asks the models |
| `draw_scheme.py`, `how_it_works_*.svg` | the picture "How it works" |
| `requirements.txt` | the dependencies for the hosting |

## Build the examples again

Needed after a change of the shop, a breakage or the prompt version. The files are never edited by hand.

```bash
uv run --env-file .env python -m demo.build_examples --provider anthropic
```

It costs about $0.11 for the six examples. Without `--provider` only the texts are written again.

## Delete the page

1. Delete `demo/` and `.streamlit/`.
2. In `pyproject.toml`, remove the `demo` dependency group, `default-groups`, `demo/tests` in
   `testpaths`, `demo` in the mypy `files`, and `demo` and `streamlit` in the `no-experiments` contract.
3. Run `uv lock`, then remove the page from `README.md`, `docs/FLOW.md` and `.gitignore`.
