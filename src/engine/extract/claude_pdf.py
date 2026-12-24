"""Extractor "claude_pdf" (the default): Claude reads the PDF directly, through
the LLM gateway with structured outputs. No separate OCR step.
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


class ClaudePdfExtractor:
    name = "claude_pdf"
    max_pages = None  # no limit of its own: the worker's page limit applies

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
            if aws.is_transient(e):
                raise  # retried later through the queue
            raise ExtractionError.from_model_error(e) from e
        return ExtractionResult(extractor=self.name, fields=llm.data, llm=llm, text=None)
