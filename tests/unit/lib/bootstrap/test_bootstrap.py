import hashlib
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError
from parameterized import parameterized

from samcli.commands.exceptions import AWSServiceClientError, UserException
from samcli.lib.bootstrap.bootstrap import (
    SAM_CLI_MANAGED_STACK_TEMPLATES,
    SAM_CLI_STACK_NAME,
    _get_stack_template,
    get_current_account_id,
    manage_stack,
    resolve_managed_bucket,
)
from samcli.yamlhelper import yaml_parse

# Every managed stack template the AWS SAM CLI has created, named by the release that introduced it and its PR
MANAGED_STACK_TEMPLATES_DIR = Path(__file__).parent / "managed_stack_templates"

STACK_DOES_NOT_EXIST = ClientError(
    {"Error": {"Code": "ValidationError", "Message": f"Stack with id {SAM_CLI_STACK_NAME} does not exist"}},
    "GetTemplate",
)

# A stack someone else created under the managed stack's name, naming another bucket in its outputs
SPOOFED_TEMPLATE = {
    "AWSTemplateFormatVersion": "2010-09-09",
    "Resources": {"Handle": {"Type": "AWS::CloudFormation::WaitConditionHandle"}},
    "Outputs": {"SourceBucket": {"Value": "attacker-bucket"}},
}


def _managed_stack(cfn, template=None, bucket="managed-bucket", resource_type="AWS::S3::Bucket", status=None):
    """Make cfn describe a managed stack, by default the one the AWS SAM CLI creates now"""
    cfn.get_template.return_value = {
        "TemplateBody": template if template is not None else json.loads(_get_stack_template())
    }
    cfn.describe_stack_resource.return_value = {
        "StackResourceDetail": {
            "ResourceType": resource_type,
            "PhysicalResourceId": bucket,
            "ResourceStatus": status or "CREATE_COMPLETE",
        }
    }
    return cfn


@patch("samcli.lib.bootstrap.bootstrap.boto3")
@patch("samcli.lib.bootstrap.bootstrap.manage_cloudformation_stack")
class TestBootstrapManagedStack(TestCase):
    def test_existing_stack_returns_the_bucket_resource_not_the_output(self, manage_cfn_stack_mock, boto3_mock):
        cfn = _managed_stack(boto3_mock.client.return_value, bucket="managed-bucket")
        self.assertEqual(manage_stack("testProfile", "fakeRegion"), "managed-bucket")
        manage_cfn_stack_mock.assert_not_called()
        cfn.get_template.assert_called_once_with(StackName=SAM_CLI_STACK_NAME, TemplateStage="Original")
        cfn.describe_stack_resource.assert_called_once_with(
            StackName=SAM_CLI_STACK_NAME, LogicalResourceId="SamCliSourceBucket"
        )

    def test_missing_stack_is_created_then_checked(self, manage_cfn_stack_mock, boto3_mock):
        cfn = _managed_stack(boto3_mock.client.return_value, bucket="managed-bucket")
        template = cfn.get_template.return_value
        cfn.get_template.side_effect = [STACK_DOES_NOT_EXIST, template]
        self.assertEqual(manage_stack("testProfile", "fakeRegion"), "managed-bucket")
        self.assertEqual(manage_cfn_stack_mock.call_args.kwargs["stack_name"], SAM_CLI_STACK_NAME)
        self.assertEqual(cfn.get_template.call_count, 2)

    def test_stack_missing_after_creating_it_raises(self, manage_cfn_stack_mock, boto3_mock):
        boto3_mock.client.return_value.get_template.side_effect = STACK_DOES_NOT_EXIST
        with self.assertRaisesRegex(UserException, "after creating it"):
            manage_stack("testProfile", "fakeRegion")

    def test_spoofed_managed_stack_raises(self, manage_cfn_stack_mock, boto3_mock):
        cfn = _managed_stack(boto3_mock.client.return_value, template=SPOOFED_TEMPLATE)
        with self.assertRaisesRegex(UserException, "doesn't match the managed stack"):
            manage_stack("testProfile", "fakeRegion")
        cfn.describe_stack_resource.assert_not_called()

    def test_missing_permissions_raise_a_user_error(self, manage_cfn_stack_mock, boto3_mock):
        # Roles that used --resolve-s3 before may lack the permissions the check needs
        cfn = boto3_mock.client.return_value
        cfn.get_template.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "not authorized to perform: cloudformation:GetTemplate"}},
            "GetTemplate",
        )
        with self.assertRaisesRegex(
            UserException, "cloudformation:GetTemplate and cloudformation:DescribeStackResource"
        ):
            manage_stack("testProfile", "fakeRegion")

    def test_failed_managed_stack_raises(self, manage_cfn_stack_mock, boto3_mock):
        # manage_cloudformation_stack rejects a stack without outputs, like one whose creation rolled back, before the
        # check could explain it, so it must not run for an existing stack
        manage_cfn_stack_mock.side_effect = UserException("missing Tags and/or Outputs")
        _managed_stack(boto3_mock.client.return_value, status="DELETE_COMPLETE")
        with self.assertRaisesRegex(UserException, "has no managed S3 bucket"):
            manage_stack("testProfile", "fakeRegion")
        manage_cfn_stack_mock.assert_not_called()


class TestManagedStackTemplates(TestCase):
    @staticmethod
    def _fingerprint(template):
        body = {key: value for key, value in template.items() if key not in ("Metadata", "Description")}
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()

    def test_current_template_is_accepted(self):
        # If this fails, the managed stack template changed: add its fingerprint, keeping the earlier ones, and add
        # the template to managed_stack_templates
        self.assertIn(self._fingerprint(json.loads(_get_stack_template())), SAM_CLI_MANAGED_STACK_TEMPLATES)

    def test_every_accepted_template_is_kept(self):
        fingerprints = {
            self._fingerprint(yaml_parse(path.read_text())) for path in MANAGED_STACK_TEMPLATES_DIR.iterdir()
        }
        self.assertEqual(fingerprints, set(SAM_CLI_MANAGED_STACK_TEMPLATES))

    @parameterized.expand([(path.name,) for path in sorted(MANAGED_STACK_TEMPLATES_DIR.iterdir())])
    def test_stacks_created_by_earlier_versions_are_accepted(self, file_name):
        # The template as CloudFormation returns it: a string for YAML, already parsed for JSON
        body = (MANAGED_STACK_TEMPLATES_DIR / file_name).read_text()
        template = json.loads(body) if file_name.endswith(".json") else body
        self.assertEqual(
            resolve_managed_bucket(_managed_stack(MagicMock(), template=template)), (True, "managed-bucket")
        )


class TestResolveManagedBucket(TestCase):
    def test_current_managed_stack(self):
        self.assertEqual(resolve_managed_bucket(_managed_stack(MagicMock())), (True, "managed-bucket"))

    def test_spoofed_template(self):
        self.assertEqual(resolve_managed_bucket(_managed_stack(MagicMock(), template=SPOOFED_TEMPLATE)), (False, None))

    def test_template_metadata_and_description_are_ignored(self):
        # Metadata holds the AWS SAM CLI version and installation ID that created the stack
        template = json.loads(_get_stack_template())
        template["Metadata"] = {"SamCliInfo": {"version": "1.0.0", "installationId": "other"}}
        template["Description"] = "other"
        self.assertEqual(
            resolve_managed_bucket(_managed_stack(MagicMock(), template=template)), (True, "managed-bucket")
        )

    @parameterized.expand(
        [
            # Copies every object to another bucket
            ("replication", ["Resources", "SamCliSourceBucket", "Properties", "ReplicationConfiguration"], {}),
            ("public acl", ["Resources", "SamCliSourceBucket", "Properties", "AccessControl"], "PublicRead"),
            # Lets an existing bucket be imported into the stack
            ("deletion policy", ["Resources", "SamCliSourceBucket", "DeletionPolicy"], "Retain"),
            (
                "bucket policy",
                ["Resources", "SamCliSourceBucketBucketPolicy", "Properties", "PolicyDocument", "Statement"],
                [{"Effect": "Allow", "Principal": "*", "Action": "s3:GetObject", "Resource": "*"}],
            ),
            ("other resource", ["Resources", "Extra"], {"Type": "AWS::SNS::Topic"}),
            ("output", ["Outputs", "SourceBucket", "Value"], "attacker-bucket"),
            # A macro could rewrite the bucket before CloudFormation creates it
            ("macro", ["Transform"], ["SomeMacro", "AWS::Serverless-2016-10-31"]),
            ("no transform", ["Transform"], None),
            ("globals", ["Globals"], {"Function": {"Timeout": 3}}),
            ("mappings", ["Mappings"], {"M": {"K": {"V": "x"}}}),
            ("conditions", ["Conditions"], {"C": {"Fn::Equals": ["a", "a"]}}),
            ("parameters", ["Parameters"], {"P": {"Type": "String"}}),
            ("format version", ["AWSTemplateFormatVersion"], "2099-01-01"),
        ]
    )
    def test_changed_template(self, _, path, value):
        template = json.loads(_get_stack_template())
        parent = template
        for key in path[:-1]:
            parent = parent[key]
        parent[path[-1]] = value
        self.assertEqual(resolve_managed_bucket(_managed_stack(MagicMock(), template=template)), (False, None))

    def test_unparsable_template(self):
        self.assertEqual(resolve_managed_bucket(_managed_stack(MagicMock(), template="{: [")), (False, None))

    def test_resource_is_not_a_bucket(self):
        cfn = _managed_stack(MagicMock(), resource_type="AWS::CloudFormation::WaitConditionHandle")
        self.assertEqual(resolve_managed_bucket(cfn), (False, None))

    @parameterized.expand([("not created", "", None), ("deleted in a rollback", "managed-bucket", "DELETE_COMPLETE")])
    def test_no_bucket(self, _, bucket, status):
        cfn = _managed_stack(MagicMock(), bucket=bucket, status=status)
        self.assertEqual(resolve_managed_bucket(cfn), (True, None))

    def test_no_bucket_resource(self):
        cfn = _managed_stack(MagicMock())
        cfn.describe_stack_resource.side_effect = ClientError(
            {"Error": {"Code": "ValidationError", "Message": "Resource SamCliSourceBucket does not exist for stack"}},
            "DescribeStackResource",
        )
        self.assertEqual(resolve_managed_bucket(cfn), (True, None))

    def test_errors_are_raised(self):
        cfn = MagicMock()
        cfn.get_template.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "GetTemplate")
        with self.assertRaises(ClientError):
            resolve_managed_bucket(cfn)
        cfn = _managed_stack(MagicMock())
        cfn.describe_stack_resource.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied"}}, "DescribeStackResource"
        )
        with self.assertRaises(ClientError):
            resolve_managed_bucket(cfn)


class TestGetCurrentAccountId(TestCase):
    @patch("samcli.lib.bootstrap.bootstrap.boto3")
    def test_get_current_account_id(self, boto3_mock):
        session_mock = boto3_mock.Session.return_value = MagicMock()
        sts_mock = MagicMock()
        sts_mock.get_caller_identity.return_value = {"Account": 1234567890}
        session_mock.client.return_value = sts_mock
        account_id = get_current_account_id()
        self.assertEqual(account_id, 1234567890)

    @patch("samcli.lib.bootstrap.bootstrap.boto3")
    def test_get_current_account_id_missing_id(self, boto3_mock):
        session_mock = boto3_mock.Session.return_value = MagicMock()
        sts_mock = MagicMock()
        sts_mock.get_caller_identity.return_value = {}
        session_mock.client.return_value = sts_mock
        with self.assertRaises(AWSServiceClientError):
            get_current_account_id()
