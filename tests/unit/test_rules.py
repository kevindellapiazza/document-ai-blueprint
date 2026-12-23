"""Characterization tests for the deterministic helpers: VAT ID format and
allowed rates table (now in the vat_invoice_eu pack's rules.py), and the PDF
header check."""

import io

import pytest


@pytest.mark.parametrize(
    "vat_id, country",
    [
        ("IT01234567890", "IT"),
        ("it01234567890", "it"),
        ("IT 012.345.678 90", "IT"),
        ("DE123456789", "DE"),
        ("FR12345678901", "FR"),
        ("FRAB123456789", "FR"),
        ("ESX1234567Z", "ES"),
        ("ES12345678A", "ES"),
        ("CHE123456789", "CH"),
        ("CHE123456789MWST", "CH"),
        ("CHE 123.456.789 TVA", "CH"),
        ("CHE123456789IVA", "CH"),
        ("CHE-123.456.789", "CH"),  # dashes removed since v4 (v3 rejected it)
        ("BE0123456789", "BE"),
    ],
)
def test_valid_vat_ids(pipeline, vat_id, country):
    assert pipeline.validate_vat_format(vat_id, country) is True


@pytest.mark.parametrize(
    "vat_id, country",
    [
        ("IT0123456789", "IT"),  # 10 digits
        ("IT012345678901", "IT"),  # 12 digits
        ("DE12345678", "DE"),
        ("FR1234567890", "FR"),
        ("ES1234567", "ES"),
        ("CHE123456789VAT", "CH"),
        ("BE123456789", "BE"),
        ("DE123456789", "IT"),  # right format, wrong country
    ],
)
def test_invalid_vat_ids(pipeline, vat_id, country):
    assert pipeline.validate_vat_format(vat_id, country) is False


@pytest.mark.parametrize("vat_id, country", [("", "IT"), (None, "IT"), ("IT01234567890", "")])
def test_missing_vat_id_or_country_is_invalid(pipeline, vat_id, country):
    assert pipeline.validate_vat_format(vat_id, country) is False


def test_country_without_pattern_is_accepted(pipeline):
    assert pipeline.validate_vat_format("anything", "NL") is True


def test_allowed_rates_table(pipeline):
    assert pipeline.load_allowed_rates() == {
        "DE": [0.19, 0.07],
        "IT": [0.22, 0.1, 0.04],
        "BE": [0.21, 0.12, 0.06],
        "FR": [0.2, 0.1, 0.055, 0.021],
        "ES": [0.21, 0.1, 0.04],
        "CH": [0.081, 0.025],
    }


def test_allowed_rates_country_is_upper_cased(pipeline):
    rows = [{"country": "it", "rate": "0.22"}]
    assert pipeline.rules.allowed_rates(rows) == {"IT": [0.22]}


def test_pdf_header_check(pipeline):
    fakes = pipeline.fakes
    assert pipeline.is_valid_pdf("b", "k.pdf") is True
    fakes.pdf_header = b"PK\x03\x04"
    assert pipeline.is_valid_pdf("b", "k.pdf") is False


def test_pdf_header_check_returns_false_on_s3_error(pipeline):
    pipeline.fakes.s3.get_object.side_effect = RuntimeError("access denied")
    assert pipeline.is_valid_pdf("b", "k.pdf") is False


def test_pdf_header_check_reads_only_the_first_bytes(pipeline):
    fakes = pipeline.fakes
    fakes.s3.get_object.side_effect = lambda **kw: {"Body": io.BytesIO(b"%PDF-1.7")}
    pipeline.is_valid_pdf("b", "k.pdf")
    fakes.s3.get_object.assert_called_once_with(Bucket="b", Key="k.pdf", Range="bytes=0-4")
