from ollama import chat

MODEL = "granite4.2:3b"

# The whole conversation lives here; it is sent to the model on every turn
messages = [{"role": "system", "content": "You are a helpful dev assistant. Answer briefly."}]

while True:
    user_text = input("you> ").strip()  # Read user input
    if user_text.lower() == "exit":  # Stop on "exit"
        break

    messages.append({"role": "user", "content": user_text})  # Append user message to history

    # Send the full history, not just the last message - this is the model's "memory"
    response = chat(model=MODEL, messages=messages, options={"temperature": 0})
    answer = response.message.content

    print("model>", answer)  # Print the model's answer
    print(f"(tokens in: {response.prompt_eval_count} | out: {response.eval_count})")

    # Store only the final answer; the hidden reasoning stays out of the history
    messages.append({"role": "assistant", "content": answer})
