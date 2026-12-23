"""Common interface for the extractors.

An extractor turns one document into fields that match a JSON schema. Every
extractor returns the same ExtractionResult and calls Claude only through the
LLM gateway, so extractors can be swapped and compared on the same documents.

Flow for one document:
    SourceDocument -> preprocess (optional steps, none by default) -> Extractor.extract
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Protocol

from engine import aws
from engine.llm_gateway import LlmResult


@dataclass(frozen=True)
class SourceDocument:
    """The uploaded document. Bytes are read from S3 only when an extractor needs them."""

    bucket: str
    key: str
    # Set by a preprocessing step that rewrites the file; None means "the object in S3".
    content: bytes | None = None

    def read_bytes(self) -> bytes:
        if self.content is not None:
            return self.content
        response = aws.s3().get_object(Bucket=self.bucket, Key=self.key)
        return response["Body"].read()


@dataclass(frozen=True)
class ExtractionTask:
    """What to extract: instructions for Claude, the output schema and the model alias."""

    system: str
    instructions: str
    schema: dict
    model_alias: str = "haiku"


@dataclass(frozen=True)
class ExtractionResult:
    """The same result shape for every extractor."""

    extractor: str
    fields: dict
    llm: LlmResult  # model, token usage and latency of the Claude call
    text: str | None = None  # raw document text, when the extractor reads it (OCR)


class ExtractionError(Exception):
    """The model step failed. Carries the document text when it was already read."""

    def __init__(self, message: str, text: str | None = None):
        super().__init__(message)
        self.text = text


class Extractor(Protocol):
    name: str

    def extract(self, doc: SourceDocument, task: ExtractionTask) -> ExtractionResult:
        """Return the fields, or raise ExtractionError when the model step fails.

        Errors while reading the document (S3, OCR) are not wrapped: they propagate.
        """
        ...


# A preprocessing step takes a document and returns a new one (for example rotated
# pages, a photo converted to PDF, or a compressed file). Steps are optional and
# chosen per use case by name (pack.yaml "preprocessing"); none are defined today,
# and they are added only when the evaluation results show they improve extraction.
PreprocessingStep = Callable[[SourceDocument], SourceDocument]

# Available steps, by name.
PREPROCESSING_STEPS: dict[str, PreprocessingStep] = {}


def preprocess(doc: SourceDocument, steps: Iterable[PreprocessingStep] = ()) -> SourceDocument:
    """Apply the steps in order. With no steps the document is returned unchanged."""
    for step in steps:
        doc = step(doc)
    return doc
