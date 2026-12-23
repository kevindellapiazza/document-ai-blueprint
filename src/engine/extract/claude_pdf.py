"""Extractor "claude_pdf" (the default): Claude reads the PDF directly, through
the LLM gateway with structured outputs. No separate OCR step.
"""

import logging

from engine.extract.base import (
    ExtractionError,
    ExtractionResult,
    ExtractionTask,
    SourceDocument,
)
from engine.llm_gateway import LlmGateway

logger = logging.getLogger(__name__)


class ClaudePdfExtractor:
    name = "claude_pdf"

    def __init__(self, gateway: LlmGateway):
        self._gateway = gateway

    def extract(self, doc: SourceDocument, task: ExtractionTask) -> ExtractionResult:
        # S3 read errors propagate: the document could not be read at all.
        pdf_bytes = doc.read_bytes()
        try:
            llm = self._gateway.extract(
                task.model_alias,
                system=task.system,
                prompt=task.instructions,
                schema=task.schema,
                pdf_bytes=pdf_bytes,
            )
        except Exception as e:
            raise ExtractionError(f"model step failed: {e}") from e
        return ExtractionResult(extractor=self.name, fields=llm.data, llm=llm, text=None)
