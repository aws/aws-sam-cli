import json
from samcli.lib.bootstrap.companion_stack.data_types import CompanionStack
from unittest import TestCase
from unittest.mock import patch, call, MagicMock, Mock

import click
from botocore.exceptions import NoCredentialsError, NoRegionError

from samcli.commands.delete.delete_context import DeleteContext
from samcli.lib.package.artifact_exporter import Template
from samcli.cli.cli_config_file import ConfigProvider
from samcli.lib.delete.cfn_utils import CfnUtils
from samcli.lib.package.s3_uploader import S3Uploader
from samcli.lib.package.ecr_uploader import ECRUploader
from samcli.commands.exceptions import AWSServiceClientError, RegionError

from samcli.commands.delete.exceptions import CfDeleteFailedStatusError


class TestDeleteContext(TestCase):
    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.click.echo")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=(False)))
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_delete_context_stack_does_not_exist(
        self,
        get_boto_client_provider_mock,
        patched_click_get_current_context,
        patched_click_echo,
        mock_get_validated_client,
    ):
        # Mock the docker client
        docker_client_mock = MagicMock()
        mock_get_validated_client.return_value = docker_client_mock

        with DeleteContext(
            stack_name="test",
            region="us-east-1",
            profile="test",
            no_prompts=True,
            s3_bucket=None,
            s3_prefix=None,
        ) as delete_context:
            delete_context.run()
            expected_click_echo_calls = [
                call(f"Error: The input stack test does" + f" not exist on Cloudformation in the region us-east-1"),
            ]
            self.assertEqual(expected_click_echo_calls, patched_click_echo.call_args_list)

    @patch.object(DeleteContext, "init_clients", MagicMock())
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_delete_context_enter(self, get_boto_client_provider_mock):
        with DeleteContext(
            stack_name="test",
            region="us-east-1",
            profile="test",
            no_prompts=True,
            s3_bucket=None,
            s3_prefix=None,
        ) as delete_context:
            self.assertEqual(delete_context.init_clients.call_count, 1)

    @patch("samcli.commands.delete.delete_context.delete_web_function_code_bucket", MagicMock(return_value=False))
    @patch.object(
        ConfigProvider,
        "__call__",
        MagicMock(
            return_value=(
                {
                    "stack_name": "test",
                    "region": "us-east-1",
                    "profile": "developer",
                    "s3_bucket": "s3-bucket",
                    "s3_prefix": "s3-prefix",
                }
            )
        ),
    )
    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.prompt")
    @patch("samcli.commands.delete.delete_context.confirm")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=(False)))
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_delete_no_user_input(
        self,
        get_boto_client_provider_mock,
        patched_click_get_current_context,
        patched_confirm,
        patched_prompt,
        mock_get_validated_client,
    ):
        # Mock the docker client
        docker_client_mock = MagicMock()
        mock_get_validated_client.return_value = docker_client_mock

        patched_click_get_current_context = MagicMock()
        with DeleteContext(
            stack_name=None,
            region=None,
            profile=None,
            no_prompts=None,
            s3_bucket=None,
            s3_prefix=None,
        ) as delete_context:
            delete_context.run()

            patched_prompt.side_effect = ["sam-app"]
            patched_confirm.side_effect = [True]

            expected_prompt_calls = [
                call(click.style("\tEnter stack name you want to delete", bold=True), type=click.STRING),
            ]

        self.assertEqual(expected_prompt_calls, patched_prompt.call_args_list)

    @patch.object(
        ConfigProvider,
        "__call__",
        MagicMock(
            return_value=(
                {
                    "stack_name": "test",
                    "region": "us-east-1",
                    "profile": "developer",
                    "s3_bucket": "s3-bucket",
                    "s3_prefix": "s3-prefix",
                }
            )
        ),
    )
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=(True)))
    @patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World"))
    @patch.object(CfnUtils, "delete_stack", MagicMock())
    @patch.object(CfnUtils, "wait_for_delete", MagicMock())
    @patch.object(Template, "get_ecr_repos", MagicMock(return_value=({"logical_id": {"Repository": "test_id"}})))
    @patch.object(S3Uploader, "delete_prefix_artifacts", MagicMock())
    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_delete_context_valid_execute_run(
        self, get_boto_client_provider_mock, patched_click_get_current_context, mock_get_validated_client
    ):
        # Mock the docker client
        docker_client_mock = MagicMock()
        mock_get_validated_client.return_value = docker_client_mock

        patched_click_get_current_context = MagicMock()
        with DeleteContext(
            stack_name="test",
            region=None,
            profile=None,
            no_prompts=True,
            s3_bucket="test",
            s3_prefix="test",
        ) as delete_context:
            delete_context.run()

            self.assertEqual(CfnUtils.can_delete_stack.call_count, 2)
            self.assertEqual(CfnUtils.get_stack_template.call_count, 2)
            self.assertEqual(CfnUtils.delete_stack.call_count, 2)
            self.assertEqual(CfnUtils.wait_for_delete.call_count, 2)
            self.assertEqual(S3Uploader.delete_prefix_artifacts.call_count, 1)
            self.assertEqual(Template.get_ecr_repos.call_count, 2)

    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.click.echo")
    @patch("samcli.commands.deploy.guided_context.click.secho")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(side_effect=(True, False)))
    @patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World"))
    @patch.object(CfnUtils, "delete_stack", MagicMock())
    @patch.object(CfnUtils, "wait_for_delete", MagicMock())
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_delete_context_no_s3_bucket(
        self,
        get_boto_client_provider_mock,
        patched_click_get_current_context,
        patched_click_secho,
        patched_click_echo,
        mock_get_validated_client,
    ):
        # Mock the docker client
        docker_client_mock = MagicMock()
        mock_get_validated_client.return_value = docker_client_mock

        with DeleteContext(
            stack_name="test",
            region="us-east-1",
            profile="test",
            no_prompts=True,
            s3_bucket=None,
            s3_prefix=None,
        ) as delete_context:
            delete_context.run()
            expected_click_secho_calls = [
                call(
                    "\nWarning: Cannot resolve s3 bucket information from command options"
                    " , local config file or cloudformation template. Please use"
                    " --s3-bucket next time and"
                    " delete s3 files manually if required.",
                    fg="yellow",
                ),
            ]
            self.assertEqual(expected_click_secho_calls, patched_click_secho.call_args_list)

            expected_click_echo_calls = [
                call("\t- Deleting Cloudformation stack test"),
                call("\nDeleted successfully"),
            ]
            self.assertEqual(expected_click_echo_calls, patched_click_echo.call_args_list)

    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.get_uploaded_s3_object_name")
    @patch("samcli.commands.delete.delete_context.confirm")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(side_effect=(True, False)))
    @patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World"))
    @patch.object(CfnUtils, "delete_stack", MagicMock())
    @patch.object(CfnUtils, "wait_for_delete", MagicMock())
    @patch.object(S3Uploader, "delete_artifact", MagicMock())
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_guided_prompts_s3_bucket_prefix_present_execute_run(
        self,
        get_boto_client_provider_mock,
        patched_click_get_current_context,
        patched_confirm,
        patched_get_cf_template_name,
        mock_get_validated_client,
    ):
        # Mock the docker client
        docker_client_mock = MagicMock()
        mock_get_validated_client.return_value = docker_client_mock

        patched_get_cf_template_name.return_value = "hello.template"
        with DeleteContext(
            stack_name="test",
            region="us-east-1",
            profile="test",
            no_prompts=None,
            s3_bucket=None,
            s3_prefix=None,
        ) as delete_context:
            patched_confirm.side_effect = [True, False, True]
            delete_context.s3_bucket = "s3_bucket"
            delete_context.s3_prefix = "s3_prefix"

            delete_context.run()
            # Now to check for all the defaults on confirmations.
            expected_confirmation_calls = [
                call(
                    click.style(
                        f"\tAre you sure you want to delete the stack test" + f" in the region us-east-1 ?",
                        bold=True,
                    ),
                    default=False,
                ),
                call(
                    click.style(
                        "\tAre you sure you want to delete the folder"
                        + f" s3_prefix in S3 which contains the artifacts?",
                        bold=True,
                    ),
                    default=False,
                ),
                call(
                    click.style(
                        "\tDo you want to delete the template file hello.template in S3?",
                        bold=True,
                    ),
                    default=False,
                ),
            ]

            self.assertEqual(expected_confirmation_calls, patched_confirm.call_args_list)
            self.assertFalse(delete_context.delete_artifacts_folder)
            self.assertTrue(delete_context.delete_cf_template_file)

    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.get_uploaded_s3_object_name")
    @patch("samcli.commands.delete.delete_context.confirm")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(side_effect=(True, False)))
    @patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World"))
    @patch.object(CfnUtils, "delete_stack", MagicMock())
    @patch.object(CfnUtils, "wait_for_delete", MagicMock())
    @patch.object(S3Uploader, "delete_artifact", MagicMock())
    @patch.object(ECRUploader, "delete_ecr_repository", MagicMock())
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_guided_prompts_s3_bucket_present_no_prefix_execute_run(
        self,
        get_boto_client_provider_mock,
        patched_click_get_current_context,
        patched_confirm,
        patched_get_cf_template_name,
        mock_get_validated_client,
    ):
        # Mock the docker client
        docker_client_mock = MagicMock()
        mock_get_validated_client.return_value = docker_client_mock

        patched_get_cf_template_name.return_value = "hello.template"
        with DeleteContext(
            stack_name="test",
            region="us-east-1",
            profile="test",
            no_prompts=None,
            s3_bucket=None,
            s3_prefix=None,
        ) as delete_context:
            patched_confirm.side_effect = [True, True]
            delete_context.s3_bucket = "s3_bucket"

            delete_context.run()
            # Now to check for all the defaults on confirmations.
            expected_confirmation_calls = [
                call(
                    click.style(
                        f"\tAre you sure you want to delete the stack test" + f" in the region us-east-1 ?",
                        bold=True,
                    ),
                    default=False,
                ),
                call(
                    click.style(
                        "\tDo you want to delete the template file hello.template in S3?",
                        bold=True,
                    ),
                    default=False,
                ),
            ]

            self.assertEqual(expected_confirmation_calls, patched_confirm.call_args_list)
            self.assertTrue(delete_context.delete_cf_template_file)

    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.get_uploaded_s3_object_name")
    @patch("samcli.commands.delete.delete_context.confirm")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(side_effect=(True, True)))
    @patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World"))
    @patch.object(CfnUtils, "delete_stack", MagicMock())
    @patch.object(CfnUtils, "wait_for_delete", MagicMock())
    @patch.object(S3Uploader, "delete_artifact", MagicMock())
    @patch.object(ECRUploader, "delete_ecr_repository", MagicMock())
    @patch.object(Template, "get_ecr_repos", MagicMock(side_effect=({}, {"logical_id": {"Repository": "test_id"}})))
    @patch.object(CompanionStack, "stack_name", "Companion-Stack-Name")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_guided_prompts_ecr_companion_stack_present_execute_run(
        self,
        get_boto_client_provider_mock,
        patched_click_get_current_context,
        patched_confirm,
        patched_get_cf_template_name,
        mock_get_validated_client,
    ):
        # Mock the docker client
        docker_client_mock = MagicMock()
        mock_get_validated_client.return_value = docker_client_mock

        patched_get_cf_template_name.return_value = "hello.template"
        with DeleteContext(
            stack_name="test",
            region="us-east-1",
            profile="test",
            no_prompts=None,
            s3_bucket=None,
            s3_prefix=None,
        ) as delete_context:
            patched_confirm.side_effect = [True, False, True, True, True]
            delete_context.s3_bucket = "s3_bucket"
            delete_context.s3_prefix = "s3_prefix"

            delete_context.run()
            # Now to check for all the defaults on confirmations.
            expected_confirmation_calls = [
                call(
                    click.style(
                        f"\tAre you sure you want to delete the stack test in the region us-east-1 ?",
                        bold=True,
                    ),
                    default=False,
                ),
                call(
                    click.style(
                        "\tAre you sure you want to delete the folder"
                        + " s3_prefix in S3 which contains the artifacts?",
                        bold=True,
                    ),
                    default=False,
                ),
                call(
                    click.style(
                        "\tDo you want to delete the template file hello.template in S3?",
                        bold=True,
                    ),
                    default=False,
                ),
                call(
                    click.style(
                        "\tDo you want to delete the ECR companion stack"
                        + " Companion-Stack-Name in the region us-east-1 ?",
                        bold=True,
                    ),
                    default=False,
                ),
                call(
                    click.style(
                        f"\tECR repository test_id"
                        + " may not be empty. Do you want to delete the repository and all the images in it ?",
                        bold=True,
                    ),
                    default=False,
                ),
            ]

            self.assertEqual(expected_confirmation_calls, patched_confirm.call_args_list)
            self.assertFalse(delete_context.delete_artifacts_folder)
            self.assertTrue(delete_context.delete_cf_template_file)

    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.get_uploaded_s3_object_name")
    @patch("samcli.commands.delete.delete_context.click.echo")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(side_effect=(True, False)))
    @patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World"))
    @patch.object(CfnUtils, "delete_stack", MagicMock())
    @patch.object(CfnUtils, "wait_for_delete", MagicMock())
    @patch.object(S3Uploader, "delete_prefix_artifacts", MagicMock())
    @patch.object(ECRUploader, "delete_ecr_repository", MagicMock())
    @patch.object(Template, "get_ecr_repos", MagicMock(return_value=({"logical_id": {"Repository": "test_id"}})))
    @patch.object(CompanionStack, "stack_name", "Companion-Stack-Name")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_no_prompts_input_is_ecr_companion_stack_present_execute_run(
        self,
        get_boto_client_provider_mock,
        patched_click_get_current_context,
        patched_click_echo,
        patched_get_cf_template_name,
        mock_get_validated_client,
    ):
        # Mock the docker client
        docker_client_mock = MagicMock()
        mock_get_validated_client.return_value = docker_client_mock

        CfnUtils.get_stack_template.return_value = json.dumps(
            {"Metadata": {"CompanionStackname": "Companion-Stack-Name"}}
        )
        patched_get_cf_template_name.return_value = "hello.template"
        with DeleteContext(
            stack_name="Companion-Stack-Name",
            region="us-east-1",
            profile="test",
            no_prompts=True,
            s3_bucket=None,
            s3_prefix=None,
        ) as delete_context:
            delete_context.s3_bucket = "s3_bucket"
            delete_context.s3_prefix = "s3_prefix"

            delete_context.run()
            expected_click_echo_calls = [
                call("\t- Deleting Cloudformation stack Companion-Stack-Name"),
                call("\nDeleted successfully"),
            ]
            self.assertEqual(expected_click_echo_calls, patched_click_echo.call_args_list)

    @patch("samcli.commands.delete.delete_context.get_uploaded_s3_object_name")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(side_effect=(True, True)))
    @patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World"))
    @patch.object(CfnUtils, "delete_stack", MagicMock())
    @patch.object(
        CfnUtils,
        "wait_for_delete",
        MagicMock(
            side_effect=(
                CfDeleteFailedStatusError("Companion-Stack-Name", "Mock WaitError"),
                {},
                CfDeleteFailedStatusError("test", "Mock WaitError"),
                {},
            )
        ),
    )
    @patch.object(S3Uploader, "delete_prefix_artifacts", MagicMock())
    @patch.object(ECRUploader, "delete_ecr_repository", MagicMock())
    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch.object(Template, "get_ecr_repos", MagicMock(side_effect=({}, {"logical_id": {"Repository": "test_id"}})))
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_retain_resources_delete_stack(
        self,
        get_boto_client_provider_mock,
        patched_click_get_current_context,
        patched_get_cf_template_name,
        mock_get_validated_client,
    ):
        # Mock the docker client
        docker_client_mock = MagicMock()
        mock_get_validated_client.return_value = docker_client_mock

        patched_get_cf_template_name.return_value = "hello.template"
        with DeleteContext(
            stack_name="test",
            region="us-east-1",
            profile="test",
            no_prompts=True,
            s3_bucket=None,
            s3_prefix=None,
        ) as delete_context:
            delete_context.s3_bucket = "s3_bucket"
            delete_context.s3_prefix = "s3_prefix"

            delete_context.run()

            self.assertEqual(CfnUtils.can_delete_stack.call_count, 2)
            self.assertEqual(CfnUtils.get_stack_template.call_count, 2)
            self.assertEqual(CfnUtils.delete_stack.call_count, 4)
            self.assertEqual(CfnUtils.wait_for_delete.call_count, 4)

    @patch.object(DeleteContext, "init_clients", MagicMock())
    def test_s3_option_flag(self):
        with DeleteContext(
            stack_name="test",
            region="us-east-1",
            profile="test",
            no_prompts=True,
            s3_bucket="s3_bucket",
            s3_prefix="s3_prefix",
        ) as delete_context:
            self.assertEqual(delete_context.s3_bucket, "s3_bucket")
            self.assertEqual(delete_context.s3_prefix, "s3_prefix")

    @patch.object(
        ConfigProvider,
        "__call__",
        MagicMock(
            return_value=(
                {
                    "stack_name": "test",
                    "region": "us-east-1",
                    "profile": "developer",
                    "s3_bucket": "s3_bucket",
                    "s3_prefix": "s3_prefix",
                }
            )
        ),
    )
    @patch.object(DeleteContext, "init_clients", MagicMock())
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_s3_option_flag_overrides_config(self, get_boto_client_provider_mock):
        with DeleteContext(
            stack_name="test",
            region="us-east-1",
            profile="test",
            no_prompts=True,
            s3_bucket="s3_bucket_override",
            s3_prefix="s3_prefix_override",
        ) as delete_context:
            self.assertEqual(delete_context.s3_bucket, "s3_bucket_override")
            self.assertEqual(delete_context.s3_prefix, "s3_prefix_override")

    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_must_throw_error_if_boto3_cannot_resolve_credentials(
        self, get_boto_client_provider_mock, patched_get_current_context
    ):
        boto_client_mock = Mock(side_effect=NoCredentialsError)
        get_boto_client_provider_mock.return_value = boto_client_mock
        with self.assertRaises(AWSServiceClientError) as ex:
            with DeleteContext(
                stack_name="test",
                region=None,
                profile="profile_without_creds",
                no_prompts=True,
                s3_bucket=None,
                s3_prefix=None,
            ):
                get_boto_client_provider_mock.assert_called_once_with(region=None, profile="profile_without_creds")
                self.assertIn("Unable to resolve credentials for the AWS SDK for Python client", ex)

    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_must_throw_error_if_boto3_cannot_resolve_region(
        self, get_boto_client_provider_mock, patched_get_current_context
    ):
        boto_client_mock = Mock(side_effect=NoRegionError)
        get_boto_client_provider_mock.return_value = boto_client_mock
        with self.assertRaises(RegionError) as ex:
            with DeleteContext(
                stack_name="test",
                region=None,
                profile="profile_without_region",
                no_prompts=True,
                s3_bucket=None,
                s3_prefix=None,
            ):
                get_boto_client_provider_mock.assert_called_once_with(region=None, profile="profile_without_region")
                self.assertIn("Unable to resolve a region", ex)


class TestDeleteContextWebFunctionCodeBucket(TestCase):
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=True))
    @patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World"))
    @patch.object(S3Uploader, "delete_prefix_artifacts", MagicMock())
    @patch("samcli.commands.delete.delete_context.delete_web_function_code_bucket")
    @patch.object(CfnUtils, "wait_for_delete")
    @patch.object(CfnUtils, "delete_stack")
    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_code_bucket_is_deleted_after_the_stack(
        self, client_provider_mock, _, __, delete_stack_mock, wait_mock, delete_bucket_mock
    ):
        order = MagicMock()
        order.attach_mock(delete_stack_mock, "delete_stack")
        order.attach_mock(wait_mock, "wait_for_delete")
        order.attach_mock(delete_bucket_mock, "delete_web_function_code_bucket")
        with DeleteContext(
            stack_name="my-app", region=None, profile=None, no_prompts=True, s3_bucket="b", s3_prefix="p"
        ) as delete_context:
            delete_context.run()
        names = [c[0] for c in order.mock_calls]
        self.assertGreater(names.index("delete_web_function_code_bucket"), names.index("wait_for_delete"))
        self.assertEqual(delete_bucket_mock.call_args.args[0], "my-app")

    @patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=True))
    @patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World"))
    @patch.object(S3Uploader, "delete_prefix_artifacts", MagicMock())
    @patch.object(CfnUtils, "wait_for_delete", MagicMock())
    @patch("samcli.commands.delete.delete_context.delete_web_function_code_bucket", MagicMock())
    @patch("samcli.commands.delete.delete_context.retained_web_functions", return_value=[])
    @patch.object(CfnUtils, "delete_stack")
    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.click.get_current_context")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_retained_web_functions_are_found_before_the_stack_is_deleted(
        self, client_provider_mock, _, __, delete_stack_mock, retained_mock
    ):
        # Nested stacks can only be read before the stack is deleted
        order = MagicMock()
        order.attach_mock(delete_stack_mock, "delete_stack")
        order.attach_mock(retained_mock, "retained_web_functions")
        with DeleteContext(
            stack_name="my-app", region=None, profile=None, no_prompts=True, s3_bucket="b", s3_prefix="p"
        ) as delete_context:
            delete_context.run()
        calls = [(c[0], c[2].get("stack_name")) for c in order.mock_calls]
        self.assertLess(calls.index(("retained_web_functions", None)), calls.index(("delete_stack", "my-app")))
        self.assertEqual(retained_mock.call_args.args[3], "my-app")


class TestDeleteContextLeftoverWebFunctionCodeBucket(TestCase):
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=False))
    @patch("samcli.commands.delete.delete_context.delete_web_function_code_bucket")
    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.click")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_rerun_deletes_a_leftover_code_bucket_stack(self, _, click_mock, __, delete_bucket_mock):
        delete_bucket_mock.return_value = "deleted"
        with DeleteContext(
            stack_name="my-app", region=None, profile=None, no_prompts=True, s3_bucket=None, s3_prefix=None
        ) as delete_context:
            delete_context.run()
        delete_bucket_mock.assert_called_once()
        self.assertEqual(delete_bucket_mock.call_args.args[0], "my-app")
        messages = " ".join(str(c) for c in click_mock.echo.call_args_list)
        self.assertIn("left by an earlier delete", messages)
        self.assertNotIn("does not exist", messages)

    @patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=False))
    @patch("samcli.commands.delete.delete_context.delete_web_function_code_bucket", return_value="not_found")
    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.click")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_missing_stack_without_leftovers_still_reports_the_error(self, _, click_mock, __, ___):
        with DeleteContext(
            stack_name="my-app", region=None, profile=None, no_prompts=True, s3_bucket=None, s3_prefix=None
        ) as delete_context:
            delete_context.run()
        messages = " ".join(str(c) for c in click_mock.echo.call_args_list)
        self.assertIn("does not exist", messages)


class TestDeleteContextRetainedWebFunctions(TestCase):
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=True))
    @patch.object(CfnUtils, "delete_stack", MagicMock())
    @patch.object(CfnUtils, "wait_for_delete", MagicMock())
    @patch.object(S3Uploader, "delete_prefix_artifacts", MagicMock())
    @patch("samcli.commands.delete.delete_context.keep_web_function_code_bucket")
    @patch("samcli.commands.delete.delete_context.delete_web_function_code_bucket")
    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.click")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_code_bucket_is_kept_for_retained_web_functions(self, _, click_mock, __, delete_bucket_mock, keep_mock):
        template = (
            '{"Resources": {"WebFn": {"Type": "AWS::Serverless::WebFunction", "DeletionPolicy": "Retain", '
            '"Properties": {"CodeUri": {"Bucket": "b", "Key": "k"}}}}}'
        )
        with patch.object(CfnUtils, "get_stack_template", MagicMock(return_value=template)):
            with DeleteContext(
                stack_name="my-app", region=None, profile=None, no_prompts=True, s3_bucket="b", s3_prefix="p"
            ) as delete_context:
                delete_context.run()
        delete_bucket_mock.assert_not_called()
        self.assertEqual(keep_mock.call_args.args[:2], ("my-app", ["WebFn"]))


class TestDeleteContextProtectedLeftover(TestCase):
    @patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=False))
    @patch("samcli.commands.delete.delete_context.delete_web_function_code_bucket", return_value="protected")
    @patch("samcli.lib.package.ecr_uploader.get_validated_container_client")
    @patch("samcli.commands.delete.delete_context.click")
    @patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config")
    def test_rerun_keeps_a_protected_code_bucket_stack(self, _, click_mock, __, ___):
        with DeleteContext(
            stack_name="my-app", region=None, profile=None, no_prompts=True, s3_bucket=None, s3_prefix=None
        ) as delete_context:
            delete_context.run()
        messages = " ".join(str(c) for c in click_mock.echo.call_args_list)
        self.assertNotIn("does not exist", messages)
        self.assertNotIn("left by an earlier delete", messages)


class TestDeleteContextArtifactOrder(TestCase):
    """Artifacts must only be deleted after the stack is gone (#9541)."""

    def _run(self, delete_stack_side_effect=None, holder=None):
        order = MagicMock()
        with (
            patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=True)),
            patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World")),
            patch.object(CfnUtils, "delete_stack") as delete_stack_mock,
            patch.object(CfnUtils, "wait_for_delete") as wait_mock,
            patch.object(Template, "delete") as template_delete_mock,
            patch.object(S3Uploader, "delete_prefix_artifacts") as s3_delete_mock,
            patch("samcli.commands.delete.delete_context.delete_web_function_code_bucket", MagicMock()),
            patch("samcli.lib.package.ecr_uploader.get_validated_container_client"),
            patch("samcli.commands.delete.delete_context.click.get_current_context"),
            patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config"),
        ):
            if delete_stack_side_effect is not None:
                delete_stack_mock.side_effect = delete_stack_side_effect
            order.attach_mock(delete_stack_mock, "delete_stack")
            order.attach_mock(wait_mock, "wait_for_delete")
            order.attach_mock(template_delete_mock, "template_delete")
            order.attach_mock(s3_delete_mock, "s3_delete_prefix_artifacts")
            if holder is not None:
                holder["template_delete"] = template_delete_mock
                holder["s3_delete"] = s3_delete_mock
            with DeleteContext(
                stack_name="my-app", region=None, profile=None, no_prompts=True, s3_bucket="b", s3_prefix="p"
            ) as delete_context:
                delete_context.run()
        return order, template_delete_mock, s3_delete_mock

    def test_artifacts_are_deleted_after_the_stack(self):
        order, _, _ = self._run()
        calls = [(c[0], c[2].get("stack_name") or (c[1][0] if c[1] else None)) for c in order.mock_calls]
        stack_wait = calls.index(("wait_for_delete", "my-app"))
        self.assertGreater(calls.index(("template_delete", None)), stack_wait)
        self.assertGreater(calls.index(("s3_delete_prefix_artifacts", None)), stack_wait)

    def test_artifacts_are_kept_when_stack_deletion_is_refused(self):
        holder = {}
        with self.assertRaises(Exception):
            self._run(delete_stack_side_effect=Exception("AccessDenied"), holder=holder)
        holder["template_delete"].assert_not_called()
        holder["s3_delete"].assert_not_called()

    def test_main_stack_ecr_repos_are_deleted_before_the_stack(self):
        # CloudFormation cannot delete a non-empty AWS::ECR::Repository
        # in the main stack, so approved repositories go first, while the
        # remaining artifacts still wait until the stack is gone.
        order = MagicMock()
        with (
            patch.object(CfnUtils, "can_delete_stack", MagicMock(return_value=True)),
            patch.object(CfnUtils, "get_stack_template", MagicMock(return_value="Hello World")),
            patch.object(CfnUtils, "delete_stack") as delete_stack_mock,
            patch.object(CfnUtils, "wait_for_delete") as wait_mock,
            patch.object(
                Template,
                "get_ecr_repos",
                MagicMock(side_effect=({"MainRepo": {"Repository": "main-repo"}}, {})),
            ),
            patch.object(Template, "delete") as template_delete_mock,
            patch.object(ECRUploader, "delete_ecr_repository") as ecr_delete_mock,
            patch.object(S3Uploader, "delete_prefix_artifacts"),
            patch("samcli.commands.delete.delete_context.delete_web_function_code_bucket", MagicMock()),
            patch("samcli.lib.package.ecr_uploader.get_validated_container_client"),
            patch("samcli.commands.delete.delete_context.click.get_current_context"),
            patch("samcli.commands.delete.delete_context.get_boto_client_provider_with_config"),
        ):
            order.attach_mock(ecr_delete_mock, "ecr_delete")
            order.attach_mock(delete_stack_mock, "delete_stack")
            order.attach_mock(wait_mock, "wait_for_delete")
            order.attach_mock(template_delete_mock, "template_delete")
            with DeleteContext(
                stack_name="my-app", region=None, profile=None, no_prompts=True, s3_bucket="b", s3_prefix="p"
            ) as delete_context:
                delete_context.run()

        names = [c[0] for c in order.mock_calls]
        self.assertLess(names.index("ecr_delete"), names.index("delete_stack"))
        self.assertGreater(names.index("template_delete"), names.index("wait_for_delete"))
        ecr_delete_mock.assert_called_once_with(physical_id="main-repo")
        # Already removed, so template artifact cleanup must skip it.
        self.assertIn(call(retain_resources=["MainRepo"]), template_delete_mock.call_args_list)
