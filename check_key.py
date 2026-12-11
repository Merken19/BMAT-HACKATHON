"""Quick check that the hackathon API key in .env works."""
from dotenv import load_dotenv
import anthropic

load_dotenv(override=True)  # .env wins over any key already set in the shell

client = anthropic.Anthropic()
response = client.messages.create(
    model="claude-opus-5-5",
    max_tokens=256,
    output_config={"effort": "low"},
    messages=[{"role": "user", "content": "Reply with: hackathon key works"}],
)
for block in response.content:
    if block.type == "text":
        print(block.text)
print("tokens used:", response.usage.input_tokens, "in /", response.usage.output_tokens, "out")
