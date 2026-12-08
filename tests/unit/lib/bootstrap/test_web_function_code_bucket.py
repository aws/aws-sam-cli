import hashlib
import json
from unittest import TestCase
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

from samcli.commands.exceptions import UserException
from samcli.lib.bootstrap.web_function_code_bucket import (
    CODE_BUCKET_DELETED,
    CODE_BUCKET_NOT_FOUND,
    CODE_BUCKET_OUTPUT_KEY,
    CODE_BUCKET_PROTECTED,
    WebFunctionCodeBucketStack,
    delete_web_function_code_bucket,
    get_code_bucket_template,
    keep_web_function_code_bucket,
    manage_web_function_code_bucket,
    resolve_code_bucket,
    retained_web_functions,
)
from samcli.lib.utils.managed_cloudformation_stack import StackOutput


def _code_stack_resources(
    cfn, parent="my-app", bucket="bkt", template=None, resource_type="AWS::S3::Bucket", status="CREATE_COMPLETE"
):
    """Make cfn describe a code bucket stack, by default the one the AWS SAM CLI creates for parent"""
    cfn.get_template.return_value = {
        "TemplateBody": template if template is not None else json.loads(get_code_bucket_template(parent))
    }
    cfn.describe_stack_resource.return_value = {
        "StackResourceDetail": {"ResourceType": resource_type, "PhysicalResourceId": bucket, "ResourceStatus": status}
    }
    return cfn


# A stack someone else created under the code bucket stack's name, naming another bucket in its outputs
SPOOFED_TEMPLATE = {
    "AWSTemplateFormatVersion": "2010-09-09",
    "Resources": {"Handle": {"Type": "AWS::CloudFormation::WaitConditionHandle"}},
    "Outputs": {CODE_BUCKET_OUTPUT_KEY: {"Value": "protected-production-backups"}},
}


class TestWebFunctionCodeBucketStack(TestCase):
    def test_stack_name_is_unique_and_within_the_limit(self):
        long_name = "a" * 128
        self.assertLessEqual(len(WebFunctionCodeBucketStack(long_name).stack_name), 128)
        self.assertNotEqual(
            WebFunctionCodeBucketStack("a" * 100 + "x").stack_name,
            WebFunctionCodeBucketStack("a" * 100 + "y").stack_name,
        )
        self.assertTrue(WebFunctionCodeBucketStack("my-app").stack_name.startswith("my-app-"))

    def test_template_is_unchanged(self):
        # resolve_code_bucket rejects code bucket stacks whose template isn't exactly the current one, so changing
        # the template would make the AWS SAM CLI treat every existing code bucket stack as not its own. If you change
        # it, also accept stacks with the earlier template (or update them to the new one), then update this hash.
        template = json.loads(get_code_bucket_template("my-app"))
        digest = hashlib.sha256(json.dumps(template, sort_keys=True).encode()).hexdigest()
        self.assertEqual(
            digest,
            "9786e1dc9e35b8a43f78cc2cda920134f6635e022af4a1ba111c395e23ed2064",
            "The code bucket stack template changed: existing code bucket stacks would no longer be verified",
        )

    def test_template_bucket_meets_web_function_requirements(self):
        template = json.loads(get_code_bucket_template("my-app"))
        self.assertEqual(
            template["Outputs"][CODE_BUCKET_OUTPUT_KEY]["Export"],
            {"Name": WebFunctionCodeBucketStack("my-app").export_name},
        )
        resources = template["Resources"]
        bucket = resources["CodeBucket"]["Properties"]
        self.assertEqual(bucket["VersioningConfiguration"], {"Status": "Enabled"})
        encryption = bucket["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]
        self.assertEqual(encryption["ServerSideEncryptionByDefault"]["SSEAlgorithm"], "AES256")
        self.assertIn({"Key": "ManagedStackSource", "Value": "AwsSamCli"}, bucket["Tags"])

        statements = resources["CodeBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]
        allow = next(s for s in statements if s["Effect"] == "Allow")
        self.assertEqual(allow["Principal"], {"Service": "lambda.amazonaws.com"})
        self.assertEqual(allow["Action"], ["s3:GetObject", "s3:GetObjectVersion"])
        self.assertEqual(allow["Condition"]["StringEquals"], {"aws:SourceAccount": {"Ref": "AWS::AccountId"}})
        self.assertIn("web-function/*/revision/*", allow["Condition"]["ArnLike"]["aws:SourceArn"]["Fn::Sub"])


@patch("samcli.lib.bootstrap.web_function_code_bucket.boto3")
@patch("samcli.lib.bootstrap.web_function_code_bucket.manage_stack")
@patch("samcli.lib.bootstrap.web_function_code_bucket.click")
class TestManageWebFunctionCodeBucket(TestCase):
    def test_missing_stack_is_created_then_checked(self, click_mock, manage_stack_mock, boto3_mock):
        cfn = _code_stack_resources(boto3_mock.Session.return_value.client.return_value)
        template = cfn.get_template.return_value
        cfn.get_template.side_effect = [
            ClientError({"Error": {"Code": "ValidationError", "Message": "Stack does not exist"}}, "GetTemplate"),
            template,
        ]
        manage_stack_mock.return_value = StackOutput([{"OutputKey": CODE_BUCKET_OUTPUT_KEY, "OutputValue": "bkt"}])
        self.assertEqual(
            manage_web_function_code_bucket("my-app", "us-east-1", "profile"),
            ("bkt", WebFunctionCodeBucketStack("my-app").export_name),
        )
        kwargs = manage_stack_mock.call_args.kwargs
        self.assertEqual(kwargs["stack_name"], WebFunctionCodeBucketStack("my-app").stack_name)
        self.assertEqual(kwargs["region"], "us-east-1")
        self.assertEqual(kwargs["profile"], "profile")
        boto3_mock.Session.assert_called_once_with(profile_name="profile", region_name="us-east-1")
        cfn.describe_stack_resource.assert_called_once_with(
            StackName=WebFunctionCodeBucketStack("my-app").stack_name, LogicalResourceId="CodeBucket"
        )

    def test_existing_stack_uses_the_bucket_resource_not_the_output(self, click_mock, manage_stack_mock, boto3_mock):
        _code_stack_resources(boto3_mock.client.return_value, bucket="real-code-bucket")
        bucket, _ = manage_web_function_code_bucket("my-app", "us-east-1", None)
        self.assertEqual(bucket, "real-code-bucket")
        manage_stack_mock.assert_not_called()
        # No profile: the default session, which has SAM CLI's credential cache
        boto3_mock.Session.assert_not_called()
        self.assertEqual(boto3_mock.client.call_args.args, ("cloudformation",))

    def test_failed_code_bucket_stack_raises(self, click_mock, manage_stack_mock, boto3_mock):
        # manage_stack rejects a stack without outputs, like one whose creation rolled back, before the check could
        # explain it, so it must not run for an existing stack
        manage_stack_mock.side_effect = UserException("missing Tags and/or Outputs")
        _code_stack_resources(boto3_mock.client.return_value, status="DELETE_COMPLETE")
        with self.assertRaisesRegex(UserException, "has no Lambda Web Function code bucket"):
            manage_web_function_code_bucket("my-app", "us-east-1", None)
        manage_stack_mock.assert_not_called()

    def test_errors_are_user_errors(self, click_mock, manage_stack_mock, boto3_mock):
        cfn = boto3_mock.client.return_value
        cfn.get_template.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "GetTemplate")
        with self.assertRaisesRegex(UserException, "cloudformation:GetTemplate"):
            manage_web_function_code_bucket("my-app", "us-east-1", None)
        _code_stack_resources(cfn, template=SPOOFED_TEMPLATE)
        cfn.get_template.side_effect = None
        with self.assertRaisesRegex(UserException, "doesn't match"):
            manage_web_function_code_bucket("my-app", "us-east-1", None)

    def test_spoofed_code_bucket_stack_raises(self, click_mock, manage_stack_mock, boto3_mock):
        click_mock.ClickException = Exception
        cfn = _code_stack_resources(boto3_mock.client.return_value, template=SPOOFED_TEMPLATE)
        manage_stack_mock.return_value = StackOutput(
            [{"OutputKey": CODE_BUCKET_OUTPUT_KEY, "OutputValue": "attacker-capture"}]
        )
        with self.assertRaisesRegex(Exception, "doesn't match"):
            manage_web_function_code_bucket("my-app", "us-east-1", None)
        cfn.describe_stack_resource.assert_not_called()


class TestResolveCodeBucket(TestCase):
    def test_sam_cli_code_bucket_stack(self):
        self.assertEqual(resolve_code_bucket("my-app", _code_stack_resources(MagicMock())), (True, "bkt"))

    def test_yaml_or_json_string_template(self):
        cfn = _code_stack_resources(MagicMock(), template=get_code_bucket_template("my-app"))
        self.assertEqual(resolve_code_bucket("my-app", cfn), (True, "bkt"))

    def test_spoofed_template(self):
        self.assertEqual(
            resolve_code_bucket("my-app", _code_stack_resources(MagicMock(), template=SPOOFED_TEMPLATE)), (False, None)
        )

    def test_template_for_another_stack(self):
        cfn = _code_stack_resources(MagicMock(), parent="other-app")
        self.assertEqual(resolve_code_bucket("my-app", cfn), (False, None))

    def test_macro_in_transform(self):
        # A macro could rewrite the bucket before CloudFormation creates it
        template = json.loads(get_code_bucket_template("my-app"))
        template["Transform"] = ["SomeMacro"]
        self.assertEqual(
            resolve_code_bucket("my-app", _code_stack_resources(MagicMock(), template=template)), (False, None)
        )

    def test_modified_template(self):
        template = json.loads(get_code_bucket_template("my-app"))
        template["Resources"]["CodeBucket"]["DeletionPolicy"] = "Retain"
        self.assertEqual(
            resolve_code_bucket("my-app", _code_stack_resources(MagicMock(), template=template)), (False, None)
        )

    def test_unparsable_template(self):
        self.assertEqual(
            resolve_code_bucket("my-app", _code_stack_resources(MagicMock(), template="{: [")), (False, None)
        )

    def test_resource_is_not_a_bucket(self):
        cfn = _code_stack_resources(MagicMock(), resource_type="AWS::CloudFormation::WaitConditionHandle")
        self.assertEqual(resolve_code_bucket("my-app", cfn), (False, None))

    def test_bucket_not_created(self):
        self.assertEqual(resolve_code_bucket("my-app", _code_stack_resources(MagicMock(), bucket="")), (True, None))

    def test_bucket_deleted_in_a_rollback(self):
        # What CloudFormation reports when creating the stack fails and rolls back
        cfn = _code_stack_resources(MagicMock(), status="DELETE_COMPLETE")
        self.assertEqual(resolve_code_bucket("my-app", cfn), (True, None))

    def test_no_bucket_resource(self):
        cfn = _code_stack_resources(MagicMock())
        cfn.describe_stack_resource.side_effect = ClientError(
            {"Error": {"Code": "ValidationError", "Message": "Resource CodeBucket does not exist for stack x"}},
            "DescribeStackResource",
        )
        self.assertEqual(resolve_code_bucket("my-app", cfn), (True, None))

    def test_other_describe_resource_errors_are_raised(self):
        cfn = _code_stack_resources(MagicMock())
        cfn.describe_stack_resource.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "not authorized"}}, "DescribeStackResource"
        )
        with self.assertRaises(ClientError):
            resolve_code_bucket("my-app", cfn)

    def test_errors_are_raised(self):
        cfn = MagicMock()
        cfn.get_template.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "GetTemplate")
        with self.assertRaises(ClientError):
            resolve_code_bucket("my-app", cfn)


@patch("samcli.lib.bootstrap.web_function_code_bucket.click")
class TestDeleteWebFunctionCodeBucket(TestCase):
    def _cfn(self, tags=None, outputs=None, **resources):
        cfn = _code_stack_resources(MagicMock(), **resources)
        cfn.describe_stacks.return_value = {
            "Stacks": [
                {
                    "Tags": tags if tags is not None else [{"Key": "ManagedStackSource", "Value": "AwsSamCli"}],
                    "Outputs": (
                        outputs
                        if outputs is not None
                        else [{"OutputKey": CODE_BUCKET_OUTPUT_KEY, "OutputValue": "bkt"}]
                    ),
                }
            ]
        }
        return cfn

    def test_no_code_bucket_stack(self, click_mock):
        cfn = MagicMock()
        cfn.describe_stacks.side_effect = ClientError(
            {"Error": {"Code": "ValidationError", "Message": "Stack with id my-app-WebFunctionCode does not exist"}},
            "DescribeStacks",
        )
        self.assertEqual(delete_web_function_code_bucket("my-app", cfn, MagicMock()), CODE_BUCKET_NOT_FOUND)
        cfn.delete_stack.assert_not_called()

    def test_other_describe_errors_are_raised(self, click_mock):
        cfn = MagicMock()
        cfn.describe_stacks.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "not authorized"}}, "DescribeStacks"
        )
        with self.assertRaises(ClientError):
            delete_web_function_code_bucket("my-app", cfn, MagicMock())
        cfn.delete_stack.assert_not_called()

    def test_skips_stacks_not_created_by_sam_cli(self, click_mock):
        cfn = self._cfn(tags=[])
        self.assertEqual(delete_web_function_code_bucket("my-app", cfn, MagicMock()), CODE_BUCKET_NOT_FOUND)
        cfn.delete_stack.assert_not_called()

    def test_empties_the_bucket_then_deletes_the_stack(self, click_mock):
        cfn = self._cfn()
        s3 = MagicMock()
        s3.get_paginator.return_value.paginate.return_value = [
            {
                "Versions": [{"Key": "a", "VersionId": "1"}, {"Key": "a", "VersionId": "2"}],
                "DeleteMarkers": [{"Key": "b", "VersionId": "3"}],
            },
            {},
        ]
        self.assertEqual(delete_web_function_code_bucket("my-app", cfn, s3), CODE_BUCKET_DELETED)
        s3.delete_objects.assert_called_once_with(
            Bucket="bkt",
            Delete={
                "Objects": [
                    {"Key": "a", "VersionId": "1"},
                    {"Key": "a", "VersionId": "2"},
                    {"Key": "b", "VersionId": "3"},
                ],
                "Quiet": True,
            },
        )
        stack_name = WebFunctionCodeBucketStack("my-app").stack_name
        cfn.delete_stack.assert_called_once_with(StackName=stack_name)
        cfn.get_waiter.return_value.wait.assert_called_once()

    def test_spoofed_code_bucket_stack_is_not_emptied_or_deleted(self, click_mock):
        cfn = self._cfn(
            outputs=[{"OutputKey": CODE_BUCKET_OUTPUT_KEY, "OutputValue": "protected-production-backups"}],
            template=SPOOFED_TEMPLATE,
        )
        s3 = MagicMock()
        self.assertEqual(delete_web_function_code_bucket("my-app", cfn, s3), CODE_BUCKET_NOT_FOUND)
        s3.get_paginator.assert_not_called()
        s3.delete_objects.assert_not_called()
        cfn.delete_stack.assert_not_called()
        cfn.list_imports.assert_not_called()
        self.assertIn("doesn't match", click_mock.secho.call_args.args[0])

    def test_missing_permissions_raise_a_user_error(self, click_mock):
        cfn = self._cfn()
        cfn.get_template.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "GetTemplate")
        s3 = MagicMock()
        with self.assertRaisesRegex(UserException, "run sam delete --stack-name my-app again"):
            delete_web_function_code_bucket("my-app", cfn, s3)
        s3.get_paginator.assert_not_called()
        cfn.delete_stack.assert_not_called()

    def test_failed_code_bucket_stack_is_deleted_without_emptying_a_bucket(self, click_mock):
        cfn = self._cfn(outputs=[], status="DELETE_COMPLETE")
        s3 = MagicMock()
        self.assertEqual(delete_web_function_code_bucket("my-app", cfn, s3), CODE_BUCKET_DELETED)
        s3.get_paginator.assert_not_called()
        cfn.delete_stack.assert_called_once_with(StackName=WebFunctionCodeBucketStack("my-app").stack_name)

    def test_empties_the_bucket_resource_not_the_output(self, click_mock):
        cfn = self._cfn(
            outputs=[{"OutputKey": CODE_BUCKET_OUTPUT_KEY, "OutputValue": "protected-production-backups"}],
            bucket="real-code-bucket",
        )
        s3 = MagicMock()
        s3.get_paginator.return_value.paginate.return_value = [{"Versions": [{"Key": "a", "VersionId": "1"}]}]
        self.assertEqual(delete_web_function_code_bucket("my-app", cfn, s3), CODE_BUCKET_DELETED)
        s3.get_paginator.return_value.paginate.assert_called_once_with(Bucket="real-code-bucket")
        self.assertEqual(s3.delete_objects.call_args.kwargs["Bucket"], "real-code-bucket")

    def test_already_deleted_bucket_is_ignored(self, click_mock):
        cfn = self._cfn()
        s3 = MagicMock()
        s3.get_paginator.return_value.paginate.side_effect = ClientError(
            {"Error": {"Code": "NoSuchBucket"}}, "ListObjectVersions"
        )
        self.assertEqual(delete_web_function_code_bucket("my-app", cfn, s3), CODE_BUCKET_DELETED)
        cfn.delete_stack.assert_called_once()

    def test_other_errors_while_emptying_are_raised(self, click_mock):
        cfn = self._cfn()
        s3 = MagicMock()
        s3.get_paginator.return_value.paginate.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied"}}, "ListObjectVersions"
        )
        with self.assertRaises(ClientError):
            delete_web_function_code_bucket("my-app", cfn, s3)
        cfn.delete_stack.assert_not_called()


class TestRetainedWebFunctions(TestCase):
    def test_finds_retained_web_functions(self):
        template = {
            "Resources": {
                "Retained": {"Type": "AWS::Serverless::WebFunction", "DeletionPolicy": "Retain"},
                "RetainedOnCreate": {"Type": "AWS::Serverless::WebFunction", "DeletionPolicy": "RetainExceptOnCreate"},
                "Kept": {"Type": "AWS::Serverless::WebFunction"},
                "Deleted": {"Type": "AWS::Serverless::WebFunction", "DeletionPolicy": "Delete"},
                "Fn": {"Type": "AWS::Serverless::Function", "DeletionPolicy": "Retain"},
            }
        }
        self.assertEqual(retained_web_functions(template, ["KeptRevision"]), ["Retained", "RetainedOnCreate", "Kept"])
        self.assertEqual(retained_web_functions(template), ["Retained", "RetainedOnCreate"])

    def _cfn(self, stacks):
        # stacks: {stack_name: {logical_id: (child_stack_name, child_template)}}
        cfn = MagicMock()

        def describe_stack_resource(StackName, LogicalResourceId):
            child = stacks[StackName][LogicalResourceId]
            if child is None:
                raise ClientError({"Error": {"Code": "ValidationError", "Message": "does not exist"}}, "Describe")
            return {"StackResourceDetail": {"PhysicalResourceId": child[0]}}

        def get_template(StackName, TemplateStage):
            template = next(c[1] for s in stacks.values() for c in s.values() if c and c[0] == StackName)
            if isinstance(template, Exception):
                raise template
            return {"TemplateBody": template}

        cfn.describe_stack_resource.side_effect = describe_stack_resource
        cfn.get_template.side_effect = get_template
        return cfn

    def test_finds_retained_web_functions_in_nested_stacks(self):
        web_function = {"WebFn": {"Type": "AWS::Serverless::WebFunction"}}
        retained_web_function = {"WebFn": {"Type": "AWS::Serverless::WebFunction", "DeletionPolicy": "Retain"}}
        template = {
            "Resources": {
                "Child": {"Type": "AWS::Serverless::Application"},
                "RetainedChild": {"Type": "AWS::CloudFormation::Stack", "DeletionPolicy": "Retain"},
                "KeptChild": {"Type": "AWS::CloudFormation::Stack"},
                "DeletedChild": {"Type": "AWS::CloudFormation::Stack"},
                "NotCreated": {"Type": "AWS::CloudFormation::Stack"},
            }
        }
        cfn = self._cfn(
            {
                "root": {
                    "Child": (
                        "child",
                        "Resources:\n  WebFn:\n    Type: AWS::Serverless::WebFunction\n" "    DeletionPolicy: Retain\n",
                    ),
                    "RetainedChild": (
                        "retained",
                        {"Resources": {"Grandchild": {"Type": "AWS::CloudFormation::Stack"}}},
                    ),
                    "KeptChild": ("kept", {"Resources": web_function}),
                    "DeletedChild": ("deleted", {"Resources": web_function}),
                    "NotCreated": None,
                },
                "retained": {"Grandchild": ("grandchild", {"Resources": web_function})},
                "child": {},
                "kept": {},
                "deleted": {},
                "grandchild": {},
            }
        )
        self.assertEqual(
            retained_web_functions(template, ["KeptChild"], cfn, "root"),
            ["Child/WebFn", "RetainedChild/Grandchild/WebFn", "KeptChild/WebFn"],
        )
        self.assertEqual(retained_web_functions({"Resources": {"Child": template["Resources"]["Child"]}}), [])
        self.assertEqual(retained_web_functions({"Resources": retained_web_function}, [], cfn, "root"), ["WebFn"])

    def test_unreadable_nested_stack_keeps_the_code_bucket(self):
        template = {"Resources": {"Child": {"Type": "AWS::CloudFormation::Stack"}}}
        denied = ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "GetTemplate")
        self.assertEqual(
            retained_web_functions(template, None, self._cfn({"root": {"Child": ("c", denied)}}), "root"), ["Child"]
        )

    def test_unreadable_templates(self):
        self.assertEqual(retained_web_functions("Hello World"), [])
        self.assertEqual(retained_web_functions(None), [])
        self.assertEqual(retained_web_functions({"Resources": "x"}), [])


@patch("samcli.lib.bootstrap.web_function_code_bucket.click")
class TestKeepWebFunctionCodeBucket(TestCase):
    def test_turns_on_termination_protection(self, click_mock):
        cfn = MagicMock()
        keep_web_function_code_bucket("my-app", ["WebFn"], cfn)
        cfn.update_termination_protection.assert_called_once_with(
            EnableTerminationProtection=True, StackName=WebFunctionCodeBucketStack("my-app").stack_name
        )
        self.assertIn("Turned on termination protection", click_mock.secho.call_args.args[0])
        self.assertIn("WebFn", click_mock.secho.call_args.args[0])

    def test_missing_code_bucket_stack_is_ignored(self, click_mock):
        cfn = MagicMock()
        cfn.update_termination_protection.side_effect = ClientError(
            {"Error": {"Code": "ValidationError", "Message": "Stack x does not exist"}}, "UpdateTerminationProtection"
        )
        keep_web_function_code_bucket("my-app", ["WebFn"], cfn)
        click_mock.secho.assert_not_called()

    def test_protection_failure_still_keeps_and_warns(self, click_mock):
        cfn = MagicMock()
        cfn.update_termination_protection.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "denied"}}, "UpdateTerminationProtection"
        )
        keep_web_function_code_bucket("my-app", ["WebFn"], cfn)
        self.assertIn("Couldn't turn on termination protection", click_mock.secho.call_args.args[0])

    def test_imported_code_bucket_is_kept(self, click_mock):
        cfn = _code_stack_resources(MagicMock())
        cfn.describe_stacks.return_value = {
            "Stacks": [
                {
                    "Tags": [{"Key": "ManagedStackSource", "Value": "AwsSamCli"}],
                    "Outputs": [{"OutputKey": CODE_BUCKET_OUTPUT_KEY, "OutputValue": "bkt"}],
                }
            ]
        }
        cfn.list_imports.return_value = {"Imports": ["my-app-RetainedChild-ABC"]}
        s3 = MagicMock()
        self.assertEqual(delete_web_function_code_bucket("my-app", cfn, s3), CODE_BUCKET_PROTECTED)
        cfn.list_imports.assert_called_once_with(ExportName=WebFunctionCodeBucketStack("my-app").export_name)
        s3.get_paginator.assert_not_called()
        cfn.delete_stack.assert_not_called()
        cfn.update_termination_protection.assert_called_once()
        self.assertIn("my-app-RetainedChild-ABC", click_mock.secho.call_args.args[0])

    def test_protected_code_bucket_stack_is_not_deleted(self, click_mock):
        cfn = _code_stack_resources(MagicMock())
        cfn.describe_stacks.return_value = {
            "Stacks": [
                {
                    "Tags": [{"Key": "ManagedStackSource", "Value": "AwsSamCli"}],
                    "Outputs": [{"OutputKey": CODE_BUCKET_OUTPUT_KEY, "OutputValue": "bkt"}],
                    "EnableTerminationProtection": True,
                }
            ]
        }
        s3 = MagicMock()
        self.assertEqual(delete_web_function_code_bucket("my-app", cfn, s3), CODE_BUCKET_PROTECTED)
        s3.delete_objects.assert_not_called()
        cfn.delete_stack.assert_not_called()
