# VCM — VAT Compliance Monitor

[![Build Status](https://github.com/kevindellapiazza/document-ai-blueprint/actions/workflows/build-test.yml/badge.svg)](https://github.com/kevindellapiazza/document-ai-blueprint/actions)
[![Infrastructure as Code](https://img.shields.io/badge/IaC-AWS%20SAM-orange.svg)](https://aws.amazon.com/serverless/sam/)

> A serverless pipeline on AWS that checks European VAT invoices as soon as they are uploaded. Amazon Textract reads the text, **Claude Haiku 4.5 on Amazon Bedrock** extracts the key fields, and plain Python code verifies them. The whole stack is defined as code with AWS SAM.

**Status:** the VAT Compliance Monitor was released as [v3.1.0](https://github.com/kevindellapiazza/document-ai-blueprint/releases/tag/v3.1.0). The project is evolving into the **Document AI Blueprint** (v4): a reusable engine for document checks with measured accuracy and cost per document. Since v3.1.0, the stack has been cleaned up for cost and the first v4 engine parts are in place (see "Changes since v3.1.0"). The sections above that describe v3.1.0 are rewritten when v4 is complete.

---

## The business problem

- Checking supplier invoices by hand is slow and repetitive work for finance teams.
- A wrong VAT rate, an invalid VAT ID or totals that do not add up can lead to rejected filings or penalties.
- The checks are often spread across email, spreadsheets and accounting tools, so errors are easy to miss.

VCM shows how this work can be automated on AWS, while a person still handles the invoices that fail a check.

---

## What it does

- **Checks every uploaded PDF invoice (up to 4 MB and 5 pages) automatically:** VAT ID format, VAT rate and totals.
- **Flags failures with the reason** (for example "Invalid VAT rate 0.25 for country IT") and emails them to a person for review.
- **Pay-per-use:** only serverless, on-demand services; nothing runs when no invoice is uploaded.
- **Supports six countries:** Italy, Germany, France, Spain, Belgium and Switzerland.

Accuracy and cost per invoice have not been measured on a test set yet. Measuring them is a core part of v4.

---

## Interactive preview

Try the pipeline in the Streamlit app:
**[Launch Validation App](https://vat-compliance-monitor-lfentssvkbaggt5qrfekkb.streamlit.app/)**

The "Instant Demo" and "Analytics Dashboard" pages show stored results. The "Live Pipeline Test" page uploads a real invoice to AWS and is password-protected to control cost: message me on LinkedIn for access.

---

## System architecture

This diagram shows how invoices flow through the system from upload to validation and analytics. It still shows the `ocrmypdf` preprocessing step of v3.1.0, which has since been removed.

![Architecture Diagram](docs/VCM-architecture.png)

### Medallion layers

The data is organized in three layers, following the Medallion Architecture approach:

* **Bronze:** raw, ingested data.
* **Silver:** cleaned and processed data.
* **Gold:** business-ready datasets.

![Medallion Architecture Diagram](docs/VCM_medallion_architecture.drawio.png)

**[Full methodology here](https://github.com/kevindellapiazza/data-foundations-for-ai)**

---

## How it works

1.  **Upload:**
    A PDF uploaded to the `raw/` prefix of the invoice bucket triggers the extraction Lambda. Since v4, files of one batch go into a folder `raw/<batch_id>/`; a file put straight into `raw/` belongs to the batch `single`. In v4 each upload is a message on an **Amazon SQS** queue: the Lambda takes one document at a time, at most 3 in parallel, and a document that fails 3 times moves to a dead-letter queue, without holding back the others. Before any paid call the Lambda checks the file size, the page count and the number of documents in the batch, and claims the document in DynamoDB, so the same file in the same batch is processed once even if the upload is reported twice.

2.  **Extraction and validation:**
    The **extraction Lambda** runs three steps:
    * **Text extraction:** **Amazon Textract** (`DetectDocumentText`) reads the text from the document, including scanned pages.
    * **Field extraction:** **Claude Haiku 4.5 on Amazon Bedrock** receives the text and returns seven fields: supplier VAT ID, country, currency, net total, VAT rate, VAT amount and total amount. The call goes through an EU cross-region inference profile.
    * **Deterministic checks:** Python code verifies the fields (see "AI reliability" below).

3.  **Storage and state:**
    * The result (`PASS` or `FAIL`, with the reasons; in v4 also the decision `approved`, `review` or `rejected`) is saved to **Amazon DynamoDB**.
    * The structured data is also saved as **Parquet** in a separate analytics bucket.
    * A short status message is sent to **Slack**, if Slack is configured.

4.  **Alerting (optional):**
    When alert addresses are configured, every new document that is not approved triggers the **alert Lambda** through a DynamoDB stream, once, when its result is stored (not when a person changes the decision later, and not when the record expires). It emails the finance team with **Amazon SES**: "To check" with the reasons, or "Rejected" with the failed checks. Approved documents are reported on Slack only.

5.  **Analytics:**
    An **AWS Glue crawler**, run on demand, catalogs the Parquet files so they can be queried with SQL in **Amazon Athena**.

---

## Key features

1.  **Infrastructure as Code:** S3 buckets, DynamoDB table, the Lambda functions, IAM roles, log groups and event triggers are defined in one `infra/template.yaml` file and deployed with `sam deploy`.

2.  **Scanned PDFs without extra steps:** Amazon Textract reads scanned pages directly, so no separate OCR step is needed.

3.  **AI-based field extraction:** Amazon Textract plus Claude Haiku 4.5 extract VAT IDs, amounts and rates from invoices with different layouts and languages.

4.  **Analytics layer:** results are stored as Parquet and cataloged by AWS Glue, so they can be queried with standard SQL in Amazon Athena.

---

## Data handling

What happens to an invoice, step by step:

* **Region:** the stack runs in `eu-central-1` (Frankfurt). Bedrock is called through an EU cross-region inference profile. AWS documents that requests to an inference profile tied to a geography, such as the EU, [stay within that geography](https://docs.aws.amazon.com/bedrock/latest/userguide/geographic-cross-region-inference.html), so a request can be processed in another EU region.
* **Model provider:** according to the [Amazon Bedrock documentation](https://docs.aws.amazon.com/bedrock/latest/userguide/data-protection.html), model providers do not have access to customer prompts and completions.
* **Storage:** uploaded PDFs are deleted from S3 automatically after 30 days (configurable); old object versions after 7 more days. DynamoDB holds the extracted fields, the result, the check results, the cost of the document, the evidence (page and a quote of at most 200 characters per field) and, with Textract, the first 3,000 characters of the document text. DynamoDB deletes each record automatically once it is older than the same retention period, usually within a few days of expiry; point-in-time recovery backups can still restore it for up to 35 days. The Parquet files in S3 keep the fields, the decision, the check results and the cost, without any text copied from the document (no quotes, no OCR text).
* **Encryption:** both S3 buckets use server-side encryption with S3-managed keys (SSE-S3, AES-256). DynamoDB encrypts data at rest by default. All calls to AWS services use TLS.
* **Leaving AWS:** the Slack message contains the document ID (batch and file name), the decision and the reasons (for approved documents, the cost instead). The alert email, sent only for documents to check or rejected, contains the document ID, batch, pack, decision and the reasons or failed checks. A reason can include an extracted value, for example "Invalid VAT rate 0.19 for country IT"; these copies stay in Slack and in the mailbox after the 30-day deletion. Neither message contains evidence quotes or document text, and neither do the logs.
* **Network:** the Lambda functions call AWS services through their public HTTPS endpoints.

### Private networking (AWS PrivateLink): ready to add, off on purpose

PrivateLink would keep the traffic between the Lambda functions and Bedrock inside the AWS network, without public endpoints. It is a known, well-documented change, deliberately not enabled because it adds a fixed monthly cost that this project does not need yet.

What it takes:
* run the Lambda functions in private subnets of a VPC;
* add an interface VPC endpoint for `bedrock-runtime` (and for Textract and SSM, if all traffic must stay private);
* add gateway endpoints for S3 and DynamoDB (free);
* keep in mind that the Slack webhook is on the internet, so it would need a NAT gateway or would be dropped.

Cost: an interface endpoint costs 0.012 USD per hour per Availability Zone in Frankfurt, plus 0.01 USD per GB processed (AWS price list, December 2026). One endpoint in two Availability Zones is about 17.5 USD per month, even with no traffic. For a demo that sits idle most of the time, that is the main cost, so it stays off until a client needs it.

---

## AI reliability: Claude reads, code verifies

The model's output is never trusted on its own. After extraction, Python code applies three groups of checks:

1.  **VAT ID format:** the supplier's VAT ID must match the national pattern for its country (IT, DE, FR, ES, CH, BE).
2.  **Allowed VAT rate:** the rate must be in the table of allowed rates for that country ([`packs/vat_invoice_eu/reference/allowed-vat-rates.csv`](packs/vat_invoice_eu/reference/allowed-vat-rates.csv)).
3.  **Math checks** (0.05 tolerance for rounding): net × rate = VAT, net + VAT = total, total − VAT = net.

If any check fails, or if the model's answer cannot be read, the status becomes `FAIL` and the invoice goes to a person by email. In v4 the status comes from a decision: `approved` only when every field has a value and evidence and every check passed; `rejected` when a check fails on values the model has shown in the document; `review` in every other case. Only `approved` gives `PASS`. Files that are not PDFs, are encrypted, are larger than 4 MB, have more than 5 pages, or come after the first 50 documents of a batch are skipped before any paid call and only logged (all limits are template parameters). Files put straight into `raw/` count as one batch until they are deleted after 30 days. The system flags problems; it does not replace human review.

---

## Analytics-ready data lake

1.  The `textract-lambda` saves every result to S3 in **Parquet**, a columnar format.
2.  An **AWS Glue crawler** scans these files and updates the AWS Glue Data Catalog.
3.  The data can then be queried with SQL in **Amazon Athena**, without a database server.

In v4 the Parquet files of each batch sit in their own folder, `batch_id=<batch>/`, so Athena shows one table with a `batch_id` column and can read a single batch without scanning the others.

The query below reads the results of a batch test from the data lake.

![Athena Query Results](docs/athena_test.png)

---

## Notifications

![Alerts Notification Example](docs/alert_example.png)

* **Slack (operational feed):** one message for every processed invoice, to follow throughput and errors.
* **Email via SES (alert):** sent **only** when an invoice fails a check (`status: FAIL`), so a person can review it.

---

## Cost

Cost per invoice has not been measured yet. The main pay-per-use costs are Textract (per page), Bedrock (per token) and Lambda (per millisecond); S3, DynamoDB and Athena add very little at this volume. The Slack webhook is kept in SSM Parameter Store, whose standard parameters are free, instead of Secrets Manager (about 0.40 USD per secret per month). v4 measures the cost of every document on a test set and reports it next to the accuracy.

**Cost while idle (estimate for the v4 stack, to be measured after the first deploy):**

| Resource | Idle cost per month |
|---|---|
| Lambda functions and the packs layer | 0 (billed per request and millisecond) |
| SQS queue and dead-letter queue (SSE-SQS encryption, free) | about 0.26 USD at most: the Lambda trigger keeps polling the queue (about 650,000 empty requests a month), inside the SQS free tier of 1 million requests where the account has it; 0 with the trigger turned off (`ProcessingEnabled=false`) |
| DynamoDB table (on demand, point-in-time recovery, stream) | under 0.01 USD (a few KB of records) |
| S3 buckets (documents deleted after 30 days, Parquet results) | under 0.01 USD |
| CloudWatch logs (14 days) | under 0.01 USD |
| Glue database and crawler (no schedule) | 0; each manual crawler run about 0.10–0.20 USD (10-minute minimum) |
| IAM roles, queue policy, S3 notification | 0 |

Total: under 0.30 USD a month while idle. No NAT gateway, VPC endpoint, customer-managed KMS key, database server or provisioned capacity.

---

## AWS security practices

| Layer | Practice |
|-------|----------|
| **S3** | Block Public Access on both buckets; SSE-S3 encryption; versioning on the invoice bucket |
| **IAM** | One role per Lambda with scoped permissions; Bedrock access limited to one model through the EU inference profile |
| **Secrets** | Slack webhook stored as an SSM Parameter Store SecureString, not in the code |
| **SES** | Sends only from a verified sender identity |
| **Monitoring** | Lambda logs in Amazon CloudWatch, kept for 14 days |
| **Tags** | Every billable resource tagged with `project`, `env` and `pack`, so costs can be tracked |

---

## Deployment

The infrastructure is defined in `infra/template.yaml` and deployed as one stack with AWS SAM.

#### Prerequisites
-   An AWS account and credentials for the AWS CLI
-   AWS CLI
-   AWS SAM CLI
-   Python 3.12

#### Steps
1.  **Clone the repository:**

    ```bash
    git clone https://github.com/kevindellapiazza/document-ai-blueprint.git
    cd document-ai-blueprint
    ```
2.  **Build the application:**

    ```bash
    sam build --config-env dev
    ```
    This packages the Lambda functions. The `dev` settings (stack name, region, AWS profile, tags) are in `samconfig.toml`.
3.  **Deploy the stack:**

    ```bash
    sam deploy --config-env dev
    ```
    Bucket names are built from the stack name, account and region. Email alerts and Slack are optional: to turn them on, pass `--parameter-overrides Env=dev Pack=vat_invoice_eu` followed by `AlertEmailFrom=... AlertEmailTo=...` (a verified SES identity) and/or `SlackWebhookParameterName=...` (an SSM SecureString). Repeat `Env` and `Pack`: overrides on the command line replace the ones in `samconfig.toml`.
    The VAT rates table ships with the pack (a Lambda layer), so there is nothing to upload after the deploy.

---

## Tools and technologies

-   **IaC:** AWS SAM
-   **Compute:** AWS Lambda (Python 3.12)
-   **AI / OCR:** Amazon Textract, Amazon Bedrock (Claude Haiku 4.5)
-   **Storage:** Amazon S3, Amazon DynamoDB
-   **Analytics:** AWS Glue, Amazon Athena
-   **Alerting:** Amazon SES, Slack webhooks (both optional)
-   **CI:** GitHub Actions
-   **Frontend:** Streamlit

---

## Skills demonstrated

-   **Infrastructure as Code:** a complete multi-resource application in one reusable AWS SAM template.
-   **Event-driven serverless architecture:** S3 notifications on an SQS queue with a dead-letter queue, Lambda functions and DynamoDB streams.
-   **AI integration:** Amazon Textract and Amazon Bedrock to extract structured data from PDFs, with deterministic checks on the output.
-   **Data engineering:** results stored as Parquet and cataloged with AWS Glue for SQL queries in Amazon Athena.
-   **CI:** a GitHub Actions workflow that runs linting and tests on every push.
-   **Cloud security:** one scoped IAM role per function and secrets kept out of the code.

---

## Continuous integration (CI)

**GitHub Actions** runs on every push and pull request:
-   code checks with **Ruff**;
-   tests with **Pytest**: the tests run the whole extraction Lambda with every AWS service faked (no AWS account needed) and check its results, the stored record and the request sent to the model.

---

## Configuration

Everything specific to the VAT invoice use case is in the pack folder [`packs/vat_invoice_eu/`](packs/vat_invoice_eu/): which extractor and model to use, the prompt, the fields to extract (`schema.json`), the checks (`rules.py`) and the table of allowed VAT rates per country ([`reference/allowed-vat-rates.csv`](packs/vat_invoice_eu/reference/allowed-vat-rates.csv)).

The pack ships as a Lambda layer, apart from the engine code. To change a rate, edit the CSV and deploy again: the change is reviewed in git like code, and no file has to be uploaded by hand.

---

## Changes since v3.1.0

Cost and security clean-up, before the v4 work starts:

-   **Removed the `ocrmypdf` preprocessing Lambda.** Textract already reads scanned pages, and the container image of more than 1 GB slowed every deploy and cost money in Amazon ECR. A local test with and without `ocrmypdf` on the evaluation set is planned, to decide with numbers.
-   **Automatic deletion:** uploaded documents after 30 days, logs after 14 days.
-   **Secrets:** the Slack webhook moved from Secrets Manager to SSM Parameter Store.
-   **Tags** `project`, `env` and `pack` on every billable resource.
-   **Model and region from configuration;** the Lambda can call only one model, through the EU inference profile.
-   **Python 3.12** everywhere; CI runs tests as well as linting.
-   **New code layout, same behaviour:** the engine in `src/engine/` (split into ingestion, extraction, validation, storage and notification), use-case files in `packs/vat_invoice_eu/`, the SAM template in `infra/`. Tests written before the move show the results did not change.

First v4 engine parts (tested with faked AWS services; not yet deployed or measured on real invoices):

-   **One gateway for every model call:** model names live only in `src/config/models.yaml`, behind aliases (`haiku`, `sonnet`). Calls use structured outputs, so a complete answer is JSON in the requested shape (a cut-off or refused answer is reported as an error), and every call reports its token usage.
-   **Two interchangeable extractors with the same output:** `claude_pdf` (default), where Claude reads the PDF directly, and `textract_claude`, where Amazon Textract reads the text first. The pack selects one. With `claude_pdf` there is no OCR text, so the `ocr_text` field of the stored record is empty.
-   **Default model Claude Haiku 5.5** (EU inference profile); Claude Haiku 4.5 stays available as an alias for comparison.
-   **Extraction Lambda timeout raised to 240 seconds,** to cover the model call retries.
-   **Use-case packs:** the prompt, the fields to extract, the checks and the VAT rates table moved from the engine into `packs/vat_invoice_eu/`. The pack is checked when it loads (unknown extractor, missing file, unsupported schema construct), and every model answer is validated against the pack schema before the checks run. Small fixes on the way: dashes in VAT IDs are ignored by the format check (for Swiss IDs such as `CHE-123.456.789`), the Swiss example in the prompt uses today's 8.1% rate, and `.PDF` is removed from the invoice ID in any letter case.
-   **Explainable checks:** each check declares the fields and reference tables it uses, and the pack is rejected at load if a name does not exist. Every check gives a result with its outcome (passed, failed, skipped or out of scope), the reasons and the data it used. The stored reason text and the order of the checks did not change.
-   **Evidence for every field:** the model returns, next to each value, the page and a short quote from the document, so a person can check a value without searching the PDF. The engine adds this request around the pack schema; pack authors do not write it. The stored record keeps the page and quote; the values are stored once, with the other fields.
-   **Automatic decision:** every document is `approved`, `review` or `rejected`, with criteria set in the pack (fields that need a value and evidence, checks that may reject). When in doubt, the document goes to review, never to approved. Changed on purpose: an invoice with a missing field, which v3 could pass when the math check was skipped, now goes to review; an unsupported country is out of scope (review) instead of a failed check.
-   **Record format version 2:** the DynamoDB record adds the decision, the check results, the evidence, the pack name, a version number and an expiry time; `status` (`PASS` only when approved) and `reason` stay for the alerts and the current console. The Parquet files add the decision and the check results and no longer contain the document text (after the next crawler run, `ocr_text` reads as empty for new files). Details in "Data handling".
-   **Cost of every document:** each record stores its cost in EUR and what it used: model tokens, Textract pages and Lambda time and memory. Prices come from `src/config/pricing.yaml`, with the date and source of each price (AWS Price List for Bedrock, Textract and Lambda in Frankfurt) and a fixed USD to EUR rate (ECB reference rate), so the same usage always gives the same cost. Lambda time is counted from the start of the handler to the decision (start-up and the storage calls are not included). List prices, free tiers not subtracted; S3, DynamoDB, SQS and CloudWatch are left out because each is well under 1% of the cost of a document. When the model answers but the answer is unusable, its tokens are still counted.
-   **Record format version 3, the same for every pack:** the extracted fields are stored together as JSON (`fields`), plus a few columns the pack chooses for charts (`country`, `total_amount`, `currency` for VAT invoices). The record key is `document_id` = `<batch_id>/<file name>`, so the same file uploaded in a new batch is processed again as a new document; `batch_id` and the S3 key of the file are stored too. Missing values are left empty instead of `N/A` or 0. Object keys with spaces or special characters are now decoded correctly, and a file outside `raw/` or `raw/<batch_id>/` is skipped with a warning in the log.
-   **Record format version 4, a reason code per document:** next to the reason text, each record stores one code from a fixed list, so the console and the evals can filter without reading text: empty when approved, `check_failed` when rejected, and for review the first of `extraction_failed`, `out_of_scope`, `check_failed`, `rule_skipped`, `missing_value`, `missing_evidence`. A check can now say a document is out of scope (for VAT invoices: a country without a rates table); such a document always goes to review, never to rejected, because the pack cannot judge it. Its stored reason now reads `vat_rate_allowed out of scope: ...` instead of `vat_rate_allowed skipped: ...`. The Parquet change is one added column. The Swiss reduced rates are now 2.6% and 3.8% (in force since 1 January 2024, source in the pack README); 2.5% is no longer accepted.
-   **Queue between upload and extraction:** S3 announces each upload on an SQS queue (encrypted with SQS-managed keys). The extraction Lambda takes one document per invocation, at most 3 in parallel, and reports failed messages one by one, so a failed document is retried alone; after 3 attempts it moves to a dead-letter queue kept 14 days. The queue hides a message for 24 minutes while it is processed (6 times the Lambda timeout). Throttling, service errors and timeouts from Bedrock or Textract are now retried through the queue instead of storing a failed extraction. The queue trigger can be turned off when the stack is not in use.
-   **Each document processed once per batch:** before any paid call the Lambda writes a claim to DynamoDB (state `processing`, with the SHA-256 of the file and the expiry time) with a conditional write. A second delivery of the same file in the same batch is skipped; a replaced file (different hash) runs again; a claim left by a stopped Lambda can be taken over after 5 minutes. The result replaces the claim only if the file has not been replaced meanwhile.
-   **Limits before any paid call:** files up to 4 MB (was 2 MB; Bedrock accepts requests up to 20 MB and the PDF grows by a third in base64), up to 5 pages (1 page with `textract_claude`, whose synchronous API reads one page), the first 50 documents of a batch; encrypted or unreadable PDFs are skipped. The page count uses the `pypdf` library. The file is read from S3 once.
-   **Least-privilege permissions:** the Lambda may call only the models listed in `src/config/models.yaml`, through their EU inference profiles (a test keeps the template and that file in sync), read only `raw/` and list only batch folders. Models and prices (`src/config/`) ship inside the Lambda package; the packs layer is built without Python cache files.
-   **Parquet folders per batch:** `batch_id=<batch>/<file>.parquet`; `batch_id` is read from the folder name (Athena partition) and is no longer a column inside the file. The Glue crawler groups compatible files into one table.
-   **Notifications per decision:** Slack gets one message per document, different for approved (with its cost), to check and rejected. The alert email is sent only for documents to check (with the reasons) or rejected (with the failed checks). Before, it was sent for every document that did not pass and said "validation failed" in both cases.
-   **Schema limits checked at load:** a pack whose schema has more values with alternative types or optional fields than structured outputs accept in one request (16 and 24) is rejected with the list of fields. Guide for pack authors: [`packs/README.md`](packs/README.md).

---

## License and use

This project is proprietary and published for **educational and portfolio use only**.

For full details on what you can and cannot do with this code, see [LICENSE.md](LICENSE.md).

**All rights reserved © 2026 Kevin Della Piazza**
