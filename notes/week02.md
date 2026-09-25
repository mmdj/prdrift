# Week 2 notes

### Day 1 (19.09) — Ollama on CPU (i7-14700K, 32 GB RAM, no GPU)

`ollama ps`: granite4.2:3b — 2.7 GB in RAM, 100% CPU, context 4096.

| Model | eval rate (writing) | prompt eval rate (reading) |
|---|---|---|
| granite4.2:3b | ~10 tok/s (10.15, 9.85) | 125–185 tok/s |
| granite4.2:8b | ~4.3 tok/s | ~53 tok/s |

- Reading is ~12x faster than writing -> ask the model for SHORT, strict answers.
- 8b is ~2.3x slower than 3b ~= size ratio (5.3 GB / 2.2 GB): speed is limited by memory
  bandwidth, every token reads all weights.
- `prompt eval cached: 15` — Ollama reused the cached prompt prefix (same idea as prompt caching).
- TODO: try `/set parameter num_thread 8` (P-cores only) and compare eval rate.

<!-- Add your own day 1 observations below: speed feel, EN vs RU answers, 347*29, did it notice the missing cap of 50? -->
347*29 was gotten a wrong answer, noticed the missing cap of 50. 3b model can't answer even simple code questions

##
###  Day 2 (20.09) — Ollama granite4.2:3b on CPU (i7-14700K, 32 GB RAM, no GPU)

#### 1st experiment
the next question was asked 3 times: "Suggest a name for a tool that checks pull requests against requirements. One name only." it had the next variants :
- Verify
- Check
- Review
- Gate
- Enforcer
- Validator
- Compliance
- ReqCheck
- PRGuard

2 times it was the choice between those options: "Validator", "Gate" were choosen. in the 3rd time it was "Comply".

After /clear command it proposed the following options:
- "ReqCheck"
- "ReqVerify"
- "ReqPass"
- "ReqGate"
- "ReqRule"
- "ReqLint"

and "ReqPass" was choosen.


#### 2nd experiment
after /set parameter temperature 0 and /clear:
Possible candidates:
- PRCheck (but "PR" is two letters, maybe okay but might be too long? It's still one word
if written as PRCheck? Usually PRCheck is considered one word? But sometimes they prefer
no spaces. I'll treat it as one word.)
- ReqVerify (two words? Actually "ReqVerify" is one word if concatenated.)
- Requirement (but that's just the concept, not specific to PRs.)
- Validator (too generic.)
- Reviewer (maybe not clear.)
- Gate (common in CI, but "Gate" might be okay but maybe too vague.)
- Checkpoint? Not ideal.
- PrReq? Might be confusing.

ReqPass was choosen. I did /clear again and got the same list without any variations and "ReqPass" was the winner:
Possible candidates:
- PRCheck (but "PR" is two letters, maybe okay but might be too long? It's still one word
if written as PRCheck? Usually PRCheck is considered one word? But sometimes they prefer
no spaces. I'll treat it as one word.)
- ReqVerify (two words? Actually "ReqVerify" is one word if concatenated.)
- Requirement (but that's just the concept, not specific to PRs.)
- Validator (too generic.)
- Reviewer (maybe not clear.)
- Gate (common in CI, but "Gate" might be okay but maybe too vague.)
- Checkpoint? Not ideal.
- PrReq? Might be confusing.

#### 3nd experiment
I told him my name and asked to remember. And he told me it when I asked. but after /clear command he forgot it and couldn't tell it to me.

##
### Day 3 (22.09) — first call from Python (`ollama` lib 0.6.2, Ollama 0.34.2, granite4.2:3b)

Same prompt every run: system "You are a strict code reviewer. Answer briefly." +
user "Is `return total * 0.9` a 10% discount?", temperature 0.

| Call | `message.thinking` | tokens in | tokens out | Answer |
|---|---|---|---|---|
| no `think` param | reasoning text | 41 | 187 | "Yes, ... 90% of the original amount, which is a 10% discount." — correct, short |
| `think=True` | same text | 41 | 187 | same as above |
| `think=False` | `None` | — | 141 | "No. ... applies a 10% discount ... which is correct. However ... ambiguous" — self-contradicting, long |

- `think` = request switch (what I send); `thinking` = response field (what I get back).
- granite4.2:3b reasons by default: no param behaves like `think=True`.
- ~160 of 187 output tokens were reasoning; the visible answer was ~25. Output tokens != length
  of the visible answer. Reasoning tokens are billed and slow down the reply.
- The reasoning is useful for debugging: it shows the model re-reading "Answer briefly" and
  deciding to keep it short.
- Turning reasoning off saved only ~25% tokens AND made the answer worse: without a "draft",
  the small model reasoned inside the answer and contradicted itself. My prediction
  ("same answer, far fewer tokens") was wrong on both counts -> measure, don't guess (eval).
- Windows gotcha: printing the answer failed with `UnicodeEncodeError` (narrow no-break space
  U+202F in "90 %") when output went through the cp1252 console encoding; fix:
  `$env:PYTHONIOENCODING="utf-8"` or `python -X utf8 script.py`.

#### Memory experiment — `chat_loop.py` with and without line 23 (append assistant answer)

Same 4 inputs, temperature 0, granite4.2:3b. "Without" = only user messages go into history.

| Input | Without line 23 | tokens in | With line 23 | tokens in |
|---|---|---|---|---|
| My name is Misha. | "Hi Misha! How can I help you today?" | 31 | "Hi Misha! Nice to meet you. How can I help?" | 31 |
| What is 2+2? | "4." | 43 | "2 + 2 = 4." | 64 |
| What is my name? | "Your name is Misha." | 53 | "Your name is Misha." | 89 |
| Repeat your previous answer. | "2+2 = 4. / Your name is Misha. / Misha" — confused mash-up, **940 tokens out** | 63 | "Your name is Misha." — correct | 112 |

- Prediction confirmed: the name survives (it sits in a USER message), but the model cannot see
  its own past answers -> "repeat your previous answer" fails.
- It didn't say "I don't know" — it guessed and glued pieces together (confident wrong answer),
  and burned 940 output tokens (~1.5 min on CPU) reasoning about a history that isn't there.
- `/clear` in the Ollama CLI = wipe everything (`messages = messages[:1]`); dropping line 23 = lose
  only half of the conversation.
- Cost of memory: tokens in grows every turn because the whole history is resent
  (31 -> 64 -> 89 -> 112 with answers; 31 -> 43 -> 53 -> 63 without). Context window is 4096,
  so long chats must trim or summarize history.
- Surprise: the first turn has identical input in both runs, yet the reply differed
  ("How can I help you today?" vs "Nice to meet you") and an earlier run spent 122 vs 50 output
  tokens. temperature 0 is NOT a full guarantee of identical output (CPU math/threading can
  change tiny numbers, and one different token changes everything after it).

##
### Day 4 (23.09) — prompt lab: 3 prompts, 1 test case (`prompt_lab.py`, granite4.2:3b, temperature 0)

Test case: criteria "10% off for >= 100 / discount never more than 50 / no discount under 100";
diff returns `total * 0.9` for >= 100 with no cap. Expected: 1 DONE, 2 MISSING, 3 DONE.

| Prompt | Found the missing cap of 50? | Format followed? | Output tokens |
|---|---|---|---|
| 1 — vague | Yes, but hedged: flip-flops between "50 money" and "50%" several times | No format asked; long essay, not parseable | 5490 |
| 2 — role + delimiters | **No** — says all 3 criteria are met ("10% is ≤ 50%") | No format asked; tidy list, but wrong | 754 |
| 3 — + format + example | **Yes** — `2 \| MISSING \| Discount may exceed 50` | Yes — exactly 3 lines `number \| STATUS \| reason` | 1338 |

- Only prompt 3 is both correct and machine-readable (split each line by `|`).
- Prompt 2 failed because criterion 2 is ambiguous ("50" of what?), not only because of the prompt.
  Prompt 1 even named the ambiguity. Lesson: fix the criterion text ("discount amount is never
  more than 50 currency units") or let the model answer UNSURE.
- Output tokens != visible answer: prompt 3 printed 3 short lines but spent 1338 tokens —
  most of it is hidden reasoning (`message.thinking`), see Day 3.
- Windows gotcha again: emoji (✅) in the answer crashed `print` with cp1252;
  fix in code: `sys.stdout.reconfigure(encoding="utf-8")`.

##
### Day 6 (25.09) — `drift_v0.py`: first self-scoring eval, 4 models, 3 cases, 12 checks

Prompt 3 from day 4 + one `EXTRA | ...` line. Temperature 0. Score = 3 cases × (3 criteria + EXTRA).
Cloud prices: ollama.com/pricing on 25.09.2026 (gemma4 $0.14/$0.40, gpt-oss:20b $0.07/$0.30 per 1M in/out).

| Model | Score (script) | Score (real) | MISSING in case2? | EXTRA in case3? | False alarms | Time, 3 cases | Tokens in/out | Cost |
|---|---|---|---|---|---|---|---|---|
| granite4.2:3b (local) | 11/12 | **10/12** | No — read "50" as 50% | No — copied the format template, script counted it as found | none | not measured | — | $0 |
| granite4.2:8b (local) | 11/12 | 12/12 if the case3 bug is real (see below) | **Yes**, with example: total=600 -> discount 60 > 50 | Yes, real | none | ~30+ min (interrupted-level slow) | — | $0 |
| gemma4:cloud | **12/12** | 12/12 | Yes | Yes | none | **4 s** | 990 / 182 | $0.00021 |
| gpt-oss:20b-cloud | 11/12 | 11/12 | Yes | Yes | case2 EXTRA: "returns discounted total instead of discount amount" — invented | 21 s | 1044 / 1871 | $0.00063 |

- **The scorer can lie.** 3b's `EXTRA` line was the template text "behaviour not in the criteria, or none";
  the rule "anything except none = found" counted it as a hit. Read raw answers before trusting a score.
  TODO (week 3): treat an echoed template as a wrong answer; structured output removes the problem.
- **Ground truth can be wrong.** In case3 the bulk bonus (−5) is subtracted BEFORE the `>= 100` check:
  5 items for 102 -> 97 -> no discount, which breaks criterion 1. We didn't see this when labelling on
  day 5; only 8b found it. With case3 crit. 1 = MISSING the ranking flips: 8b 12, gemma4 11, gpt-oss 10,
  3b 9 (real). One label decides the winner -> 3 cases prove nothing; the measuring system is the value.
- **Rule for future cases: one case = one defect.** TODO (week 3): rebuild case3 so the bonus is
  subtracted AFTER the discount, regenerate `case3.diff`, keep `EXPECTED` as is.
- **Thinking is a cost knob, not a free upgrade.** gpt-oss: ~90% of 1871 output tokens were hidden
  reasoning (1.4–2.7k chars per case) -> 3x the price and 5x the time of gemma4, and one invented
  finding (overthinking). gemma4 answered with no thinking, 12/12.
- Why 8b took ~30 min: granite reasons by default (day 3: ~85% of output tokens are thinking);
  ~1000+ tokens per case at ~4.3 tok/s is minutes per case before prompt reading. Local 8b is unusable
  for iteration on this CPU; 3b is only good for "does the code run".
- Decision: **gemma4:cloud is the default model for development** (fast, cheap, best score).
  All cloud runs today cost < $0.001 in total.
- Prompt fix (step 4 of the task) skipped today: gemma4 already scores 12/12 and time went to the
  4-model comparison. The two known prompt weaknesses stay open: ambiguous "50" and template echo in EXTRA.
- Script now has a model menu (1–4, Enter = quit), per-call time, tokens in/out, thinking length, cost.
