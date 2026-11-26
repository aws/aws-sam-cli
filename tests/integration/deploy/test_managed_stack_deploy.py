import json
import os
from unittest import skipIf

import boto3
import pytest
from botocore.exceptions import ClientError
from parameterized import parameterized

from samcli.lib.bootstrap.bootstrap import SAM_CLI_STACK_NAME
from samcli.lib.config.samconfig import DEFAULT_CONFIG_FILE_NAME
from tests.integration.deploy.deploy_integ_base import DeployIntegBase

PYTHON_VERSION = os.environ.get("PYTHON_VERSION", "0.0.0")

# These tests require AWS credentials; they are gated by the requires_credential marker.
# Limits the managed stack tests to be run on a single python version to avoid CI race conditions
IS_TARGETTED_PYTHON_VERSION = PYTHON_VERSION.startswith("3.8")

CFN_PYTHON_VERSION_SUFFIX = PYTHON_VERSION.replace(".", "-")
# Set region for managed stacks to be in a different region than the ones in deploy
DEFAULT_REGION = "us-west-2"


@pytest.mark.requires_credential
@skipIf(not IS_TARGETTED_PYTHON_VERSION, "Managed stack tests run on the targetted Python version only")
@pytest.mark.xdist_group(name="managed_stack")
class TestManagedStackDeploy(DeployIntegBase):
    def setUp(self):
        super().setUp()
        self.cfn_client = boto3.client("cloudformation", region_name=DEFAULT_REGION)
        self.s3_client = boto3.client("s3", region_name=DEFAULT_REGION)

        self._delete_managed_stack(self.cfn_client, self.s3_client, DEFAULT_REGION)
        self.assertFalse(self._does_stack_exist(self.cfn_client, SAM_CLI_STACK_NAME))

    def tearDown(self):
        super().tearDown()
        self._delete_managed_stack(self.cfn_client, self.s3_client, DEFAULT_REGION)
        self.assertFalse(self._does_stack_exist(self.cfn_client, SAM_CLI_STACK_NAME))

    @parameterized.expand(["aws-serverless-function.yaml"])
    def test_managed_stack_creation_resolve_s3(self, template_file):
        template_path = self.test_data_path.joinpath(template_file)

        stack_name = self._method_to_stack_name(self.id())
        self.stacks.append({"name": stack_name, "region": DEFAULT_REGION})

        deploy_command_list = self.get_deploy_command_list(
            template_file=template_path,
            stack_name=stack_name,
            capabilities="CAPABILITY_IAM",
            force_upload=True,
            parameter_overrides="Parameter=Clarity",
            tags="integ=true clarity=yes foo_bar=baz",
            resolve_s3=True,
            region=DEFAULT_REGION,
        )

        deploy_process_execute = self.run_command(deploy_command_list)
        self.assertEqual(deploy_process_execute.process.returncode, 0)
        self._managed_stack_sanity_check(self.cfn_client, self.s3_client, DEFAULT_REGION)

    @parameterized.expand(["aws-serverless-function.yaml"])
    def test_managed_stack_creation_guided(self, template_file):
        template_path = self.test_data_path.joinpath(template_file)

        stack_name = self._method_to_stack_name(self.id())
        self.stacks.append({"name": stack_name, "region": DEFAULT_REGION})

        # Package and Deploy in one go without confirming change set.
        deploy_command_list = self.get_deploy_command_list(
            template_file=template_path, region=DEFAULT_REGION, guided=True
        )

        deploy_process_execute = self.run_command_with_input(
            deploy_command_list, "{}\n\n\n\n\n\n\n\n\n".format(stack_name).encode()
        )

        # Deploy should succeed with a managed stack
        self.assertEqual(deploy_process_execute.process.returncode, 0)
        self.stacks.append({"name": SAM_CLI_STACK_NAME, "region": DEFAULT_REGION})
        # Remove samconfig.toml
        os.remove(self.test_data_path.joinpath(DEFAULT_CONFIG_FILE_NAME))
        self._managed_stack_sanity_check(self.cfn_client, self.s3_client, DEFAULT_REGION)

    @parameterized.expand(["aws-serverless-function.yaml"])
    def test_forged_managed_stack_is_not_used(self, template_file):
        # Someone who can create stacks creates the managed stack before the AWS SAM CLI does, with the AWS SAM CLI's
        # tag and an output naming another bucket. sam deploy --resolve-s3 must not upload to that bucket.
        forged_bucket = "sam-cli-integ-forged-managed-bucket-does-not-exist"
        forged_template = {
            "AWSTemplateFormatVersion": "2010-09-09",
            "Resources": {"Handle": {"Type": "AWS::CloudFormation::WaitConditionHandle"}},
            "Outputs": {"SourceBucket": {"Value": forged_bucket}},
        }
        self.cfn_client.create_stack(
            StackName=SAM_CLI_STACK_NAME,
            TemplateBody=json.dumps(forged_template),
            Tags=[{"Key": "ManagedStackSource", "Value": "AwsSamCli"}],
        )
        self.cfn_client.get_waiter("stack_create_complete").wait(StackName=SAM_CLI_STACK_NAME)

        stack_name = self._method_to_stack_name(self.id())
        self.stacks.append({"name": stack_name, "region": DEFAULT_REGION})
        deploy_command_list = self.get_deploy_command_list(
            template_file=self.test_data_path.joinpath(template_file),
            stack_name=stack_name,
            capabilities="CAPABILITY_IAM",
            parameter_overrides="Parameter=Clarity",
            resolve_s3=True,
            region=DEFAULT_REGION,
        )
        deploy_process_execute = self.run_command(deploy_command_list)

        self.assertNotEqual(deploy_process_execute.process.returncode, 0)
        self.assertIn("doesn't match the managed stack", str(deploy_process_execute.stderr))
        self.assertNotIn(forged_bucket, str(deploy_process_execute.stdout))
        self.assertFalse(self._does_stack_exist(self.cfn_client, stack_name))

    def _delete_managed_stack(self, cfn_client, s3_client, region, wait=True):
        if not self._does_stack_exist(cfn_client, SAM_CLI_STACK_NAME):
            return

        stack = boto3.resource("cloudformation", region_name=region).Stack(SAM_CLI_STACK_NAME)
        resources = stack.resource_summaries.all()
        s3_bucket_name = None
        for resource in resources:
            if resource.resource_type == "AWS::S3::Bucket":
                s3_bucket_name = resource.physical_resource_id

        if s3_bucket_name:
            s3 = boto3.resource("s3", region_name=region)
            bucket = s3.Bucket(s3_bucket_name)
            bucket.object_versions.delete()
            s3_client.delete_bucket(Bucket=s3_bucket_name)
        cfn_client.delete_stack(StackName=SAM_CLI_STACK_NAME)

        if wait:
            waiter = cfn_client.get_waiter("stack_delete_complete")
            waiter_config = {"Delay": 15, "MaxAttempts": 120}
            waiter.wait(StackName=SAM_CLI_STACK_NAME, WaiterConfig=waiter_config)

    def _managed_stack_sanity_check(self, cfn_client, s3_client, region):
        if not self._does_stack_exist(cfn_client, SAM_CLI_STACK_NAME):
            raise ManagedStackError("Managed stack does not exist")

        stack = boto3.resource("cloudformation", region_name=region).Stack(SAM_CLI_STACK_NAME)

        if stack.stack_status not in ["CREATE_COMPLETE", "UPDATE_COMPLETE"]:
            raise ManagedStackError("Managed stack status is not in CREATE_COMPLETE or UPDATE_COMPLETE")

        s3_bucket_name = None
        resources = stack.resource_summaries.all()
        for resource in resources:
            if resource.resource_type == "AWS::S3::Bucket":
                s3_bucket_name = resource.physical_resource_id

        if not s3_bucket_name:
            raise ManagedStackError("Managed stack does not have S3 bucket")

        s3 = boto3.resource("s3", region_name=region)
        if s3.Bucket(s3_bucket_name) not in s3.buckets.all():
            raise ManagedStackError("Managed stack S3 bucket does not exist")

    def _does_stack_exist(self, cfn_client, stack_name):
        try:
            cfn_client.describe_stacks(StackName=stack_name)
            return True
        except ClientError as e:
            error_message = e.response.get("Error", {}).get("Message")
            if error_message == f"Stack with id {stack_name} does not exist":
                return False
            raise e


class ManagedStackError(Exception):
    pass
