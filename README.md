# PRDrift

**Your tests are green. But is it what you asked for?**

The document says: *"The discount is never more than 50."* The new code allows 100. Every test passes, the
review looks fine, and nobody notices until a customer does.

PRDrift finds this before the merge. It reads the requirements from your document (Word, Markdown or a
Jira card), compares each one with the pull request, and tells you what is done, what is missing and what
the code does differently. Every "done" comes with the line of code that proves it.

[![CI](https://github.com/mmdj/prdrift/actions/workflows/ci.yml/badge.svg)](https://github.com/mmdj/prdrift/actions/workflows/ci.yml)
[![Licence: FSL-1.1-ALv2](https://img.shields.io/badge/licence-FSL--1.1--ALv2-blue)](LICENSE)

<img src="demo/demo.gif" width="100%" alt="The demo page: a document, the requirements found in it, a planted bug, the answer for each requirement, and the price and quality of six models">

**[Try the demo in your browser](https://prdrift.streamlit.app)**: no sign-up, nothing to install. If nobody opened
it for 12 hours, the page is asleep: press the button on it and wait about a minute.

## What you get

A comment in the pull request. This is a real answer about a small invented shop, shortened:

| The document says | PRDrift answers | Why |
|---|---|---|
| Orders with a total of 100 or more get a 10% discount | ✅ `DONE` | `discount = total * 0.10` |
| The discount is never more than 50 | ❌ `CONTRADICTED` | The code caps it at 100: `return min(discount, 100)` |
| The receipt shows the discount as a separate line | ⚠️ `MISSING` | The receipt code changed, but this line was never added |
| *Nothing: nobody asked for this* | ➕ extra behaviour | Orders with five or more items are offered a free coffee |

## Why PRDrift

- **Proof, not an opinion.** The model must quote the line of code behind every `DONE`, and plain code checks
  that the line is really in the pull request. No real quote, no `DONE`.
- **It works with the document you already have.** No special format, no tags in the code. The document can
  be in English, Hebrew or another language.
- **A person decides what counts.** You accept or reject each requirement once. PRDrift asks again only when
  that sentence of the document changes.
- **It notices what nobody asked for.** Behaviour that is in the code but not in the document is listed apart.
- **It is measured, and the numbers are public.** On 15 pull requests with known answers, Claude Haiku 5.5
  found 19 of the 21 planted gaps, raised no false alarm about a gap, and cost $0.0006 per pull request. The
  set is small and synthetic, so every number comes with its interval: [this
  report](evals/reports/20261229T141054Z_anthropic_claude-haiku-5-5.md), [all models](docs/USAGE.md#latest-numbers).
- **It is careful with your code.** Your repository is never cloned and your code is never run. Known kinds of
  keys and passwords are masked before anything goes to a model, and you choose the model provider.

### How it differs

| | The question it answers | What "done" rests on |
|---|---|---|
| Tests | Does the code do what its author had in mind? | the checks the author wrote |
| AI code review | Is the code good? Some tools also read the linked task | the opinion of a model |
| Requirement management tools | Which change belongs to which requirement? | a person who ticks a box |
| **PRDrift** | **Does this pull request do what the document says?** | **a line of code, checked by a program** |

PRDrift does not replace the others; it closes the gap between them.

## How it works

<img src="demo/how_it_works_readme.svg" width="100%" alt="Requirements are extracted by a model and approved by a person; the pull request is cleaned of secrets; the model checks each requirement, code verifies its quotes, and the result becomes a comment in the pull request">

## Try it

**In your browser:** [prdrift.streamlit.app](https://prdrift.streamlit.app).

**On your computer.** You need Python 3.14, [uv](https://docs.astral.sh/uv/) and git. No key, no database, no sign-up:

```bash
git clone https://github.com/mmdj/prdrift.git
cd prdrift
uv run streamlit run demo/streamlit_app.py
```

Plant a bug in the small shop and see what PRDrift says. Without a key the page shows saved answers of real
models; how to switch on live answers is in [`demo/README.md`](demo/README.md).

**Check your own change.** Copy `.env.example` to `.env` and add the key of one model provider (Cloudflare has
a free daily allowance; Anthropic, Groq and Ollama work too):

```bash
uv run --env-file .env prdrift check prd.docx --repo ../my-app --base main --head my-branch
```

Cloudflare is the default; for another provider add `--provider anthropic`, `groq` or `ollama`.

**Check every pull request.** PRDrift runs as a small server that listens to GitHub and answers with a comment:
[setup](docs/USAGE.md#github-webhook). It has no login yet, so do not open it to the internet.

## Coming

- **An agent for unclear cases**: it looks for the missing code itself, with read-only tools, and asks a person
  when it is not sure.
- **Questions to the product manager**, answered on a page in the browser and remembered.
- **An MCP server**: your AI coding assistant reads the approved requirements before it writes the code.
- **A hosted version**, and a GitHub App that installs in a few clicks.
- **Google Docs** as a source, with its comments; **Jira** comments and subtasks.
- **Evidence for audits**: requirement → pull request → commit → who approved it, in one export.
- **Evals on real open source pull requests**, and a gate in CI that stops a change that lowers the quality.

## Documentation

| | |
|---|---|
| [Using PRDrift](docs/USAGE.md) | commands, settings, the GitHub webhook, Jira, the database, evals and prices |
| [Product requirements](docs/PRD.md) | what the product does and why |
| [Architecture](docs/ARCHITECTURE.md) and [decisions](docs/adr/) | how it is built, and the reason for every choice |
| [The flow as built](docs/FLOW.md) | small diagrams, with the code behind each step |
| [Releases](docs/releases/) | what is new in each version |

## Licence

[Functional Source License 1.1](LICENSE) (FSL-1.1-ALv2). You may read, run and change the code for any purpose
except a competing commercial product or service. Two years after its publication each version also becomes
available under Apache 2.0. This is a source-available licence, not an open source one.
