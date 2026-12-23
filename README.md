# VCM — VAT Compliance Monitor

[![Build Status](https://github.com/kevindellapiazza/document-ai-blueprint/actions/workflows/build-test.yml/badge.svg)](https://github.com/kevindellapiazza/document-ai-blueprint/actions)
[![Infrastructure as Code](https://img.shields.io/badge/IaC-AWS%20SAM-orange.svg)](https://aws.amazon.com/serverless/sam/)

> A serverless pipeline on AWS that checks European VAT invoices as soon as they are uploaded. Amazon Textract reads the text, **Claude Haiku 4.5 on Amazon Bedrock** extracts the key fields, and plain Python code verifies them. The whole stack is defined as code with AWS SAM.

**Status:** this is the VAT Compliance Monitor as released in [v3.1.0](https://github.com/kevindellapiazza/document-ai-blueprint/releases/tag/v3.1.0). The project is evolving into the **Document AI Blueprint** (v4): a reusable engine for document checks with measured accuracy and cost per document.

---

## The business problem

- Checking supplier invoices by hand is slow and repetitive work for finance teams.
- A wrong VAT rate, an invalid VAT ID or totals that do not add up can lead to rejected filings or penalties.
- The checks are often spread across email, spreadsheets and accounting tools, so errors are easy to miss.

VCM shows how this work can be automated on AWS, while a person still handles the invoices that fail a check.

---

## What it does

- **Checks every uploaded PDF invoice (up to 2 MB) automatically:** VAT ID format, VAT rate and totals.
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

This diagram shows how invoices flow through the system from upload to validation and analytics.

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

1.  **Ingestion and preprocessing:**
    A PDF uploaded to the `raw/` prefix of the invoice bucket triggers a container-based **`preprocess-lambda`**. It uses `ocrmypdf` to deskew scanned pages and add a text layer.

2.  **Extraction and validation:**
    The new file in the `processed/` prefix triggers the **`textract-lambda`**, which runs three steps:
    * **Text extraction:** **Amazon Textract** (`DetectDocumentText`) reads the text from the document.
    * **Field extraction:** **Claude Haiku 4.5 on Amazon Bedrock** receives the text and returns seven fields: supplier VAT ID, country, currency, net total, VAT rate, VAT amount and total amount. The call goes through an EU cross-region inference profile.
    * **Deterministic checks:** Python code verifies the fields (see "AI reliability" below).

3.  **Storage and state:**
    * The result (`PASS` or `FAIL`, with the reasons) is saved to **Amazon DynamoDB**.
    * The structured data is also saved as **Parquet** in a separate analytics bucket.
    * A short status message is sent to **Slack**.

4.  **Alerting:**
    A `FAIL` result written to DynamoDB triggers the **`alert-lambda`** through a DynamoDB stream. It emails the details to the finance team with **Amazon SES**.

5.  **Analytics:**
    An **AWS Glue crawler**, run on demand, catalogs the Parquet files so they can be queried with SQL in **Amazon Athena**.

---

## Key features

1.  **Infrastructure as Code:** S3 buckets, DynamoDB table, the three Lambda functions, IAM roles and event triggers are defined in one `sam/template.yaml` file and deployed with `sam deploy`.

2.  **Preprocessing for scanned PDFs:** a container-based Lambda uses `ocrmypdf` to deskew scanned pages and add a text layer before extraction.

3.  **AI-based field extraction:** Amazon Textract plus Claude Haiku 4.5 extract VAT IDs, amounts and rates from invoices with different layouts and languages.

4.  **Analytics layer:** results are stored as Parquet and cataloged by AWS Glue, so they can be queried with standard SQL in Amazon Athena.

---

## Data handling

What happens to an invoice, step by step:

* **Region:** the stack runs in `eu-central-1` (Frankfurt). Bedrock is called through an EU cross-region inference profile. AWS documents that requests to an inference profile tied to a geography, such as the EU, [stay within that geography](https://docs.aws.amazon.com/bedrock/latest/userguide/geographic-cross-region-inference.html), so a request can be processed in another EU region.
* **Model provider:** according to the [Amazon Bedrock documentation](https://docs.aws.amazon.com/bedrock/latest/userguide/data-protection.html), model providers do not have access to customer prompts and completions.
* **Storage:** uploaded PDFs stay in S3 (in `raw/` and `processed/`) until they are deleted; automatic deletion is planned for v4. The extracted fields, the result and the first 3,000 characters of the document text are stored in DynamoDB and, as Parquet, in S3.
* **Encryption:** both S3 buckets use server-side encryption with S3-managed keys (SSE-S3, AES-256). DynamoDB encrypts data at rest by default. All calls to AWS services use TLS.
* **Leaving AWS:** the Slack message contains the invoice ID, country, status and reason. The alert email contains the invoice ID and the failure reason.
* **Network:** the Lambda functions call AWS services through their public HTTPS endpoints.

### Private networking (AWS PrivateLink): ready to add, off on purpose

PrivateLink would keep the traffic between the Lambda functions and Bedrock inside the AWS network, without public endpoints. It is a known, well-documented change, deliberately not enabled because it adds a fixed monthly cost that this project does not need yet.

What it takes:
* run the Lambda functions in private subnets of a VPC;
* add an interface VPC endpoint for `bedrock-runtime` (and for Textract and Secrets Manager, if all traffic must stay private);
* add gateway endpoints for S3 and DynamoDB (free);
* keep in mind that the Slack webhook is on the internet, so it would need a NAT gateway or would be dropped.

Cost: an interface endpoint costs 0.012 USD per hour per Availability Zone in Frankfurt, plus 0.01 USD per GB processed (AWS price list, December 2026). One endpoint in two Availability Zones is about 17.5 USD per month, even with no traffic. For a demo that sits idle most of the time, that is the main cost, so it stays off until a client needs it.

---

## AI reliability: Claude reads, code verifies

The model's output is never trusted on its own. After extraction, Python code applies three groups of checks:

1.  **VAT ID format:** the supplier's VAT ID must match the national pattern for its country (IT, DE, FR, ES, CH, BE).
2.  **Allowed VAT rate:** the rate must be in the table of allowed rates for that country ([`config/allowed-vat-rates.csv`](config/allowed-vat-rates.csv)).
3.  **Math checks** (0.05 tolerance for rounding): net × rate = VAT, net + VAT = total, total − VAT = net.

If any check fails, or if the model's answer cannot be read, the status becomes `FAIL` and the invoice goes to a person by email. Files over 2 MB or that are not PDFs are skipped and only logged. The system flags problems; it does not replace human review.

---

## Analytics-ready data lake

1.  The `textract-lambda` saves every result to S3 in **Parquet**, a columnar format.
2.  An **AWS Glue crawler** scans these files and updates the AWS Glue Data Catalog.
3.  The data can then be queried with SQL in **Amazon Athena**, without a database server.

The query below reads the results of a batch test from the data lake.

![Athena Query Results](docs/athena_test.png)

---

## Notifications

![Alerts Notification Example](docs/alert_example.png)

* **Slack (operational feed):** one message for every processed invoice, to follow throughput and errors.
* **Email via SES (alert):** sent **only** when an invoice fails a check (`status: FAIL`), so a person can review it.

---

## Cost

Cost per invoice has not been measured yet. The main pay-per-use costs are Textract (per page), Bedrock (per token) and Lambda (per millisecond); S3, DynamoDB and Athena add very little at this volume. A few small costs remain when idle: the Secrets Manager secret (about 0.40 USD per month), DynamoDB point-in-time recovery and S3 storage, including old object versions. Each Glue crawler run is billed. v4 measures the cost of every document on a test set and reports it next to the accuracy.

---

## AWS security practices

| Layer | Practice |
|-------|----------|
| **S3** | Block Public Access on both buckets; SSE-S3 encryption; versioning on the invoice bucket |
| **IAM** | One role per Lambda with scoped permissions; Bedrock access limited to one model through the EU inference profile |
| **Secrets** | Slack webhook stored in AWS Secrets Manager, not in the code |
| **SES** | Sends only from a verified sender identity |
| **Monitoring** | Lambda logs in Amazon CloudWatch |

---

## Deployment

The infrastructure is defined in `sam/template.yaml` and deployed as one stack with AWS SAM.

#### Prerequisites
-   An AWS account and credentials for the AWS CLI
-   AWS CLI
-   AWS SAM CLI
-   Docker Desktop (for the preprocessing container image)

#### Steps
1.  **Clone the repository:**

    ```bash
    git clone https://github.com/kevindellapiazza/document-ai-blueprint.git
    cd document-ai-blueprint
    ```
2.  **Build the application:**

    ```bash
    sam build -t sam/template.yaml
    ```
    This builds the container image and packages the Lambda functions.
3.  **Deploy the stack:**

    ```bash
    sam deploy --guided
    ```
    The guided deployment asks for the parameters: bucket names, alert email addresses and the name of the Slack secret.

---

## Tools and technologies

-   **IaC:** AWS SAM
-   **Compute:** AWS Lambda (Python 3.12 runtime and a container image)
-   **AI / OCR:** Amazon Textract, Amazon Bedrock (Claude Haiku 4.5)
-   **Storage:** Amazon S3, Amazon DynamoDB
-   **Analytics:** AWS Glue, Amazon Athena
-   **Alerting:** Amazon SES, Slack webhooks
-   **CI:** GitHub Actions
-   **Frontend:** Streamlit

---

## Skills demonstrated

-   **Infrastructure as Code:** a complete multi-resource application in one reusable AWS SAM template.
-   **Event-driven serverless architecture:** S3 event triggers, Lambda functions and DynamoDB streams.
-   **AI integration:** Amazon Textract and Amazon Bedrock to extract structured data from PDFs, with deterministic checks on the output.
-   **Data engineering:** results stored as Parquet and cataloged with AWS Glue for SQL queries in Amazon Athena.
-   **CI:** a GitHub Actions workflow that runs linting and tests on every push.
-   **Cloud security:** one scoped IAM role per function and secrets kept out of the code.

---

## Continuous integration (CI)

**GitHub Actions** runs on every push and pull request:
-   code checks with **Ruff**;
-   tests with **Pytest**. The current test suite is minimal; real unit tests come with v4.

---

## Configuration

The allowed VAT rates per country are in:
[`config/allowed-vat-rates.csv`](config/allowed-vat-rates.csv)

The Lambda reads this file from S3, so the rates can be changed without changing the code.

---

## License and use

This project is proprietary and published for **educational and portfolio use only**.

For full details on what you can and cannot do with this code, see [LICENSE.md](LICENSE.md).

**All rights reserved © 2026 Kevin Della Piazza**
