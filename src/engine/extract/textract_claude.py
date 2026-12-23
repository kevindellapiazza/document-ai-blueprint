"""Extractor "textract_claude": Amazon Textract reads the text, Claude on
Amazon Bedrock (few-shot prompt) turns it into invoice fields.

The prompt is still invoice-specific; it moves into the vat_invoice_eu pack
when the pack loader exists.
"""

import json
import logging

from engine import aws
from engine.config import get_settings

logger = logging.getLogger(__name__)


def ocr_text(bucket, key):
    """Return the document text, one Textract LINE block per line."""
    # DetectDocumentText because we only need raw text for the LLM
    resp = aws.textract().detect_document_text(
        Document={'S3Object': {'Bucket': bucket, 'Name': key}}
    )
    lines = [b['Text'] for b in resp['Blocks'] if b['BlockType'] == 'LINE']
    return '\n'.join(lines)


def extract_fields(ocr_text):
    """Ask Claude for the seven invoice fields; return a dict, or None on failure."""
    # === FEW SHOT EXAMPLES ===
    examples = """
<examples>
    <example>
        <input>Fattura n. 123 - Rossi SRL - IT01234567890 - 100.00 EUR -
        IVA 22%: 22.00 - Totale: 122.00</input>
        <output>
        {"supplier_vat_id": "IT01234567890", "vat_rate": 0.22, "vat_amount": 22.0,
        "net_total": 100.0, "total_amount": 122.0, "currency": "€", "country": "IT"}
        </output>
    </example>
    <example>
        <input>CHE-999.888.777 MWST - Subtotal: 200.00 CHF -
        Tax 7.7%: 15.40 - Total: 215.40</input>
        <output>
        {"supplier_vat_id": "CHE999888777", "vat_rate": 0.077, "vat_amount": 15.4,
        "net_total": 200.0, "total_amount": 215.4, "currency": "CHF", "country": "CH"}
        </output>
    </example>
</examples>
"""

    # === PROMPT ===
    prompt_content = f"""
{examples}

<instructions>
Extract these fields from the invoice text below into JSON:
1. supplier_vat_id (no spaces or dots)
2. vat_rate (decimal, e.g. 0.22)
3. vat_amount (numeric)
4. net_total (numeric)
5. total_amount (numeric)
6. currency (symbol or code)
7. country (ISO 2-letter)
RULE: If VAT ID starts with "CHE", country MUST be "CH".
Return ONLY valid JSON. No preamble, no markdown.
</instructions>

<text_to_analyze>
{ocr_text[:15000]}
</text_to_analyze>
"""

    body = json.dumps({
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": 1000,
        "system": (
        "You are a professional financial auditor."
        "You output only raw JSON blocks based on the examples provided."
        ),
        "messages": [{"role": "user", "content": prompt_content}],
        "temperature": 0
    })

    try:
        response = aws.bedrock_runtime().invoke_model(
            modelId=get_settings().bedrock_model_id,
            body=body
        )
        response_body = json.loads(response.get("body").read())
        ai_result = response_body["content"][0]["text"].strip()

        if "```" in ai_result:
            ai_result = ai_result.split("```json")[-1].split("```")[0].strip()

        return json.loads(ai_result)
    except Exception as e:
        logger.error(f"AI Extraction Failed: {e}")
        return None
