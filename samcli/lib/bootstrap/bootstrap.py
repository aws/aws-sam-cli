"""
Bootstrap's user's development environment by creating cloud resources required by SAM CLI
"""

import hashlib
import json
import logging
from typing import Any, Dict, Optional, Tuple

import boto3
import click
from botocore.config import Config
from botocore.exceptions import ClientError

from samcli import __version__
from samcli.cli.global_config import GlobalConfig
from samcli.commands.exceptions import AWSServiceClientError, UserException
from samcli.lib.utils.managed_cloudformation_stack import manage_stack as manage_cloudformation_stack
from samcli.yamlhelper import yaml_parse

SAM_CLI_STACK_NAME = "aws-sam-cli-managed-default"
SOURCE_BUCKET_LOGICAL_ID = "SamCliSourceBucket"
LOG = logging.getLogger(__name__)

# Fingerprints (see _template_fingerprint) of every managed stack template the AWS SAM CLI has created. Released
# versions never update the managed stack, so a stack the AWS SAM CLI created still has one of these templates.
# tests/unit/lib/bootstrap/managed_stack_templates holds each template. Keep every entry when the template changes,
# and add the new one.
SAM_CLI_MANAGED_STACK_TEMPLATES = frozenset(
    {
        "a622cc3d9326d36864e1745b58def6e581dc732b39c4a0f18e263cf2e12b68bf",  # v0.33.1 (#1526)
        "0951d06edd6fb4e8bbe59be0b47f4dacdfadf74d64dde73f91060ea4e4720c31",  # v0.33.1, bucket policy (#1573)
        "183f96b3615a354789967df9276ee635b79d2bb7f81d322d0babf6f76dbed897",  # v0.33.1, versioning (#1579)
        "ee49586f29ae18119203e0778f444478e0d4635470a6cb806101b29e2c2ec534",  # v0.42.0, all partitions (#1784)
        "a7ab7765d49230bb2bf7a4778a37a9805c0de34fb6608ea2fd71b08af7609c7d",  # v1.25.0, source account (#2999)
        # v1.30.0 (#2815) isn't here: its bucket policy ARN was invalid, so its stacks failed to create (#3240)
        "fee84f4c7ef418e75a01e1f6586399500a4319549fd9693571ce33a91b094086",  # v1.37.0, SecurityHub (#2953)
        # Pre-release Lambda Web Function builds (October 2026) added a Lambda Web Function statement to the bucket
        # policy, before Web Functions got their own code bucket (#9340)
        "3dc81a7db097c6dc809a833ba68b627be35feb0a5e8cbf84c6fe31257548d680",
    }
)


def manage_stack(profile, region):
    stack_name = SAM_CLI_STACK_NAME
    # The same client manage_cloudformation_stack uses
    cloudformation_client = boto3.client("cloudformation", config=Config(region_name=region if region else None))
    # Check an existing stack directly. manage_cloudformation_stack would reject one whose creation failed, since it
    # has no outputs, before the check could say what to do about it
    resolved = _resolve_existing_managed_bucket(cloudformation_client)
    if resolved is None:
        manage_cloudformation_stack(
            profile=None, region=region, stack_name=stack_name, template_body=_get_stack_template()
        )
        # Check the stack manage_cloudformation_stack created, or found if another process created it meanwhile
        resolved = _resolve_existing_managed_bucket(cloudformation_client)
        if resolved is None:
            raise UserException(f"Couldn't find stack {stack_name} after creating it.")
    is_sam_cli_stack, bucket_name = resolved
    if not is_sam_cli_stack:
        raise UserException(
            f"Stack {stack_name} doesn't match the managed stack the AWS SAM CLI creates, so the AWS SAM CLI won't "
            "upload artifacts to its bucket. If you didn't create or change this stack, find out who did. To deploy "
            "now, use --s3-bucket to name a bucket you own instead of --resolve-s3."
        )
    if not bucket_name:
        raise UserException(
            f"Stack {stack_name} has no managed S3 bucket, likely because creating it failed. Delete the stack, then "
            "run the command again, or use --s3-bucket to name a bucket you own instead of --resolve-s3."
        )
    # This bucket name is what we would write to a config file
    return bucket_name


def _resolve_existing_managed_bucket(cloudformation_client: Any) -> Optional[Tuple[bool, Optional[str]]]:
    """resolve_managed_bucket, or None if the managed stack doesn't exist"""
    try:
        return resolve_managed_bucket(cloudformation_client)
    except ClientError as ex:
        # resolve_managed_bucket handles a missing resource, so this is the stack
        if "does not exist" in str(ex):
            return None
        raise UserException(
            f"Couldn't check stack {SAM_CLI_STACK_NAME} before using its bucket: {ex}. The AWS SAM CLI needs the "
            "cloudformation:GetTemplate and cloudformation:DescribeStackResource permissions on it. Or use "
            "--s3-bucket to name a bucket you own instead of --resolve-s3.",
            wrapped_from=type(ex).__name__,
        ) from ex


def _template_fingerprint(template: Any) -> Optional[str]:
    """
    Fingerprint of a managed stack template, except its Metadata and Description: Metadata holds the AWS SAM CLI
    version and installation ID. Every other section counts: a macro in Transform, say, could rewrite the bucket
    before CloudFormation creates it.
    """
    if not isinstance(template, dict):
        return None
    body = {key: value for key, value in template.items() if key not in ("Metadata", "Description")}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def resolve_managed_bucket(cloudformation_client: Any) -> Tuple[bool, Optional[str]]:
    """
    Find the managed stack's bucket, checking first that the AWS SAM CLI created the stack. Return whether it did
    and, if so, the bucket, or None if the stack has none (its creation failed and was rolled back, say).

    The managed stack's name is fixed and anyone who can create stacks can add its tag, so neither proves the AWS SAM
    CLI created it. Check its template against the ones the AWS SAM CLI has created instead, and take the bucket from
    its SamCliSourceBucket resource rather than from an output it could set to any bucket. None of those templates
    has a DeletionPolicy, so nor could an existing bucket have been imported into it.
    """
    body = cloudformation_client.get_template(StackName=SAM_CLI_STACK_NAME, TemplateStage="Original")["TemplateBody"]
    try:
        template = body if isinstance(body, dict) else yaml_parse(body)
    except Exception:  # pylint: disable=broad-except
        template = None
    if _template_fingerprint(template) not in SAM_CLI_MANAGED_STACK_TEMPLATES:
        LOG.debug("Stack %s doesn't have a managed stack template", SAM_CLI_STACK_NAME)
        return False, None
    try:
        resource: Dict[str, Any] = cloudformation_client.describe_stack_resource(
            StackName=SAM_CLI_STACK_NAME, LogicalResourceId=SOURCE_BUCKET_LOGICAL_ID
        )["StackResourceDetail"]
    except ClientError as ex:
        if "does not exist" not in str(ex):
            raise
        LOG.debug("Stack %s has no %s resource", SAM_CLI_STACK_NAME, SOURCE_BUCKET_LOGICAL_ID)
        return True, None
    if resource.get("ResourceType") != "AWS::S3::Bucket":
        return False, None
    # A bucket CloudFormation deleted (in a rollback) is gone; another account could have since taken its name
    if not resource.get("PhysicalResourceId") or resource.get("ResourceStatus") == "DELETE_COMPLETE":
        return True, None
    return True, resource["PhysicalResourceId"]


def print_managed_s3_bucket_info(s3_bucket: str):
    """
    Print information about the managed S3 bucket.

    Parameters
    ----------
    s3_bucket : str
        The name of the managed S3 bucket
    """
    message = f"\n\tManaged S3 bucket: {s3_bucket}"
    click.secho(message, bold=True)
    click.echo("\tAuto resolution of buckets can be turned off by setting resolve_s3=False")
    click.echo("\tTo use a specific S3 bucket, set --s3-bucket=<bucket_name>")
    click.echo("\tAbove settings can be stored in samconfig.toml")


def get_current_account_id(profile: Optional[str] = None):
    """Returns account ID based on used AWS credentials."""
    session = boto3.Session(profile_name=profile)
    sts_client = session.client("sts")
    try:
        caller_identity = sts_client.get_caller_identity()
    except ClientError as ex:
        if ex.response["Error"]["Code"] == "InvalidClientTokenId":
            raise AWSServiceClientError("Cannot identify account due to invalid configured credentials.") from ex
        raise AWSServiceClientError("Cannot identify account based on configured credentials.") from ex
    if "Account" not in caller_identity:
        raise AWSServiceClientError("Cannot identify account based on configured credentials.")
    return caller_identity["Account"]


def _get_stack_template():
    gc = GlobalConfig()
    template = {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Transform": "AWS::Serverless-2016-10-31",
        "Description": "Managed Stack for AWS SAM CLI",
        "Metadata": {
            "SamCliInfo": {
                "version": __version__,
                "installationId": gc.installation_id if gc.installation_id else "unknown",
            }
        },
        "Resources": {
            "SamCliSourceBucket": {
                "Type": "AWS::S3::Bucket",
                "Properties": {
                    "PublicAccessBlockConfiguration": {
                        "BlockPublicPolicy": "true",
                        "BlockPublicAcls": "true",
                        "IgnorePublicAcls": "true",
                        "RestrictPublicBuckets": "true",
                    },
                    "BucketEncryption": {
                        "ServerSideEncryptionConfiguration": [
                            {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms"}}
                        ]
                    },
                    "VersioningConfiguration": {"Status": "Enabled"},
                    "Tags": [{"Key": "ManagedStackSource", "Value": "AwsSamCli"}],
                },
            },
            "SamCliSourceBucketBucketPolicy": {
                "Type": "AWS::S3::BucketPolicy",
                "Properties": {
                    "Bucket": {"Ref": "SamCliSourceBucket"},
                    "PolicyDocument": {
                        "Statement": [
                            {
                                "Action": ["s3:GetObject"],
                                "Effect": "Allow",
                                "Resource": {
                                    "Fn::Join": [
                                        "",
                                        [
                                            "arn:",
                                            {"Ref": "AWS::Partition"},
                                            ":s3:::",
                                            {"Ref": "SamCliSourceBucket"},
                                            "/*",
                                        ],
                                    ]
                                },
                                "Principal": {"Service": "serverlessrepo.amazonaws.com"},
                                "Condition": {"StringEquals": {"aws:SourceAccount": {"Ref": "AWS::AccountId"}}},
                            },
                            {
                                "Action": ["s3:*"],
                                "Effect": "Deny",
                                "Resource": [
                                    {
                                        "Fn::Join": [
                                            "",
                                            [
                                                "arn:",
                                                {"Ref": "AWS::Partition"},
                                                ":s3:::",
                                                {"Ref": "SamCliSourceBucket"},
                                            ],
                                        ]
                                    },
                                    {
                                        "Fn::Join": [
                                            "",
                                            [
                                                "arn:",
                                                {"Ref": "AWS::Partition"},
                                                ":s3:::",
                                                {"Ref": "SamCliSourceBucket"},
                                                "/*",
                                            ],
                                        ]
                                    },
                                ],
                                "Principal": "*",
                                "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                            },
                        ]
                    },
                },
            },
        },
        "Outputs": {"SourceBucket": {"Value": {"Ref": "SamCliSourceBucket"}}},
    }
    return json.dumps(template)
