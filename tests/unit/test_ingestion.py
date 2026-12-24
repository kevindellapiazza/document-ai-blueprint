"""Checks done before any paid call: PDF signature, page count, batch limit."""

import io
from unittest import mock

import pytest
from pypdf import PdfWriter

from conftest import make_pdf
from engine import ingestion


def test_page_count_of_a_pdf():
    assert ingestion.pdf_pages(make_pdf(1)) == 1
    assert ingestion.pdf_pages(make_pdf(3)) == 3


@pytest.mark.parametrize("data", [b"\x89PNG\r\n", b"PK\x03\x04", b"", b"hello"])
def test_file_without_pdf_signature_has_no_page_count(data):
    assert ingestion.pdf_pages(data) is None


def test_broken_pdf_has_no_page_count():
    assert ingestion.pdf_pages(b"%PDF-1.7 not really a pdf") is None


def test_encrypted_pdf_has_no_page_count():
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.encrypt("secret")
    buffer = io.BytesIO()
    writer.write(buffer)

    assert ingestion.pdf_pages(buffer.getvalue()) is None


def fake_s3(monkeypatch, keys):
    s3 = mock.Mock()
    s3.list_objects_v2.return_value = {"Contents": [{"Key": k} for k in keys]}
    monkeypatch.setattr(ingestion.aws, "s3", lambda: s3)
    return s3


def test_batch_limit_keeps_the_first_documents_in_key_order(monkeypatch):
    keys = [f"raw/b-1/INV-{i}.pdf" for i in (3, 1, 2)]
    fake_s3(monkeypatch, keys)

    assert ingestion.within_batch_limit("bucket", "raw/b-1/", "raw/b-1/INV-1.pdf", 2)
    assert ingestion.within_batch_limit("bucket", "raw/b-1/", "raw/b-1/INV-2.pdf", 2)
    assert not ingestion.within_batch_limit("bucket", "raw/b-1/", "raw/b-1/INV-3.pdf", 2)


def test_batch_under_the_limit_runs_every_document(monkeypatch):
    fake_s3(monkeypatch, [])  # the listing has nothing to compare: under the limit

    assert ingestion.within_batch_limit("bucket", "raw/b-1/", "raw/b-1/INV-9.pdf", 50)


def test_batch_limit_counts_only_files_the_notification_sends(monkeypatch):
    """The S3 notification filter is ".pdf" (case-sensitive): other files never
    reach the worker and take no place in the batch."""
    keys = ["raw/b-1/a.txt", "raw/b-1/b.PDF", "raw/b-1/c.pdf", "raw/b-1/d.pdf"]
    fake_s3(monkeypatch, keys)

    assert ingestion.within_batch_limit("bucket", "raw/b-1/", "raw/b-1/c.pdf", 1)
    assert not ingestion.within_batch_limit("bucket", "raw/b-1/", "raw/b-1/d.pdf", 1)


def test_batch_limit_lists_only_the_batch_folder_once(monkeypatch):
    s3 = fake_s3(monkeypatch, ["raw/b-1/INV-1.pdf"])

    ingestion.within_batch_limit("bucket", "raw/b-1/", "raw/b-1/INV-1.pdf", 50)

    s3.list_objects_v2.assert_called_once_with(
        Bucket="bucket", Prefix="raw/b-1/", Delimiter="/", MaxKeys=1000
    )
