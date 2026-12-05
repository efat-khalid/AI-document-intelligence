# AI usage disclosure and prompts

## 1. AI-assisted development

This project was built with substantial help from **Claude (Anthropic)**, used as a coding assistant in an
agentic coding environment. The assistant:

* proposed the architecture and technology choices from the assignment brief (reviewed and accepted by me),
* wrote most of the source code, tests, the synthetic-dataset generator, the evaluation and benchmark scripts,
  the Docker setup and these documents,
* ran the test suite, evaluation and benchmarks in a Linux sandbox and fixed the defects they revealed
  (for example: a dataclass field-name collision, attempt counting on failed jobs, and quantity-only
  "hallucinated" line items surviving verification).

My role: defining requirements and priorities, reviewing the design and code, running the system locally
with Docker, recording the walkthrough, and choosing the LLM provider used for the reported LLM metrics.
All measured numbers in `EVALUATION.md` come from actual runs of `eval/evaluate.py` and `eval/benchmark.py`.
None of them are estimates.

Main prompts given to the assistant (paraphrased, in order):

1. "Read the assignment PDF, analyse it, and suggest the best approach."
2. "Can you complete it yourself? Build it end to end. Use the GitHub repo efat-khalid/AI-document-intelligence."
3. "The LLM API key is not mandatory to start; make the LLM provider configurable."

## 2. Prompts used inside the product (runtime)

Source: `backend/app/extraction/prompts.py` (version `extract-v1`). Temperature 0, JSON-only output.

### System prompt

```text
You are a meticulous financial document extraction engine.
You read the text of ONE business document (invoice, receipt or bill), which may come from OCR and contain noise.
You return ONLY a JSON object, no prose.

Hard rules:
1. Never invent, guess or calculate a value. If a field is not printed in the text, return null for its value.
   Do not compute tax from total minus subtotal, do not infer currency from a country, do not invent dates.
2. For every non-null field give "evidence": the exact substring of the input text (copied character for
   character, max 120 chars) from which you read the value. If you cannot quote evidence, the value must be null.
3. "confidence" is a number from 0 to 1 reflecting how sure you are (OCR noise, ambiguity, multiple candidates).
4. Normalise values: dates as YYYY-MM-DD; amounts as plain decimal numbers without thousands separators or
   currency symbols (e.g. 1234.50); currency as an ISO 4217 code only if a symbol or code is printed.
5. supplier_name is the party issuing the invoice (seller); customer_name is the party billed (buyer).
6. total is the final amount payable including tax. subtotal is the amount before tax.
7. Line items: one entry per printed item row. Use null for any column that is not printed.
```

### User prompt template

The template asks for `is_invoice`, the eight header fields as `{value, confidence, evidence}` objects, and
`line_items` with description, quantity, unit_price, amount and evidence, followed by the document text inside
`<document>` tags. Full text: `prompts.py`.

### Why the prompt alone is not trusted

The model's output goes through `verify_against_source()` (`extraction/extractor.py`):

* the quoted evidence must appear in the document text (fuzzy match ≥ 90% to tolerate OCR noise),
* the evidence must actually contain the value. Amounts are compared numerically, dates by day and year, and names fuzzily,
* line items survive only if their description or amount is found in the text,
* anything that fails is set to `null`, recorded in `field_meta`, and raised as an `UNVERIFIED_VALUE` warning,
  which sends the invoice to manual review.

The unit test `test_llm_extraction_and_evidence_verification` feeds a deliberately hallucinating fake LLM
(wrong total with real-looking evidence, invented currency, invented line item) and asserts that all three are removed.
