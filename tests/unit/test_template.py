"""The SAM template: queue settings, model permissions in sync with
src/config/models.yaml, where config and packs land in the Lambda, and no
resource that costs money while idle."""

import json
import re

import pytest
import yaml

from conftest import REPO_ROOT

TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"
MODELS_PATH = REPO_ROOT / "src" / "config" / "models.yaml"

# Resource types with an hourly cost or outside the pay-per-use rule of this project.
FORBIDDEN_TYPE_PREFIXES = (
    "AWS::EC2::",
    "AWS::RDS::",
    "AWS::OpenSearchService::",
    "AWS::Elasticsearch::",
    "AWS::KMS::",
    "AWS::ECS::",
    "AWS::EKS::",
    "AWS::ElastiCache::",
    "AWS::Redshift::",
    "AWS::Bedrock::ProvisionedModelThroughput",
)


class _CfnLoader(yaml.SafeLoader):
    """Reads CloudFormation short tags (!Ref, !Sub, ...) as plain values."""


def _any_tag(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


_CfnLoader.add_multi_constructor("!", _any_tag)


@pytest.fixture(scope="module")
def template():
    return yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnLoader)


@pytest.fixture(scope="module")
def resources(template):
    return template["Resources"]


def worker(resources):
    return resources["VcmTextractLambda"]["Properties"]


def queue_trigger(resources):
    return worker(resources)["Events"]["UploadQueueTrigger"]["Properties"]


def test_visibility_timeout_is_six_times_the_lambda_timeout(resources):
    timeout = worker(resources)["Timeout"]
    assert timeout == 240
    assert resources["UploadQueue"]["Properties"]["VisibilityTimeout"] == 6 * timeout


def test_failed_messages_go_to_the_dead_letter_queue_after_three_receives(resources):
    redrive = resources["UploadQueue"]["Properties"]["RedrivePolicy"]
    assert redrive["maxReceiveCount"] == 3
    assert redrive["deadLetterTargetArn"] == "UploadDeadLetterQueue.Arn"


@pytest.mark.parametrize("name", ["UploadQueue", "UploadDeadLetterQueue"])
def test_queues_use_free_sqs_managed_encryption(resources, name):
    props = resources[name]["Properties"]
    assert props["SqsManagedSseEnabled"] is True
    assert "KmsMasterKeyId" not in props


def test_queue_trigger_runs_one_document_at_a_time_with_at_most_three_in_parallel(resources):
    trigger = queue_trigger(resources)
    assert trigger["BatchSize"] == 1
    assert trigger["ScalingConfig"] == {"MaximumConcurrency": 3}
    assert trigger["FunctionResponseTypes"] == ["ReportBatchItemFailures"]
    assert trigger["Enabled"] == ["IsProcessingEnabled", True, False]


def test_uploads_reach_the_queue_from_raw_pdf_files_only(resources):
    [notification] = resources["InvoiceBucket"]["Properties"]["NotificationConfiguration"][
        "QueueConfigurations"]
    assert notification["Queue"] == "UploadQueue.Arn"
    assert notification["Filter"]["S3Key"]["Rules"] == [
        {"Name": "prefix", "Value": "raw/"}, {"Name": "suffix", "Value": ".pdf"},
    ]
    # Only the invoice bucket of this account may send.
    allow = resources["UploadQueuePolicy"]["Properties"]["PolicyDocument"]["Statement"][0]
    assert allow["Principal"] == {"Service": "s3.amazonaws.com"}
    assert "aws:SourceAccount" in allow["Condition"]["StringEquals"]


def _bedrock_statements(resources):
    statements = []
    for policy in worker(resources)["Policies"]:
        for statement in policy.get("Statement", []) if isinstance(policy, dict) else []:
            if statement.get("Action") == "bedrock:InvokeModel":
                statements.append(statement)
    return statements


def test_bedrock_permissions_match_the_models_of_models_yaml(resources):
    models = yaml.safe_load(MODELS_PATH.read_text(encoding="utf-8"))
    expected = {alias["model_id"] for alias in models["aliases"].values()}
    profiles, foundation_models = _bedrock_statements(resources)

    profile_ids = {re.sub(r"^.*inference-profile/\$\{BedrockInferenceProfilePrefix\}\.", "", r)
                   for r in profiles["Resource"]}
    model_ids = {r.split("foundation-model/")[1] for r in foundation_models["Resource"]}
    assert profile_ids == expected
    assert model_ids == expected
    # Foundation models only through an inference profile of this account.
    assert "bedrock:InferenceProfileArn" in foundation_models["Condition"]["StringLike"]


def test_config_ships_in_the_lambda_package(resources):
    props = worker(resources)
    assert props["CodeUri"] == "../src/"
    assert props["Environment"]["Variables"]["ENGINE_CONFIG_DIR"] == "/var/task/config"
    assert (REPO_ROOT / "src" / "config" / "models.yaml").is_file()
    assert (REPO_ROOT / "src" / "config" / "pricing.yaml").is_file()


def test_packs_layer_is_built_by_sam_without_python_caches(resources):
    """The python build leaves out __pycache__ and *.pyc and puts the content
    under python/, extracted to /opt/python."""
    assert resources["PacksLayer"]["Metadata"]["BuildMethod"] == "python3.12"
    assert worker(resources)["Environment"]["Variables"]["PACKS_DIR"] == "/opt/python"


def test_limits_reach_the_worker(template, resources):
    variables = worker(resources)["Environment"]["Variables"]
    assert variables["MAX_FILE_SIZE_MB"] == "MaxFileSizeMB"
    assert variables["MAX_PAGES"] == "MaxPages"
    assert variables["MAX_DOCUMENTS_PER_BATCH"] == "MaxDocumentsPerBatch"
    size = template["Parameters"]["MaxFileSizeMB"]
    # 4 MB, below the Bedrock request limit (20 MB, base64 adds about a third)
    # and the synchronous Textract limit (10 MB).
    assert size["Default"] == 4 and size["MaxValue"] <= 10


def test_crawler_makes_one_table_with_a_batch_partition(resources):
    props = resources["VcmDataCrawler"]["Properties"]
    config = json.loads(props["Configuration"])
    assert config["Grouping"]["TableGroupingPolicy"] == "CombineCompatibleSchemas"
    assert "Schedule" not in props  # run on demand only


def test_alert_filters_match_the_result_stored_over_the_claim(resources):
    filters = resources["VcmAlertLambda"]["Properties"]["Events"]["DecisionAlertTrigger"][
        "Properties"]["FilterCriteria"]["Filters"]
    patterns = [json.loads(f["Pattern"]) for f in filters]
    assert patterns[0] == {
        "eventName": ["MODIFY"],
        "dynamodb": {
            "OldImage": {"state": {"S": ["processing"]}},
            "NewImage": {"decision": {"S": ["review", "rejected"]}},
        },
    }
    assert patterns[1]["eventName"] == ["INSERT"]
    assert all("REMOVE" not in p["eventName"] for p in patterns)


def test_no_resource_with_an_idle_cost(resources):
    for name, resource in resources.items():
        assert not resource["Type"].startswith(FORBIDDEN_TYPE_PREFIXES), name
        props = resource.get("Properties") or {}
        assert "ProvisionedConcurrencyConfig" not in props, name
        assert "VpcConfig" not in props, name  # a VPC would need NAT or endpoints
