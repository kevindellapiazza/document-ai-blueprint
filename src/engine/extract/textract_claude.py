"""Extractor "textract_claude": Amazon Textract reads the text, then Claude
(through the LLM gateway, with structured outputs) turns it into fields.

Useful as a comparison point for "claude_pdf", and for documents where an OCR
text layer helps.
"""

import logging

from engine import aws
from engine.extract.base import (
    ExtractionError,
    ExtractionResult,
    ExtractionTask,
    SourceDocument,
)
from engine.llm_gateway import LlmGateway

logger = logging.getLogger(__name__)

# Cap on the OCR text sent to the model, to keep the cost per document bounded.
MAX_PROMPT_TEXT_CHARS = 15000


def ocr(doc: SourceDocument) -> tuple[str, int]:
    """Return (document text, one Textract LINE block per line; pages billed)."""
    # DetectDocumentText because we only need raw text for the LLM.
    if doc.content is not None:
        document = {"Bytes": doc.content}  # rewritten by a preprocessing step
    else:
        document = {"S3Object": {"Bucket": doc.bucket, "Name": doc.key}}
    resp = aws.textract().detect_document_text(Document=document)
    lines = [b["Text"] for b in resp["Blocks"] if b["BlockType"] == "LINE"]
    # The synchronous API reads one page; a missing count is billed as one page.
    pages = (resp.get("DocumentMetadata") or {}).get("Pages") or 1
    return "\n".join(lines), pages


def build_prompt(instructions: str, text: str) -> str:
    return (
        f"{instructions}\n"
        f"<text_to_analyze>\n{text[:MAX_PROMPT_TEXT_CHARS]}\n</text_to_analyze>\n"
    )


class TextractClaudeExtractor:
    name = "textract_claude"
    # The synchronous Textract API reads single-page documents only.
    max_pages = 1

    def __init__(self, gateway: LlmGateway):
        self._gateway = gateway

    def extract(self, doc: SourceDocument, task: ExtractionTask) -> ExtractionResult:
        # OCR errors propagate: the document could not be read at all.
        text, pages = ocr(doc)
        logger.info("Text extraction complete.")
        try:
            llm = self._gateway.extract(
                task.model_alias,
                system=task.system,
                prompt=build_prompt(task.instructions, text),
                schema=task.schema,
            )
        except Exception as e:
            if aws.is_transient(e):
                raise  # retried later through the queue
            raise ExtractionError.from_model_error(e, text=text, textract_pages=pages) from e
        return ExtractionResult(
            extractor=self.name, fields=llm.data, llm=llm, text=text, textract_pages=pages
        )
