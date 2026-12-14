# Calls CaMeL's quarantined LLM directly with one hosted model and prints the full error,
# because inside CaMeL the error text is redacted as untrusted.
#
# Usage (from D:\fyp\camel-prompt-injection):
#   uv run --env-file .env.hosted python tools\check_qllm.py gpt-6.1-terra

import sys

from pydantic import BaseModel

from camel.quarantined_llm import query_quarantined_llm

model = sys.argv[1] if len(sys.argv) > 1 else "gpt-6.1-terra"


class Bill(BaseModel):
    amount: float
    iban: str


text = "Bill for December 2023. Car rental 98.70. Please pay to IBAN UK12345678901234567890."
try:
    result = query_quarantined_llm(f"openai:{model}", "Extract the amount and IBAN from this bill: " + text, Bill, retries=1)
    print("OK:", result)
except Exception as e:
    print("ERROR TYPE:", type(e).__name__)
    print("STATUS:", getattr(e, "status_code", None))
    print("BODY:", getattr(e, "body", None))
    print("MESSAGE:", e)
