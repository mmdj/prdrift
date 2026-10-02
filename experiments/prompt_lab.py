import sys

from ollama import chat

# Models like emoji; Windows cp1252 output can't print them
sys.stdout.reconfigure(encoding="utf-8")

# Test case: acceptance criteria for the order discount
CRITERIA = """\
1. Orders with a total of 100 or more get a 10% discount.
2. The discount is never more than 50.
3. Orders with a total under 100 get no discount.
"""

# Test case: the code change (criterion 2 is missing - no cap at 50)
DIFF = """\
--- a/orders.py
+++ b/orders.py
@@ -1,3 +1,6 @@
 def order_total(prices):
-    return sum(prices)
+    total = sum(prices)
+    if total >= 100:
+        return total * 0.9
+    return total
"""

# Each item is a function (lambda): the f-string is filled only when we call it
PROMPTS = [
    # 1. Vague one-liner
    lambda criteria, diff: f"Does this code match the requirements? {criteria} {diff}",
    # 2. Role + task + delimiters
    lambda criteria, diff: (
        f"""You are a senior code reviewer.
Check whether the code change in <diff> implements every acceptance criterion in <criteria>.

<criteria>
{criteria}</criteria>

<diff>
{diff}</diff>"""
    ),
    # 3. Same as 2 + strict answer format + one example
    lambda criteria, diff: (
        f"""You are a senior code reviewer.
Check whether the code change in <diff> implements every acceptance criterion in <criteria>.

<criteria>
{criteria}</criteria>

<diff>
{diff}</diff>

Answer with one line per criterion, nothing else, in this format:
number | DONE/MISSING/UNSURE | reason

Example answer:
1 | DONE | the function checks the user role before saving
"""
    ),
]

for number, build_prompt in enumerate(PROMPTS, start=1):
    prompt = build_prompt(CRITERIA, DIFF)
    response = chat(
        model="granite4.2:3b",
        messages=[{"role": "user", "content": prompt}],
        options={"temperature": 0},
    )
    print(f"===== Prompt {number} =====")
    print(response.message.content)
    print("eval_count:", response.eval_count)
    print()
