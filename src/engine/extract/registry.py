"""Extractors by name. Each use case picks one; "claude_pdf" is the default.

Today the choice comes from the EXTRACTOR setting of the Lambda; it moves into
the use-case configuration when packs are loaded.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # avoid an import cycle: the settings import this module
    from engine.llm_gateway import LlmGateway

DEFAULT_EXTRACTOR = "claude_pdf"
EXTRACTOR_NAMES = ("claude_pdf", "textract_claude")


class UnknownExtractorError(ValueError):
    """The configured extractor name is not one of EXTRACTOR_NAMES."""


def check_extractor_name(name: str) -> str:
    if name not in EXTRACTOR_NAMES:
        raise UnknownExtractorError(
            f"unknown extractor {name!r}; known: {list(EXTRACTOR_NAMES)}"
        )
    return name


def get_extractor(name: str, gateway: "LlmGateway"):
    """Return the extractor called `name`, wired to the gateway."""
    check_extractor_name(name)
    # Imported here so that importing the registry (for example from the settings)
    # does not pull in the extractors and their dependencies.
    if name == "claude_pdf":
        from engine.extract.claude_pdf import ClaudePdfExtractor

        return ClaudePdfExtractor(gateway)
    from engine.extract.textract_claude import TextractClaudeExtractor

    return TextractClaudeExtractor(gateway)
