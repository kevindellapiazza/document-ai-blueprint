"""Common interface for the extractors.

An extractor turns one document into fields that match a JSON schema. Every
extractor returns the same ExtractionResult and calls Claude only through the
LLM gateway, so extractors can be swapped and compared on the same documents.

Flow for one document:
    SourceDocument -> preprocess (optional steps, none by default) -> Extractor.extract
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Protocol

from engine import aws
from engine.llm_gateway import LlmResult, Usage


@dataclass(frozen=True)
class SourceDocument:
    """The uploaded document. Bytes are read from S3 only when an extractor needs them."""

    bucket: str
    key: str
    # Set by a preprocessing step that rewrites the file; None means "the object in S3".
    content: bytes | None = None
    # The object in S3 as the worker already read it, so it is not read twice.
    original: bytes | None = field(default=None, repr=False)

    def read_bytes(self) -> bytes:
        if self.content is not None:
            return self.content
        if self.original is not None:
            return self.original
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
    textract_pages: int = 0  # pages billed by Textract, for the cost per document


class ExtractionError(Exception):
    """The model step failed. Carries the document text when it was already read,
    and what was already used (Textract pages; model and tokens when the model
    answered), so the cost of a failed document is still counted."""

    def __init__(
        self,
        message: str,
        text: str | None = None,
        *,
        textract_pages: int = 0,
        model_id: str | None = None,
        usage: Usage | None = None,
    ):
        super().__init__(message)
        self.text = text
        self.textract_pages = textract_pages
        self.model_id = model_id
        self.usage = usage

    @classmethod
    def from_model_error(cls, error: Exception, text: str | None = None,
                         textract_pages: int = 0) -> "ExtractionError":
        """Wrap a failed model call, keeping the tokens of an unusable answer."""
        return cls(
            f"model step failed: {error}",
            text=text,
            textract_pages=textract_pages,
            model_id=getattr(error, "model_id", None),
            usage=getattr(error, "usage", None),
        )


class Extractor(Protocol):
    name: str
    # Most pages the extractor can read in one document; None means no limit of
    # its own (the worker's page limit still applies).
    max_pages: int | None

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
