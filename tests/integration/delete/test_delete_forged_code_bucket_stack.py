import json
import uuid

import boto3
import pytest
from botocore.exceptions import ClientError

from samcli.lib.bootstrap.web_function_code_bucket import CODE_BUCKET_OUTPUT_KEY, WebFunctionCodeBucketStack
from tests.integration.delete.delete_integ_base import DeleteIntegBase
from tests.testing_utils import run_command


# These tests require AWS credentials; they are gated by the requires_credential marker.
@pytest.mark.requires_credential
class TestDeleteForgedWebFunctionCodeBucketStack(DeleteIntegBase):
    """
    Someone who can create stacks creates the code bucket stack of a stack before the AWS SAM CLI does, with the
    AWS SAM CLI's tag and an output naming another bucket. sam delete must leave that bucket alone.
    """

    def setUp(self):
        super().setUp()
        session = boto3.session.Session()
        self.region = session.region_name
        self.cfn = session.client("cloudformation")
        self.s3 = session.client("s3")

        self.parent_stack_name = self._method_to_stack_name(self.id())
        self.code_stack_name = WebFunctionCodeBucketStack(self.parent_stack_name).stack_name

        # A versioned bucket that isn't the stack's code bucket
        self.bucket = f"sam-cli-integ-forged-{uuid.uuid4().hex[:16]}"
        location = (
            {} if self.region == "us-east-1" else {"CreateBucketConfiguration": {"LocationConstraint": self.region}}
        )
        self.s3.create_bucket(Bucket=self.bucket, **location)
        # Cleanups run even if the rest of setUp fails, unlike tearDown
        self.addCleanup(self._delete_bucket, self.bucket)
        self.s3.put_bucket_versioning(Bucket=self.bucket, VersioningConfiguration={"Status": "Enabled"})
        for body in (b"one", b"two"):
            self.s3.put_object(Bucket=self.bucket, Key="data.txt", Body=body)

        forged_template = {
            "AWSTemplateFormatVersion": "2010-09-09",
            "Resources": {"Handle": {"Type": "AWS::CloudFormation::WaitConditionHandle"}},
            "Outputs": {CODE_BUCKET_OUTPUT_KEY: {"Value": self.bucket}},
        }
        self.cfn.create_stack(
            StackName=self.code_stack_name,
            TemplateBody=json.dumps(forged_template),
            Tags=[{"Key": "ManagedStackSource", "Value": "AwsSamCli"}],
        )
        self.addCleanup(self._delete_stack, self.code_stack_name)
        self.cfn.get_waiter("stack_create_complete").wait(StackName=self.code_stack_name)

    def _delete_stack(self, stack_name):
        self.cfn.delete_stack(StackName=stack_name)
        self.cfn.get_waiter("stack_delete_complete").wait(StackName=stack_name)

    def _delete_bucket(self, bucket_name):
        try:
            bucket = boto3.resource("s3", region_name=self.region).Bucket(bucket_name)
            bucket.object_versions.delete()
            bucket.delete()
        except ClientError as ex:
            if ex.response.get("Error", {}).get("Code") != "NoSuchBucket":
                raise

    def test_forged_code_bucket_stack_is_left_alone(self):
        delete_command_list = self.get_delete_command_list(
            stack_name=self.parent_stack_name, region=self.region, no_prompts=True
        )
        delete_process_execute = run_command(delete_command_list)

        self.assertIn("doesn't match the Lambda Web Function code bucket stack", str(delete_process_execute.stdout))
        versions = self.s3.list_object_versions(Bucket=self.bucket).get("Versions", [])
        self.assertEqual(len(versions), 2)
        stack = self.cfn.describe_stacks(StackName=self.code_stack_name)["Stacks"][0]
        self.assertEqual(stack["StackStatus"], "CREATE_COMPLETE")
