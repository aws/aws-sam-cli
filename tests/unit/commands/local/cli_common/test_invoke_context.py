"""
Tests the InvokeContext class
"""

import errno
import os
import socket
import tempfile
import time

from parameterized import parameterized

from samcli.lib.utils.packagetype import ZIP
from samcli.commands._utils.template import TemplateFailedParsingException
from samcli.commands.local.cli_common.invoke_context import (
    InvokeContext,
    ContainersInitializationMode,
    ContainersMode,
    DebugContextException,
    NoFunctionIdentifierProvidedException,
    InvalidEnvironmentVariablesFileException,
)
from samcli.commands.exceptions import ContainersInitializationException
from samcli.local.lambdafn.exceptions import FunctionNotFound
from samcli.local.docker.exceptions import (
    ContainerNotReachableException,
    ContainerNotStartableException,
    PortAlreadyInUse,
)

from unittest import TestCase
from unittest.mock import Mock, patch, ANY, mock_open, call

from samcli.lib.providers.provider import Stack
import pytest

# Mock container runtime availability for consistent behavior across environments
# These can be overridden in individual tests that need to test failure scenarios
_admin_preference_patcher = patch(
    "samcli.local.docker.container_client_factory.ContainerClientFactory.get_admin_container_preference",
    return_value=None,
)


# use fixture to avoid noisy neighbor problem
@pytest.fixture(scope="module", autouse=True)
def setup_module_patches():
    """Setup and teardown module-level patches"""
    _admin_preference_patcher.start()

    yield

    _admin_preference_patcher.stop()


class TestInvokeContext__enter__(TestCase):
    @patch(
        "samcli.local.docker.container_client_factory.ContainerClientFactory.get_admin_container_preference",
        return_value=None,
    )
    @patch("samcli.local.docker.container_client_factory.ContainerClientFactory.create_client")
    @patch("samcli.commands.local.cli_common.invoke_context.ContainerManager")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_must_read_from_necessary_files(
        self,
        _add_account_id_to_global_mock,
        SamFunctionProviderMock,
        ContainerManagerMock,
        mock_create_client,
        mock_enterprise,
    ):
        function_provider = Mock()
        function_provider.get_all.return_value = [
            Mock(
                functionname="name",
                function_id="id",
                handler="app.handler",
                runtime="test",
                packagetype=ZIP,
                inlinecode="| \
                exports.handler = async () => 'Hello World!'",
            )
        ]

        SamFunctionProviderMock.return_value = function_provider

        template_file = "template_file"
        env_vars_file = "env_vars_file"
        log_file = "log_file"

        invoke_context = InvokeContext(
            template_file=template_file,
            function_identifier="id",
            env_vars_file=env_vars_file,
            docker_volume_basedir="volumedir",
            docker_network="network",
            log_file=log_file,
            skip_pull_image=True,
            debug_ports=[1111],
            debugger_path="path-to-debugger",
            debug_args="args",
            parameter_overrides={},
            aws_region="region",
            aws_profile="profile",
            shutdown=False,
            invoke_images={None: "image"},
        )

        template_dict = "template_dict"
        stacks = [Stack("", "", template_file, Mock(), template_dict)]
        invoke_context._get_stacks = Mock()
        invoke_context._get_stacks.return_value = stacks

        env_vars_value = "env_vars_value"
        invoke_context._get_env_vars_value = Mock()
        invoke_context._get_env_vars_value.return_value = env_vars_value

        log_file_handle = "handle"
        invoke_context._setup_log_file = Mock()
        invoke_context._setup_log_file.return_value = log_file_handle

        debug_context_mock = Mock()
        invoke_context._get_debug_context = Mock()
        invoke_context._get_debug_context.return_value = debug_context_mock

        container_manager_mock = Mock()

        ContainerManagerMock.return_value = container_manager_mock

        # Call Enter method manually for testing purposes
        result = invoke_context.__enter__()
        self.assertTrue(result is invoke_context, "__enter__() must return self")

        function_provider.get_all.assert_called()
        self.assertEqual(invoke_context._function_provider, function_provider)
        self.assertEqual(invoke_context._env_vars_value, env_vars_value)
        self.assertEqual(invoke_context._log_file_handle, log_file_handle)
        self.assertEqual(invoke_context._debug_context, debug_context_mock)
        self.assertEqual(invoke_context._container_manager, container_manager_mock)
        self.assertEqual(invoke_context._containers_mode, ContainersMode.COLD)
        self.assertEqual(invoke_context._containers_initializing_mode, ContainersInitializationMode.LAZY)
        self.assertEqual(invoke_context._invoke_images, {None: "image"})

        invoke_context._get_stacks.assert_called_once()
        SamFunctionProviderMock.assert_called_with(stacks, True)
        self.assertEqual(invoke_context._global_parameter_overrides, {"AWS::Region": "region"})
        self.assertEqual(invoke_context._get_env_vars_value.call_count, 2)
        self.assertEqual(invoke_context._get_env_vars_value.call_args_list, [call(env_vars_file), call(None)])
        invoke_context._setup_log_file.assert_called_with(log_file)
        invoke_context._get_debug_context.assert_called_once_with(
            [1111], "args", "path-to-debugger", "env_vars_value", None
        )
        ContainerManagerMock.assert_called_once_with(
            docker_network_id="network", skip_pull_image=True, do_shutdown_event=False
        )

    @patch("samcli.commands.local.cli_common.invoke_context.ContainerManager")
    @patch("samcli.commands.local.cli_common.invoke_context.RefreshableSamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_must_initialize_all_containers_if_warm_containers_is_enabled(
        self, _add_account_id_to_global_mock, RefreshableSamFunctionProviderMock, ContainerManagerMock
    ):
        function_provider = Mock()
        function = Mock(durable_config=None)
        function_provider.get_all.return_value = [function]
        function_provider.functions = {}
        RefreshableSamFunctionProviderMock.return_value = function_provider

        template_file = "template_file"
        env_vars_file = "env_vars_file"
        log_file = "log_file"
        parameter_overrides = {}
        global_parameter_overrides = {"AWS::Region": "region"}

        invoke_context = InvokeContext(
            template_file=template_file,
            function_identifier="id",
            env_vars_file=env_vars_file,
            docker_volume_basedir="volumedir",
            docker_network="network",
            log_file=log_file,
            skip_pull_image=True,
            debug_ports=[1111],
            debugger_path="path-to-debugger",
            debug_args="args",
            parameter_overrides=parameter_overrides,
            aws_region="region",
            aws_profile="profile",
            warm_container_initialization_mode=ContainersInitializationMode.EAGER.value,
            shutdown=True,
            invoke_images={None: "image"},
        )

        _initialize_all_functions_containers_mock = Mock()
        invoke_context._initialize_all_functions_containers = _initialize_all_functions_containers_mock

        template_dict = "template_dict"
        stacks = [Stack("", "", template_file, Mock(), template_dict)]
        invoke_context._get_stacks = Mock()
        invoke_context._get_stacks.return_value = stacks

        env_vars_value = "env_vars_value"
        invoke_context._get_env_vars_value = Mock()
        invoke_context._get_env_vars_value.return_value = env_vars_value

        log_file_handle = "handle"
        invoke_context._setup_log_file = Mock()
        invoke_context._setup_log_file.return_value = log_file_handle

        debug_context_mock = Mock()
        invoke_context._get_debug_context = Mock()
        invoke_context._get_debug_context.return_value = debug_context_mock

        container_manager_mock = Mock()

        ContainerManagerMock.return_value = container_manager_mock

        # Call Enter method manually for testing purposes
        result = invoke_context.__enter__()
        self.assertTrue(result is invoke_context, "__enter__() must return self")

        self.assertEqual(invoke_context._function_provider, function_provider)
        self.assertEqual(invoke_context._env_vars_value, env_vars_value)
        self.assertEqual(invoke_context._log_file_handle, log_file_handle)
        self.assertEqual(invoke_context._debug_context, debug_context_mock)
        self.assertEqual(invoke_context._container_manager, container_manager_mock)
        self.assertEqual(invoke_context._containers_mode, ContainersMode.WARM)
        self.assertEqual(invoke_context._containers_initializing_mode, ContainersInitializationMode.EAGER)
        self.assertEqual(invoke_context._invoke_images, {None: "image"})

        invoke_context._get_stacks.assert_called_once()
        RefreshableSamFunctionProviderMock.assert_called_with(
            stacks, parameter_overrides, global_parameter_overrides, True, language_extensions_enabled=False
        )
        self.assertEqual(invoke_context._global_parameter_overrides, global_parameter_overrides)
        self.assertEqual(invoke_context._get_env_vars_value.call_count, 2)
        self.assertEqual(invoke_context._get_env_vars_value.call_args_list, [call(env_vars_file), call(None)])
        invoke_context._setup_log_file.assert_called_with(log_file)
        invoke_context._get_debug_context.assert_called_once_with(
            None, "args", "path-to-debugger", "env_vars_value", None
        )
        ContainerManagerMock.assert_called_once_with(
            docker_network_id="network", skip_pull_image=True, do_shutdown_event=True
        )
        _initialize_all_functions_containers_mock.assert_called_once_with()

    @patch("samcli.commands.local.cli_common.invoke_context.ContainerManager")
    @patch("samcli.commands.local.cli_common.invoke_context.RefreshableSamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_must_set_debug_function_if_warm_containers_enabled_no_debug_function_provided_and_template_contains_one_function(
        self, _add_account_id_to_global_mock, RefreshableSamFunctionProviderMock, ContainerManagerMock
    ):
        function_provider = Mock()
        function = Mock(
            functionname="function_name",
            handler="app.handler",
            runtime="test",
            packagetype=ZIP,
            inlinecode=None,
            durable_config=None,
        )
        function_provider.functions = {"function_name": function}
        function_provider.get_all.return_value = [function]
        RefreshableSamFunctionProviderMock.return_value = function_provider

        template_file = "template_file"
        env_vars_file = "env_vars_file"
        container_env_vars_file = "container_env_vars_file"
        log_file = "log_file"
        parameter_overrides = {}
        global_parameter_overrides = {"AWS::Region": "region"}

        invoke_context = InvokeContext(
            template_file=template_file,
            function_identifier="id",
            env_vars_file=env_vars_file,
            docker_volume_basedir="volumedir",
            docker_network="network",
            log_file=log_file,
            skip_pull_image=True,
            debug_ports=[1111],
            debugger_path="path-to-debugger",
            container_env_vars_file=container_env_vars_file,
            debug_args="args",
            parameter_overrides=parameter_overrides,
            aws_region="region",
            aws_profile="profile",
            warm_container_initialization_mode=ContainersInitializationMode.EAGER.value,
            debug_function="",
            shutdown=True,
            invoke_images={None: "image"},
        )

        _initialize_all_functions_containers_mock = Mock()
        invoke_context._initialize_all_functions_containers = _initialize_all_functions_containers_mock

        template_dict = "template_dict"
        stacks = [Stack("", "", template_file, Mock(), template_dict)]
        invoke_context._get_stacks = Mock()
        invoke_context._get_stacks.return_value = stacks

        invoke_context._get_env_vars_value = Mock(side_effect=["Env var value", "Debug env var value"])

        log_file_handle = "handle"
        invoke_context._setup_log_file = Mock()
        invoke_context._setup_log_file.return_value = log_file_handle

        debug_context_mock = Mock()
        invoke_context._get_debug_context = Mock()
        invoke_context._get_debug_context.return_value = debug_context_mock

        container_manager_mock = Mock()

        ContainerManagerMock.return_value = container_manager_mock

        # Call Enter method manually for testing purposes
        result = invoke_context.__enter__()
        self.assertTrue(result is invoke_context, "__enter__() must return self")

        self.assertEqual(invoke_context._function_provider, function_provider)
        self.assertEqual(invoke_context._env_vars_value, "Env var value")
        self.assertEqual(invoke_context._container_env_vars_value, "Debug env var value")
        self.assertEqual(invoke_context._log_file_handle, log_file_handle)
        self.assertEqual(invoke_context._debug_context, debug_context_mock)
        self.assertEqual(invoke_context._container_manager, container_manager_mock)
        self.assertEqual(invoke_context._containers_mode, ContainersMode.WARM)
        self.assertEqual(invoke_context._containers_initializing_mode, ContainersInitializationMode.EAGER)
        self.assertEqual(invoke_context._invoke_images, {None: "image"})

        invoke_context._get_stacks.assert_called_once()
        RefreshableSamFunctionProviderMock.assert_called_with(
            stacks, parameter_overrides, global_parameter_overrides, True, language_extensions_enabled=False
        )
        self.assertEqual(invoke_context._global_parameter_overrides, global_parameter_overrides)
        self.assertEqual(invoke_context._get_env_vars_value.call_count, 2)
        self.assertEqual(
            invoke_context._get_env_vars_value.call_args_list, [call("env_vars_file"), call("container_env_vars_file")]
        )
        invoke_context._setup_log_file.assert_called_with(log_file)
        invoke_context._get_debug_context.assert_called_once_with(
            [1111], "args", "path-to-debugger", "Debug env var value", "function_name"
        )
        ContainerManagerMock.assert_called_once_with(
            docker_network_id="network", skip_pull_image=True, do_shutdown_event=True
        )
        _initialize_all_functions_containers_mock.assert_called_once_with()

    @patch("samcli.commands.local.cli_common.invoke_context.ContainerManager")
    @patch("samcli.commands.local.cli_common.invoke_context.RefreshableSamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_no_container_will_be_initialized_if_lazy_containers_is_enabled(
        self, _add_account_id_to_global_mock, RefreshableSamFunctionProviderMock, ContainerManagerMock
    ):
        function_provider = Mock()
        function_provider.get_all.return_value = [
            Mock(
                functionname="function_name",
                handler="app.handler",
                runtime="test",
                packagetype=ZIP,
                inlinecode=None,
                durable_config=None,
            )
        ]

        RefreshableSamFunctionProviderMock.return_value = function_provider

        template_file = "template_file"
        env_vars_file = "env_vars_file"
        log_file = "log_file"
        parameter_overrides = {}
        global_parameter_overrides = {"AWS::Region": "region"}

        invoke_context = InvokeContext(
            template_file=template_file,
            function_identifier="id",
            env_vars_file=env_vars_file,
            docker_volume_basedir="volumedir",
            docker_network="network",
            log_file=log_file,
            skip_pull_image=True,
            debug_ports=[1111],
            debugger_path="path-to-debugger",
            debug_args="args",
            parameter_overrides=parameter_overrides,
            aws_region="region",
            aws_profile="profile",
            warm_container_initialization_mode=ContainersInitializationMode.LAZY.value,
            debug_function="debug_function",
            shutdown=True,
            invoke_images={None: "image"},
        )

        template_dict = "template_dict"
        stacks = [Stack("", "", template_file, Mock(), template_dict)]
        invoke_context._get_stacks = Mock()
        invoke_context._get_stacks.return_value = stacks

        env_vars_value = "env_vars_value"
        invoke_context._get_env_vars_value = Mock()
        invoke_context._get_env_vars_value.return_value = env_vars_value

        log_file_handle = "handle"
        invoke_context._setup_log_file = Mock()
        invoke_context._setup_log_file.return_value = log_file_handle

        debug_context_mock = Mock()
        invoke_context._get_debug_context = Mock()
        invoke_context._get_debug_context.return_value = debug_context_mock

        container_manager_mock = Mock()

        ContainerManagerMock.return_value = container_manager_mock

        # Call Enter method manually for testing purposes
        result = invoke_context.__enter__()
        self.assertTrue(result is invoke_context, "__enter__() must return self")

        self.assertEqual(invoke_context._function_provider, function_provider)
        self.assertEqual(invoke_context._env_vars_value, env_vars_value)
        self.assertEqual(invoke_context._log_file_handle, log_file_handle)
        self.assertEqual(invoke_context._debug_context, debug_context_mock)
        self.assertEqual(invoke_context._container_manager, container_manager_mock)
        self.assertEqual(invoke_context._containers_mode, ContainersMode.WARM)
        self.assertEqual(invoke_context._containers_initializing_mode, ContainersInitializationMode.LAZY)
        self.assertEqual(invoke_context._invoke_images, {None: "image"})

        invoke_context._get_stacks.assert_called_once()
        RefreshableSamFunctionProviderMock.assert_called_with(
            stacks, parameter_overrides, global_parameter_overrides, True, language_extensions_enabled=False
        )
        self.assertEqual(invoke_context._global_parameter_overrides, global_parameter_overrides)
        self.assertEqual(invoke_context._get_env_vars_value.call_count, 2)
        self.assertEqual(invoke_context._get_env_vars_value.call_args_list, [call(env_vars_file), call(None)])
        invoke_context._setup_log_file.assert_called_with(log_file)
        invoke_context._get_debug_context.assert_called_once_with(
            [1111], "args", "path-to-debugger", "env_vars_value", "debug_function"
        )
        ContainerManagerMock.assert_called_once_with(
            docker_network_id="network", skip_pull_image=True, do_shutdown_event=True
        )

    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    def test_must_use_container_manager_to_check_docker_connectivity(self, SamFunctionProviderMock):
        invoke_context = InvokeContext("template-file")

        invoke_context._get_stacks = Mock()
        invoke_context._get_stacks.return_value = [Mock()]
        invoke_context._get_env_vars_value = Mock()
        invoke_context._setup_log_file = Mock()
        invoke_context._get_debug_context = Mock()

        container_manager_mock = Mock()
        invoke_context._get_container_manager = Mock()
        invoke_context._get_container_manager.return_value = container_manager_mock

        # This should succeed with our mocked container runtime availability
        invoke_context.__enter__()

    @parameterized.expand(
        [
            (
                "Windows",
                "Running AWS SAM projects locally requires a container runtime. Do you have Docker installed and running?",
            ),
            (
                "Darwin",
                "Running AWS SAM projects locally requires a container runtime. Do you have Docker or Finch installed and running?",
            ),
            (
                "Linux",
                "Running AWS SAM projects locally requires a container runtime. Do you have Docker or Finch installed and running?",
            ),
        ]
    )
    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch(
        "samcli.local.docker.container_client_factory.ContainerClientFactory.get_admin_container_preference",
        return_value=None,
    )
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    def test_must_raise_if_docker_is_not_reachable(
        self,
        platform_name,
        expected_message,
        SamFunctionProviderMock,
        mock_platform,
        mock_get_validated_client,
    ):
        mock_platform.return_value = platform_name
        # Mock the get_validated_container_client to raise ContainerNotReachableException
        mock_get_validated_client.side_effect = ContainerNotReachableException(expected_message)

        invoke_context = InvokeContext("template-file")

        invoke_context._get_stacks = Mock()
        invoke_context._get_stacks.return_value = [Mock()]
        invoke_context._get_env_vars_value = Mock()
        invoke_context._setup_log_file = Mock()
        invoke_context._get_debug_context = Mock()

        with self.assertRaises(ContainerNotReachableException) as ex_ctx:
            invoke_context.__enter__()

        self.assertEqual(expected_message, str(ex_ctx.exception))

    @patch("samcli.commands.local.cli_common.invoke_context.SamLocalStackProvider.get_stacks")
    def test_must_raise_if_template_cannot_be_parsed(self, get_buildable_stacks_mock):
        invoke_context = InvokeContext("template-file")

        get_buildable_stacks_mock.side_effect = TemplateFailedParsingException("")
        with self.assertRaises(TemplateFailedParsingException) as ex_ctx:
            invoke_context.__enter__()

    @parameterized.expand(
        [
            (None, "/my/cool/path", True),
            ("LAZY", "/my/cool/path", True),
            (None, None, False),
        ]
    )
    @patch("samcli.lib.providers.sam_function_provider.SamFunctionProvider._extract_functions")
    @patch("samcli.lib.utils.file_observer.SingletonFileObserver.start")
    def test_docker_volume_basedir_set_use_raw_codeuri(
        self, container_mode, docker_volume_basedir, expected, observer_mock, extract_func_mock
    ):
        invoke_context = InvokeContext(
            "template",
            warm_container_initialization_mode=container_mode,
            docker_volume_basedir=docker_volume_basedir,
            shutdown=True,
        )

        invoke_context._initialize_all_functions_containers = Mock()
        invoke_context._get_container_manager = Mock(return_value=Mock())
        invoke_context._get_debug_context = Mock(return_value=Mock())
        invoke_context._get_stacks = Mock(return_value=[])

        invoke_context.__enter__()

        extract_func_mock.assert_called_with([], expected, False, False, None)

    @patch("samcli.commands.local.cli_common.invoke_context.ContainerManager")
    @patch("samcli.commands.local.cli_common.invoke_context.RefreshableSamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_no_watch_passed_through_to_provider_when_warm_containers_enabled(
        self, _add_account_id_to_global_mock, RefreshableSamFunctionProviderMock, ContainerManagerMock
    ):
        function_provider = Mock()
        function_provider.get_all.return_value = []
        function_provider.functions = {}
        RefreshableSamFunctionProviderMock.return_value = function_provider

        invoke_context = InvokeContext(
            template_file="template_file",
            warm_container_initialization_mode=ContainersInitializationMode.LAZY.value,
            no_watch=True,
        )

        invoke_context._get_stacks = Mock(return_value=[])
        invoke_context._get_env_vars_value = Mock()
        invoke_context._setup_log_file = Mock()
        invoke_context._get_debug_context = Mock()

        invoke_context.__enter__()

        # no_watch should be forwarded as a kwarg only when warm containers is set
        _, kwargs = RefreshableSamFunctionProviderMock.call_args
        self.assertEqual(kwargs.get("no_watch"), True)
        self.assertTrue(invoke_context._no_watch)

    @patch("samcli.commands.local.cli_common.invoke_context.ContainerManager")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_no_watch_ignored_with_warning_when_warm_containers_disabled(
        self, _add_account_id_to_global_mock, SamFunctionProviderMock, ContainerManagerMock
    ):
        function_provider = Mock()
        function_provider.get_all.return_value = []
        function_provider.functions = {}
        SamFunctionProviderMock.return_value = function_provider

        invoke_context = InvokeContext(
            template_file="template_file",
            no_watch=True,  # without warm containers => should be ignored
        )

        invoke_context._get_stacks = Mock(return_value=[])
        invoke_context._get_env_vars_value = Mock()
        invoke_context._setup_log_file = Mock()
        invoke_context._get_debug_context = Mock()

        with self.assertLogs("samcli.commands.local.cli_common.invoke_context", level="WARNING") as log_ctx:
            invoke_context.__enter__()

        # The cold-mode SamFunctionProvider must NOT receive no_watch (it doesn't accept it)
        _, kwargs = SamFunctionProviderMock.call_args
        self.assertNotIn("no_watch", kwargs)
        # Internal flag is reset to avoid downstream effects
        self.assertFalse(invoke_context._no_watch)
        # And we surface a warning to the user
        self.assertTrue(any("--no-watch" in msg and "warm-containers" in msg for msg in log_ctx.output))


class TestInvokeContext_initialize_all_functions_containers(TestCase):
    """
    The eager warm-container path wraps failures in a generic message. Exceptions that name the
    flag the user has to change must survive it instead, and must still release what was created.
    """

    def _context_failing_with(self, exception, AsyncContextMock):
        AsyncContextMock.return_value.run_async.side_effect = exception
        context = InvokeContext(template_file="template")
        context._function_provider = Mock()
        context._function_provider.get_all.return_value = []
        context._clean_running_containers_and_related_resources = Mock()
        return context

    @parameterized.expand(
        [
            (PortAlreadyInUse("port 3001 is in use"),),
            (ContainerNotStartableException("pass --container-host-interface"),),
        ]
    )
    @patch("samcli.commands.local.cli_common.invoke_context.AsyncContext")
    def test_actionable_exceptions_are_not_wrapped(self, exception, AsyncContextMock):
        context = self._context_failing_with(exception, AsyncContextMock)

        with self.assertRaises(type(exception)) as raised:
            context._initialize_all_functions_containers()

        self.assertIs(raised.exception, exception)
        context._clean_running_containers_and_related_resources.assert_called_once_with()

    @patch("samcli.commands.local.cli_common.invoke_context.AsyncContext")
    def test_other_exceptions_are_still_wrapped(self, AsyncContextMock):
        context = self._context_failing_with(ValueError("something else"), AsyncContextMock)

        with self.assertRaises(ContainersInitializationException):
            context._initialize_all_functions_containers()

        context._clean_running_containers_and_related_resources.assert_called_once_with()


class TestInvokeContextContainerNetworkingWarnings(TestCase):
    LOGGER_NAME = "samcli.commands.local.cli_common.invoke_context"

    @parameterized.expand(
        [
            ("127.0.0.1", True),
            ("127.0.0.53", True),
            ("::1", True),
            ("0.0.0.0", False),
            ("172.17.0.1", False),
        ]
    )
    def test_resolves_to_loopback_for_addresses(self, host, expected):
        self.assertEqual(InvokeContext._resolves_to_loopback(host), expected)

    @patch("samcli.commands.local.cli_common.invoke_context.socket.getaddrinfo")
    def test_resolves_to_loopback_resolves_hostnames(self, getaddrinfo_mock):
        getaddrinfo_mock.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
        self.assertTrue(InvokeContext._resolves_to_loopback("localhost"))
        getaddrinfo_mock.assert_called_once_with("localhost", None)

    @patch("samcli.commands.local.cli_common.invoke_context.socket.getaddrinfo")
    def test_resolves_to_loopback_resolves_ipv6_only_hostnames(self, getaddrinfo_mock):
        # gethostbyname resolves IPv4 only, so an IPv6-only name used to look unresolvable
        # and get reported as non-loopback.
        getaddrinfo_mock.return_value = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 0, 0, 0))]
        self.assertTrue(InvokeContext._resolves_to_loopback("ip6-localhost"))

    @patch("samcli.commands.local.cli_common.invoke_context.socket.getaddrinfo")
    def test_resolves_to_loopback_ignores_unparsable_addresses(self, getaddrinfo_mock):
        getaddrinfo_mock.return_value = [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("not-an-address", 0, 0, 0)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1%eth0", 0, 0, 3)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
        ]
        self.assertTrue(InvokeContext._resolves_to_loopback("mixed.example"))

    @patch("samcli.commands.local.cli_common.invoke_context.socket.getaddrinfo")
    def test_resolves_to_loopback_is_false_for_routable_hostname(self, getaddrinfo_mock):
        getaddrinfo_mock.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 0)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 0, 0, 0)),
        ]
        self.assertFalse(InvokeContext._resolves_to_loopback("service.internal"))

    @patch("samcli.commands.local.cli_common.invoke_context.socket.getaddrinfo")
    def test_resolves_to_loopback_is_false_for_unresolvable_hostname(self, getaddrinfo_mock):
        getaddrinfo_mock.side_effect = OSError("name or service not known")
        self.assertFalse(InvokeContext._resolves_to_loopback("host.docker.internal"))

    def test_resolves_to_loopback_is_false_for_unencodable_hostname(self):
        # getaddrinfo encodes the name with the idna codec first, which raises UnicodeError
        # (a ValueError, not an OSError) for a label over 63 characters. A malformed flag
        # value must not escape a check whose only job is to emit a warning.
        self.assertFalse(InvokeContext._resolves_to_loopback("a" * 64))

    def test_warns_when_container_host_cannot_reach_loopback_bound_port(self):
        context = InvokeContext(
            template_file="template",
            container_host="host.docker.internal",
            container_host_interface="127.0.0.1",
        )

        # Patch getaddrinfo around the call only. Constructing InvokeContext resolves the
        # account id through botocore, which calls socket.getaddrinfo itself (with four
        # positional arguments) when it probes IMDS, so a patch covering the constructor
        # breaks depending on whether the machine running the tests has credentials.
        with patch(
            "samcli.commands.local.cli_common.invoke_context.socket.getaddrinfo",
            side_effect=OSError("name or service not known"),
        ):
            with self.assertLogs(self.LOGGER_NAME, level="WARNING") as log_ctx:
                context._warn_on_unusable_container_networking()

        self.assertTrue(
            any(
                "--container-host-interface" in message and "host.docker.internal" in message
                for message in log_ctx.output
            )
        )
        # SAM CLI drives Docker or Finch, so the advice must not be worded for one engine.
        # The "host.docker.internal" above is the user's own flag value, not our prose.
        self.assertFalse(any("Docker daemon" in message or "Docker host" in message for message in log_ctx.output))
        # Nor may it promise the invoke WILL fail. Whether a loopback-bound port is reachable
        # through the container host depends on the engine, and this combination is what
        # --container-host's own help suggests for macOS, where it can work.
        self.assertFalse(any("will time out" in message for message in log_ctx.output))
        self.assertTrue(any("If invocations time out" in message for message in log_ctx.output))

    @parameterized.expand(
        [
            # The default configuration: SAM CLI and the daemon share a loopback interface.
            ("localhost", "127.0.0.1"),
            # Already publishing somewhere the given container host can reach.
            ("host.docker.internal", "0.0.0.0"),
            # Nothing to check when the flags are not supplied.
            (None, None),
        ]
    )
    def test_does_not_warn_for_usable_configurations(self, container_host, container_host_interface):
        context = InvokeContext(
            template_file="template",
            container_host=container_host,
            container_host_interface=container_host_interface,
        )

        # Both patches cover the call only, never the constructor: InvokeContext resolves the
        # account id through botocore, which both logs warnings of its own and calls
        # socket.getaddrinfo (with four positional arguments) when it probes IMDS.
        def fake_getaddrinfo(host, *_args, **_kwargs):
            address = "127.0.0.1" if host == "localhost" else "10.0.0.5"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]

        with patch(
            "samcli.commands.local.cli_common.invoke_context.socket.getaddrinfo",
            side_effect=fake_getaddrinfo,
        ):
            with patch("samcli.commands.local.cli_common.invoke_context.LOG") as log_mock:
                context._warn_on_unusable_container_networking()

        log_mock.warning.assert_not_called()

    def test_warns_that_docker_network_host_is_ignored(self):
        context = InvokeContext(template_file="template", docker_network="host")

        with self.assertLogs(self.LOGGER_NAME, level="WARNING") as log_ctx:
            context._warn_on_unusable_container_networking()

        self.assertTrue(any("--docker-network host" in message for message in log_ctx.output))

    def test_does_not_warn_for_user_defined_docker_network(self):
        context = InvokeContext(template_file="template", docker_network="my_compose_network")

        with patch("samcli.commands.local.cli_common.invoke_context.LOG") as log_mock:
            context._warn_on_unusable_container_networking()

        log_mock.warning.assert_not_called()

    @patch("samcli.commands.local.cli_common.invoke_context.ContainerManager")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_warning_is_emitted_from_enter(
        self, _add_account_id_to_global_mock, SamFunctionProviderMock, ContainerManagerMock
    ):
        function_provider = Mock()
        function_provider.get_all.return_value = []
        function_provider.functions = {}
        SamFunctionProviderMock.return_value = function_provider

        invoke_context = InvokeContext(template_file="template_file", docker_network="host")
        invoke_context._get_stacks = Mock(return_value=[])
        invoke_context._get_env_vars_value = Mock()
        invoke_context._setup_log_file = Mock()
        invoke_context._get_debug_context = Mock()

        with self.assertLogs(self.LOGGER_NAME, level="WARNING") as log_ctx:
            invoke_context.__enter__()

        self.assertTrue(any("--docker-network host" in message for message in log_ctx.output))


class TestInvokeContext__exit__(TestCase):
    def test_must_close_opened_logfile(self):
        context = InvokeContext(template_file="template")
        handle_mock = Mock()
        context._log_file_handle = handle_mock

        # Mock lambda runtime for durable cleanup
        runtime_mock = Mock()
        context._lambda_runtimes = {context._containers_mode: runtime_mock}

        context.__exit__()

        handle_mock.close.assert_called_with()
        self.assertIsNone(context._log_file_handle)
        runtime_mock.clean_runtime_containers.assert_called_once()

    def test_must_ignore_if_handle_is_absent(self):
        context = InvokeContext(template_file="template")
        context._log_file_handle = None

        # Mock lambda runtime for durable cleanup
        runtime_mock = Mock()
        context._lambda_runtimes = {context._containers_mode: runtime_mock}

        context.__exit__()

        self.assertIsNone(context._log_file_handle)
        runtime_mock.clean_runtime_containers.assert_called_once()

    def test_must_cleanup_durable_containers(self):
        context = InvokeContext(template_file="template")

        # Mock lambda runtime
        runtime_mock = Mock()
        context._lambda_runtimes = {context._containers_mode: runtime_mock}

        context.__exit__()

        # Verify runtime containers cleanup method was called
        runtime_mock.clean_runtime_containers.assert_called_once()


class TestInvokeContextAsContextManager(TestCase):
    """
    Must be able to use the class as a context manager
    """

    @patch.object(InvokeContext, "__enter__")
    @patch.object(InvokeContext, "__exit__")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_must_work_in_with_statement(self, _add_account_id_to_global_mock, ExitMock, EnterMock):
        context_obj = Mock()
        EnterMock.return_value = context_obj

        with InvokeContext(
            template_file="template_file",
            function_identifier="id",
            env_vars_file="env_vars_file",
            docker_volume_basedir="volumedir",
            docker_network="network",
            log_file="log_file",
            skip_pull_image=True,
            debug_ports=[1111],
            debugger_path="path-to-debugger",
            debug_args="args",
            aws_profile="profile",
            invoke_images={None: "image"},
        ) as context:
            self.assertEqual(context_obj, context)

        EnterMock.assert_called_with()
        self.assertEqual(1, ExitMock.call_count)


class TestInvokeContext_function_name_property(TestCase):
    def test_must_return_function_name_if_present(self):
        id = "id"
        context = InvokeContext(template_file="template_file", function_identifier=id)

        self.assertEqual(id, context.function_identifier)

    def test_must_return_one_function_from_template(self):
        context = InvokeContext(template_file="template_file")

        function = Mock()
        function.name = "myname"
        context._function_provider = Mock()
        context._function_provider.get_all.return_value = [function]  # Provider returns only one function

        self.assertEqual("myname", context.function_identifier)

    def test_must_raise_if_more_than_one_function(self):
        context = InvokeContext(template_file="template_file")

        context._function_provider = Mock()
        context._function_provider.get_all.return_value = [Mock(), Mock(), Mock()]  # Provider returns three functions

        with self.assertRaises(NoFunctionIdentifierProvidedException):
            context.function_identifier


class TestInvokeContext_initialize_all_functions_containers_shared_runtime(TestCase):
    @patch("samcli.commands.local.cli_common.invoke_context.LambdaImage")
    @patch("samcli.commands.local.cli_common.invoke_context.LayerDownloader")
    @patch("samcli.commands.local.cli_common.invoke_context.LambdaRuntime")
    @patch("samcli.commands.local.cli_common.invoke_context.WarmLambdaRuntime")
    @patch("samcli.commands.local.cli_common.invoke_context.LocalLambdaRunner")
    def test_parallel_initialization_shares_one_runtime(
        self, LocalLambdaRunnerMock, WarmLambdaRuntimeMock, LambdaRuntimeMock, LayerDownloaderMock, LambdaImageMock
    ):
        """Every container initialized in parallel must use the same runtime, and so the same durable emulator"""

        def slow_runtime(*args, **kwargs):
            time.sleep(0.05)  # hold open the window in which another thread could create a second runtime
            runtime = Mock()
            runtime.run.return_value = None
            return runtime

        WarmLambdaRuntimeMock.side_effect = slow_runtime
        invoke_context = InvokeContext(template_file="template.yaml", warm_container_initialization_mode="EAGER")
        invoke_context._function_provider = Mock()
        invoke_context._function_provider.get_all.return_value = [Mock() for _ in range(8)]

        invoke_context._initialize_all_functions_containers()

        WarmLambdaRuntimeMock.assert_called_once()
        LocalLambdaRunnerMock.assert_called_once()
        self.assertEqual(invoke_context.lambda_runtime.run.call_count, 8)


class TestInvokeContext_local_lambda_runner(TestCase):
    @patch("samcli.local.lambdafn.runtime.LambdaFunctionObserver")
    @patch("samcli.commands.local.cli_common.invoke_context.LambdaImage")
    @patch("samcli.commands.local.cli_common.invoke_context.LayerDownloader")
    @patch("samcli.commands.local.cli_common.invoke_context.LambdaRuntime")
    @patch("samcli.commands.local.cli_common.invoke_context.LocalLambdaRunner")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_must_create_runner(
        self,
        _add_account_id_to_global_mock,
        SamFunctionProviderMock,
        LocalLambdaMock,
        LambdaRuntimeMock,
        download_layers_mock,
        lambda_image_patch,
        LambdaFunctionObserver_patch,
    ):
        runtime_mock = Mock()
        LambdaRuntimeMock.return_value = runtime_mock

        runner_mock = Mock()
        LocalLambdaMock.return_value = runner_mock

        download_mock = Mock()
        download_layers_mock.return_value = download_mock

        image_mock = Mock()
        lambda_image_patch.return_value = image_mock

        LambdaFunctionObserver_mock = Mock()
        LambdaFunctionObserver_patch.return_value = LambdaFunctionObserver_mock

        cwd = "cwd"
        self.context = InvokeContext(
            template_file="template_file",
            function_identifier="id",
            env_vars_file="env_vars_file",
            docker_volume_basedir="volumedir",
            docker_network="network",
            log_file="log_file",
            skip_pull_image=True,
            force_image_build=True,
            debug_ports=[1111],
            debugger_path="path-to-debugger",
            debug_args="args",
            aws_profile="profile",
            aws_region="region",
            mount_symlinks=True,
            no_mem_limit=True,
        )
        self.context.get_cwd = Mock()
        self.context.get_cwd.return_value = cwd

        self.context._get_stacks = Mock()
        self.context._get_stacks.return_value = [Mock()]
        self.context._get_env_vars_value = Mock()
        self.context._setup_log_file = Mock()
        self.context._get_debug_context = Mock(return_value=None)

        container_manager_mock = Mock()

        self.context._get_container_manager = Mock(return_value=container_manager_mock)

        with self.context:
            result = self.context.local_lambda_runner
            self.assertEqual(result, runner_mock)

            LambdaRuntimeMock.assert_called_with(
                container_manager_mock, image_mock, mount_symlinks=True, no_mem_limit=True, durable_emulator_options=ANY
            )
            lambda_image_patch.assert_called_once_with(download_mock, True, True, invoke_images=None)
            LocalLambdaMock.assert_called_with(
                local_runtime=runtime_mock,
                function_provider=ANY,
                cwd=cwd,
                real_path=ANY,
                debug_context=None,
                env_vars_values=ANY,
                aws_profile="profile",
                aws_region="region",
                container_host=None,
                container_host_interface=None,
                extra_hosts=None,
                container_dns=None,
            )

            result = self.context.local_lambda_runner
            self.assertEqual(result, runner_mock)
            # assert that lambda runner is created only one time, and the cached version used in the second call
            self.assertEqual(LocalLambdaMock.call_count, 1)

    @patch("samcli.commands.local.cli_common.invoke_context.LambdaImage")
    @patch("samcli.commands.local.cli_common.invoke_context.LayerDownloader")
    @patch("samcli.commands.local.cli_common.invoke_context.WarmLambdaRuntime")
    @patch("samcli.commands.local.cli_common.invoke_context.LocalLambdaRunner")
    @patch("samcli.commands.local.cli_common.invoke_context.RefreshableSamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_must_create_runner_using_warm_containers(
        self,
        _add_account_id_to_global_mock,
        RefreshableSamFunctionProviderMock,
        LocalLambdaMock,
        WarmLambdaRuntimeMock,
        download_layers_mock,
        lambda_image_patch,
    ):
        runtime_mock = Mock()
        WarmLambdaRuntimeMock.return_value = runtime_mock

        runner_mock = Mock()
        LocalLambdaMock.return_value = runner_mock

        download_mock = Mock()
        download_layers_mock.return_value = download_mock

        image_mock = Mock()
        lambda_image_patch.return_value = image_mock

        cwd = "cwd"
        self.context = InvokeContext(
            template_file="template_file",
            function_identifier="id",
            env_vars_file="env_vars_file",
            docker_volume_basedir="volumedir",
            docker_network="network",
            log_file="log_file",
            skip_pull_image=True,
            force_image_build=True,
            debug_ports=[1111],
            debugger_path="path-to-debugger",
            debug_args="args",
            aws_profile="profile",
            aws_region="region",
            warm_container_initialization_mode=ContainersInitializationMode.EAGER,
            mount_symlinks=False,
            no_mem_limit=False,
        )
        self.context.get_cwd = Mock()
        self.context.get_cwd.return_value = cwd

        self.context._get_stacks = Mock()
        self.context._get_stacks.return_value = [Mock()]
        self.context._get_env_vars_value = Mock()
        self.context._setup_log_file = Mock()
        self.context._get_debug_context = Mock(return_value=None)

        container_manager_mock = Mock()

        self.context._get_container_manager = Mock(return_value=container_manager_mock)

        with self.context:
            result = self.context.local_lambda_runner
            self.assertEqual(result, runner_mock)

            WarmLambdaRuntimeMock.assert_called_with(
                container_manager_mock,
                image_mock,
                mount_symlinks=False,
                no_mem_limit=False,
                no_watch=False,
                durable_emulator_options=ANY,
            )
            lambda_image_patch.assert_called_once_with(download_mock, True, True, invoke_images=None)
            LocalLambdaMock.assert_called_with(
                local_runtime=runtime_mock,
                function_provider=ANY,
                cwd=cwd,
                real_path=ANY,
                debug_context=None,
                env_vars_values=ANY,
                aws_profile="profile",
                aws_region="region",
                container_host=None,
                container_host_interface=None,
                extra_hosts=None,
                container_dns=None,
            )

            result = self.context.local_lambda_runner
            self.assertEqual(result, runner_mock)
            # assert that lambda runner is created only one time, and the cached version used in the second call
            self.assertEqual(LocalLambdaMock.call_count, 1)

    @patch("samcli.local.lambdafn.runtime.LambdaFunctionObserver")
    @patch("samcli.commands.local.cli_common.invoke_context.LambdaImage")
    @patch("samcli.commands.local.cli_common.invoke_context.LayerDownloader")
    @patch("samcli.commands.local.cli_common.invoke_context.LambdaRuntime")
    @patch("samcli.commands.local.cli_common.invoke_context.LocalLambdaRunner")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_must_create_runner_with_container_host_option(
        self,
        _add_account_id_to_global_mock,
        SamFunctionProviderMock,
        LocalLambdaMock,
        LambdaRuntimeMock,
        download_layers_mock,
        lambda_image_patch,
        LambdaFunctionObserver_patch,
    ):
        runtime_mock = Mock()
        LambdaRuntimeMock.return_value = runtime_mock

        runner_mock = Mock()
        LocalLambdaMock.return_value = runner_mock

        download_mock = Mock()
        download_layers_mock.return_value = download_mock

        image_mock = Mock()
        lambda_image_patch.return_value = image_mock

        LambdaFunctionObserver_mock = Mock()
        LambdaFunctionObserver_patch.return_value = LambdaFunctionObserver_mock

        cwd = "cwd"
        self.context = InvokeContext(
            template_file="template_file",
            function_identifier="id",
            env_vars_file="env_vars_file",
            docker_volume_basedir="volumedir",
            docker_network="network",
            log_file="log_file",
            skip_pull_image=True,
            force_image_build=True,
            debug_ports=[1111],
            debugger_path="path-to-debugger",
            debug_args="args",
            aws_profile="profile",
            aws_region="region",
            container_host="abcdef",
            container_host_interface="192.168.100.101",
            mount_symlinks=False,
            no_mem_limit=False,
        )
        self.context.get_cwd = Mock()
        self.context.get_cwd.return_value = cwd

        self.context._get_stacks = Mock()
        self.context._get_stacks.return_value = [Mock()]
        self.context._get_env_vars_value = Mock()
        self.context._setup_log_file = Mock()
        self.context._get_debug_context = Mock(return_value=None)

        container_manager_mock = Mock()

        self.context._get_container_manager = Mock(return_value=container_manager_mock)

        with self.context:
            result = self.context.local_lambda_runner
            self.assertEqual(result, runner_mock)

            LambdaRuntimeMock.assert_called_with(
                container_manager_mock,
                image_mock,
                mount_symlinks=False,
                no_mem_limit=False,
                durable_emulator_options=ANY,
            )
            lambda_image_patch.assert_called_once_with(download_mock, True, True, invoke_images=None)
            LocalLambdaMock.assert_called_with(
                local_runtime=runtime_mock,
                function_provider=ANY,
                cwd=cwd,
                real_path=ANY,
                debug_context=None,
                env_vars_values=ANY,
                aws_profile="profile",
                aws_region="region",
                container_host="abcdef",
                container_host_interface="192.168.100.101",
                extra_hosts=None,
                container_dns=None,
            )

            result = self.context.local_lambda_runner
            self.assertEqual(result, runner_mock)
            # assert that lambda runner is created only one time, and the cached version used in the second call
            self.assertEqual(LocalLambdaMock.call_count, 1)

    @patch("samcli.local.lambdafn.runtime.LambdaFunctionObserver")
    @patch("samcli.commands.local.cli_common.invoke_context.LambdaImage")
    @patch("samcli.commands.local.cli_common.invoke_context.LayerDownloader")
    @patch("samcli.commands.local.cli_common.invoke_context.LambdaRuntime")
    @patch("samcli.commands.local.cli_common.invoke_context.LocalLambdaRunner")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_must_create_runner_with_extra_hosts_option(
        self,
        _add_account_id_to_global_mock,
        SamFunctionProviderMock,
        LocalLambdaMock,
        LambdaRuntimeMock,
        download_layers_mock,
        lambda_image_patch,
        LambdaFunctionObserver_patch,
    ):
        runtime_mock = Mock()
        LambdaRuntimeMock.return_value = runtime_mock

        runner_mock = Mock()
        LocalLambdaMock.return_value = runner_mock

        download_mock = Mock()
        download_layers_mock.return_value = download_mock

        image_mock = Mock()
        lambda_image_patch.return_value = image_mock

        LambdaFunctionObserver_mock = Mock()
        LambdaFunctionObserver_patch.return_value = LambdaFunctionObserver_mock

        cwd = "cwd"
        self.context = InvokeContext(
            template_file="template_file",
            function_identifier="id",
            env_vars_file="env_vars_file",
            docker_volume_basedir="volumedir",
            docker_network="network",
            log_file="log_file",
            skip_pull_image=True,
            force_image_build=True,
            debug_ports=[1111],
            debugger_path="path-to-debugger",
            debug_args="args",
            aws_profile="profile",
            aws_region="region",
            container_host="abcdef",
            add_host={"prod-na.host": "10.11.12.13", "gamma-na.host": "10.22.23.24"},
            mount_symlinks=False,
            no_mem_limit=False,
        )
        self.context.get_cwd = Mock()
        self.context.get_cwd.return_value = cwd

        self.context._get_stacks = Mock()
        self.context._get_stacks.return_value = [Mock()]
        self.context._get_env_vars_value = Mock()
        self.context._setup_log_file = Mock()
        self.context._get_debug_context = Mock(return_value=None)

        container_manager_mock = Mock()

        self.context._get_container_manager = Mock(return_value=container_manager_mock)

        with self.context:
            result = self.context.local_lambda_runner
            self.assertEqual(result, runner_mock)

            LambdaRuntimeMock.assert_called_with(
                container_manager_mock,
                image_mock,
                mount_symlinks=False,
                no_mem_limit=False,
                durable_emulator_options=ANY,
            )
            lambda_image_patch.assert_called_once_with(download_mock, True, True, invoke_images=None)
            LocalLambdaMock.assert_called_with(
                local_runtime=runtime_mock,
                function_provider=ANY,
                cwd=cwd,
                real_path=ANY,
                debug_context=None,
                env_vars_values=ANY,
                aws_profile="profile",
                aws_region="region",
                container_host="abcdef",
                container_host_interface=None,
                extra_hosts={
                    "prod-na.host": "10.11.12.13",
                    "gamma-na.host": "10.22.23.24",
                },
                container_dns=None,
            )

            result = self.context.local_lambda_runner
            self.assertEqual(result, runner_mock)
            # assert that lambda runner is created only one time, and the cached version used in the second call
            self.assertEqual(LocalLambdaMock.call_count, 1)

    @patch("samcli.local.lambdafn.runtime.LambdaFunctionObserver")
    @patch("samcli.commands.local.cli_common.invoke_context.LambdaImage")
    @patch("samcli.commands.local.cli_common.invoke_context.LayerDownloader")
    @patch("samcli.commands.local.cli_common.invoke_context.LambdaRuntime")
    @patch("samcli.commands.local.cli_common.invoke_context.LocalLambdaRunner")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_must_create_runner_with_invoke_image_option(
        self,
        _add_account_id_to_global_mock,
        SamFunctionProviderMock,
        LocalLambdaMock,
        LambdaRuntimeMock,
        download_layers_mock,
        lambda_image_patch,
        LambdaFunctionObserver_patch,
    ):
        runtime_mock = Mock()
        LambdaRuntimeMock.return_value = runtime_mock

        runner_mock = Mock()
        LocalLambdaMock.return_value = runner_mock

        download_mock = Mock()
        download_layers_mock.return_value = download_mock

        image_mock = Mock()
        lambda_image_patch.return_value = image_mock

        LambdaFunctionObserver_mock = Mock()
        LambdaFunctionObserver_patch.return_value = LambdaFunctionObserver_mock

        cwd = "cwd"
        self.context = InvokeContext(
            template_file="template_file",
            function_identifier="id",
            env_vars_file="env_vars_file",
            docker_volume_basedir="volumedir",
            docker_network="network",
            log_file="log_file",
            skip_pull_image=True,
            force_image_build=True,
            debug_ports=[1111],
            debugger_path="path-to-debugger",
            debug_args="args",
            aws_profile="profile",
            aws_region="region",
            invoke_images={None: "image"},
            mount_symlinks=False,
            no_mem_limit=False,
        )
        self.context.get_cwd = Mock()
        self.context.get_cwd.return_value = cwd

        self.context._get_stacks = Mock()
        self.context._get_stacks.return_value = [Mock()]
        self.context._get_env_vars_value = Mock()
        self.context._setup_log_file = Mock()
        self.context._get_debug_context = Mock(return_value=None)

        container_manager_mock = Mock()

        self.context._get_container_manager = Mock(return_value=container_manager_mock)

        with self.context:
            result = self.context.local_lambda_runner
            self.assertEqual(result, runner_mock)

            LambdaRuntimeMock.assert_called_with(
                container_manager_mock,
                image_mock,
                mount_symlinks=False,
                no_mem_limit=False,
                durable_emulator_options=ANY,
            )
            lambda_image_patch.assert_called_once_with(download_mock, True, True, invoke_images={None: "image"})
            LocalLambdaMock.assert_called_with(
                local_runtime=runtime_mock,
                function_provider=ANY,
                cwd=cwd,
                real_path=ANY,
                debug_context=None,
                env_vars_values=ANY,
                aws_profile="profile",
                aws_region="region",
                container_host=None,
                container_host_interface=None,
                extra_hosts=None,
                container_dns=None,
            )

            result = self.context.local_lambda_runner
            self.assertEqual(result, runner_mock)
            # assert that lambda runner is created only one time, and the cached version used in the second call
            self.assertEqual(LocalLambdaMock.call_count, 1)


class TestInvokeContext_stdout_property(TestCase):
    @patch.object(InvokeContext, "__exit__")
    @patch("samcli.commands.local.cli_common.invoke_context.osutils.stdout")
    @patch("samcli.commands.local.cli_common.invoke_context.StreamWriter")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    def test_must_enable_auto_flush(self, SamFunctionProviderMock, StreamWriterMock, osutils_stdout_mock, ExitMock):
        context = InvokeContext(template_file="template")

        context._get_stacks = Mock()
        context._get_stacks.return_value = [Mock()]
        context._get_env_vars_value = Mock()
        context._setup_log_file = Mock()

        container_manager_mock = Mock()
        context._get_container_manager = Mock(return_value=container_manager_mock)

        with context:
            context.stdout

        StreamWriterMock.assert_called_once_with(ANY, auto_flush=True)

    @patch.object(InvokeContext, "__exit__")
    @patch("samcli.commands.local.cli_common.invoke_context.osutils.stdout")
    @patch("samcli.commands.local.cli_common.invoke_context.StreamWriter")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    def test_must_use_stdout_if_no_log_file_handle(
        self, SamFunctionProviderMock, StreamWriterMock, osutils_stdout_mock, ExitMock
    ):
        stream_writer_mock = Mock()
        StreamWriterMock.return_value = stream_writer_mock

        stdout_mock = Mock()
        osutils_stdout_mock.return_value = stdout_mock

        context = InvokeContext(template_file="template")

        context._get_stacks = Mock()
        context._get_stacks.return_value = [Mock()]
        context._get_env_vars_value = Mock()
        context._setup_log_file = Mock(return_value=None)

        container_manager_mock = Mock()
        context._get_container_manager = Mock(return_value=container_manager_mock)

        with context:
            stdout = context.stdout

            StreamWriterMock.assert_called_once_with(stdout_mock, ANY)
            self.assertEqual(stream_writer_mock, stdout)

    @patch.object(InvokeContext, "__exit__")
    @patch("samcli.commands.local.cli_common.invoke_context.StreamWriter")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    def test_must_use_log_file_handle(self, SamFunctionProviderMock, StreamWriterMock, ExitMock):
        stream_writer_mock = Mock()
        StreamWriterMock.return_value = stream_writer_mock

        context = InvokeContext(template_file="template")

        context._get_stacks = Mock()
        context._get_stacks.return_value = [Mock()]
        context._get_env_vars_value = Mock()

        log_file_handle_mock = Mock()
        context._setup_log_file = Mock(return_value=log_file_handle_mock)

        container_manager_mock = Mock()
        context._get_container_manager = Mock(return_value=container_manager_mock)

        with context:
            stdout = context.stdout

            StreamWriterMock.assert_called_once_with(log_file_handle_mock, ANY)
            self.assertEqual(stream_writer_mock, stdout)


class TestInvokeContext_stderr_property(TestCase):
    @patch.object(InvokeContext, "__exit__")
    @patch("samcli.commands.local.cli_common.invoke_context.osutils.stderr")
    @patch("samcli.commands.local.cli_common.invoke_context.StreamWriter")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    def test_must_enable_auto_flush(self, SamFunctionProviderMock, StreamWriterMock, osutils_stderr_mock, ExitMock):
        context = InvokeContext(template_file="template", debug_ports=[6000])

        context._get_stacks = Mock()
        context._get_stacks.return_value = [Mock()]
        context._get_env_vars_value = Mock()
        context._setup_log_file = Mock()

        container_manager_mock = Mock()
        context._get_container_manager = Mock(return_value=container_manager_mock)

        with context:
            context.stderr

        StreamWriterMock.assert_called_once_with(ANY, auto_flush=True)

    @patch.object(InvokeContext, "__exit__")
    @patch("samcli.commands.local.cli_common.invoke_context.osutils.stderr")
    @patch("samcli.commands.local.cli_common.invoke_context.StreamWriter")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    def test_must_use_stderr_if_no_log_file_handle(
        self, SamFunctionProviderMock, StreamWriterMock, osutils_stderr_mock, ExitMock
    ):
        stream_writer_mock = Mock()
        StreamWriterMock.return_value = stream_writer_mock

        stderr_mock = Mock()
        osutils_stderr_mock.return_value = stderr_mock

        context = InvokeContext(template_file="template")

        context._get_stacks = Mock()
        context._get_stacks.return_value = [Mock()]
        context._get_env_vars_value = Mock()
        context._setup_log_file = Mock(return_value=None)

        container_manager_mock = Mock()
        context._get_container_manager = Mock(return_value=container_manager_mock)

        with context:
            stderr = context.stderr

            StreamWriterMock.assert_called_once_with(stderr_mock, ANY)
            self.assertEqual(stream_writer_mock, stderr)

    @patch.object(InvokeContext, "__exit__")
    @patch("samcli.commands.local.cli_common.invoke_context.StreamWriter")
    @patch("samcli.commands.local.cli_common.invoke_context.SamFunctionProvider")
    def test_must_use_log_file_handle(self, SamFunctionProviderMock, StreamWriterMock, ExitMock):
        stream_writer_mock = Mock()
        StreamWriterMock.return_value = stream_writer_mock

        context = InvokeContext(template_file="template")

        context._get_stacks = Mock()
        context._get_stacks.return_value = [Mock()]
        context._get_env_vars_value = Mock()

        log_file_handle_mock = Mock()
        context._setup_log_file = Mock(return_value=log_file_handle_mock)

        container_manager_mock = Mock()
        context._get_container_manager = Mock(return_value=container_manager_mock)

        with context:
            stderr = context.stderr

            StreamWriterMock.assert_called_once_with(log_file_handle_mock, ANY)
            self.assertEqual(stream_writer_mock, stderr)


class TestInvokeContextget_cwd(TestCase):
    def test_must_return_template_file_dir_name(self):
        filename = "filename"
        context = InvokeContext(template_file=filename)

        expected = os.path.dirname(os.path.abspath(filename))
        result = context.get_cwd()

        self.assertEqual(result, expected)

    def test_must_return_docker_volume_dir(self):
        filename = "filename"
        context = InvokeContext(template_file=filename, docker_volume_basedir="basedir")

        result = context.get_cwd()
        self.assertEqual(result, "basedir")


class TestInvokeContext_get_env_vars_value(TestCase):
    def test_must_return_if_no_file(self):
        result = InvokeContext._get_env_vars_value(filename=None)
        self.assertIsNone(result, "No value must be returned")

    def test_must_parse_simple_json_file(self):
        filename = "filename"
        file_data = '{"a": "b"}'
        expected = {"a": "b"}

        m = mock_open(read_data=file_data)

        with patch("samcli.commands.local.cli_common.invoke_context.open", m):
            result = InvokeContext._get_env_vars_value(filename)

            self.assertEqual(expected, result)

        m.assert_called_with(filename, "r")

    def test_must_parse_simple_dotenv_file(self):
        """Test parsing a simple .env file with key=value pairs"""

        file_data = "KEY1=value1\nKEY2=value2"
        expected = {"Parameters": {"KEY1": "value1", "KEY2": "value2"}}

        with tempfile.NamedTemporaryFile(mode="w", suffix=".env", delete=False) as f:
            f.write(file_data)
            filename = f.name

        try:
            result = InvokeContext._get_env_vars_value(filename)
            self.assertEqual(expected, result)
        finally:
            os.unlink(filename)

    def test_must_raise_if_failed_to_parse_json_and_dotenv(self):
        """Test that invalid content (neither JSON nor .env) raises exception"""

        file_data = "invalid content that is neither JSON nor valid .env format"

        with tempfile.NamedTemporaryFile(mode="w", suffix=".env", delete=False) as f:
            f.write(file_data)
            filename = f.name

        try:
            with self.assertRaises(InvalidEnvironmentVariablesFileException) as ex_ctx:
                InvokeContext._get_env_vars_value(filename)

            msg = str(ex_ctx.exception)
            self.assertIn("not in valid JSON or .env format", msg)
        finally:
            os.unlink(filename)

    def test_must_raise_if_empty_dotenv_file(self):
        """Test that empty .env file raises exception"""

        file_data = "# Only comments\n\n"

        with tempfile.NamedTemporaryFile(mode="w", suffix=".env", delete=False) as f:
            f.write(file_data)
            filename = f.name

        try:
            with self.assertRaises(InvalidEnvironmentVariablesFileException) as ex_ctx:
                InvokeContext._get_env_vars_value(filename)

            msg = str(ex_ctx.exception)
            self.assertIn("not in valid JSON or .env format", msg)
        finally:
            os.unlink(filename)


class TestInvokeContext_setup_log_file(TestCase):
    def test_must_return_if_file_not_given(self):
        result = InvokeContext._setup_log_file(log_file=None)
        self.assertIsNone(result, "Log file must not be setup")

    def test_must_open_file_for_writing(self):
        filename = "foo"
        m = mock_open()

        with patch("samcli.commands.local.cli_common.invoke_context.open", m):
            InvokeContext._setup_log_file(filename)

        m.assert_called_with(filename, "w", encoding="utf8")


class TestInvokeContext_get_debug_context(TestCase):
    @patch("samcli.commands.local.cli_common.invoke_context.Path")
    def test_debugger_path_not_found(self, pathlib_mock):
        error = OSError()
        error.errno = errno.ENOENT
        pathlib_mock.side_effect = error

        with self.assertRaises(DebugContextException):
            InvokeContext._get_debug_context(
                debug_ports=[1111], debug_args=None, debugger_path="somepath", container_env_vars=None
            )

    @patch("samcli.commands.local.cli_common.invoke_context.Path")
    def test_debugger_path_not_dir(self, pathlib_mock):
        pathlib_path_mock = Mock()
        resolve_path_mock = Mock()
        pathlib_path_mock.resolve.return_value = resolve_path_mock
        resolve_path_mock.is_dir.return_value = False
        pathlib_mock.return_value = pathlib_path_mock

        with self.assertRaises(DebugContextException):
            InvokeContext._get_debug_context(
                debug_ports=1111, debug_args=None, debugger_path="somepath", container_env_vars=None
            )

    def test_no_debug_port(self):
        debug_context = InvokeContext._get_debug_context(None, None, None, {})

        self.assertEqual(debug_context.debugger_path, None)
        self.assertEqual(debug_context.debug_ports, None)
        self.assertEqual(debug_context.debug_args, None)
        self.assertEqual(debug_context.container_env_vars, {})

    @patch("samcli.commands.local.cli_common.invoke_context.Path")
    def test_non_path_not_found_oserror_is_thrown(self, pathlib_mock):
        pathlib_mock.side_effect = OSError()

        with self.assertRaises(OSError):
            InvokeContext._get_debug_context(
                debug_ports=1111, debug_args=None, debugger_path="somepath", container_env_vars=None
            )

    @patch("samcli.commands.local.cli_common.invoke_context.DebugContext")
    def test_debug_port_given_without_debugger_path(self, debug_context_mock):
        debug_context_mock.return_value = "I am the DebugContext"
        debug_context = InvokeContext._get_debug_context(
            debug_ports=1111, debug_args=None, debugger_path=None, container_env_vars={"env": "var"}
        )

        self.assertEqual(debug_context, "I am the DebugContext")
        debug_context_mock.assert_called_once_with(
            debug_ports=1111,
            debug_args=None,
            debugger_path=None,
            debug_function=None,
            container_env_vars={"env": "var"},
        )

    @patch("samcli.commands.local.cli_common.invoke_context.Path")
    def test_debug_port_not_specified(self, pathlib_mock):
        pathlib_path_mock = Mock()
        pathlib_mock.return_value = pathlib_path_mock

        debug_context = InvokeContext._get_debug_context(
            debug_ports=None, debug_args=None, debugger_path="somepath", container_env_vars=None
        )
        self.assertEqual(None, debug_context.debug_ports)

    @patch("samcli.commands.local.cli_common.invoke_context.Path")
    def test_container_env_vars_specified(self, pathlib_mock):
        pathlib_path_mock = Mock()
        pathlib_mock.return_value = pathlib_path_mock

        debug_context = InvokeContext._get_debug_context(
            debug_ports=1111, debug_args=None, debugger_path="somepath", container_env_vars={"env": "var"}
        )
        self.assertEqual({"env": "var"}, debug_context.container_env_vars)
        self.assertEqual(1111, debug_context.debug_ports)

    @patch("samcli.commands.local.cli_common.invoke_context.Path")
    def test_debug_port_single_value_int(self, pathlib_mock):
        pathlib_path_mock = Mock()
        pathlib_mock.return_value = pathlib_path_mock

        debug_context = InvokeContext._get_debug_context(
            debug_ports=1111, debug_args=None, debugger_path="somepath", container_env_vars={}
        )
        self.assertEqual(1111, debug_context.debug_ports)

    @patch("samcli.commands.local.cli_common.invoke_context.Path")
    def test_debug_port_single_value_string(self, pathlib_mock):
        pathlib_path_mock = Mock()
        pathlib_mock.return_value = pathlib_path_mock

        debug_context = InvokeContext._get_debug_context(
            debug_ports="1111", debug_args=None, debugger_path="somepath", container_env_vars=None
        )
        self.assertEqual("1111", debug_context.debug_ports)

    @patch("samcli.commands.local.cli_common.invoke_context.Path")
    def test_debug_port_multiple_values_string(self, pathlib_mock):
        pathlib_path_mock = Mock()
        pathlib_mock.return_value = pathlib_path_mock

        debug_context = InvokeContext._get_debug_context(
            debug_ports=["1111", "1112"], debug_args=None, debugger_path="somepath", container_env_vars=None
        )
        self.assertEqual(["1111", "1112"], debug_context.debug_ports)

    @patch("samcli.commands.local.cli_common.invoke_context.Path")
    def test_debug_port_multiple_values_int(self, pathlib_mock):
        pathlib_path_mock = Mock()
        pathlib_mock.return_value = pathlib_path_mock

        debug_context = InvokeContext._get_debug_context(
            debug_ports=[1111, 1112], debug_args=None, debugger_path="somepath", container_env_vars=None
        )
        self.assertEqual([1111, 1112], debug_context.debug_ports)

    @patch("samcli.commands.local.cli_common.invoke_context.DebugContext")
    @patch("samcli.commands.local.cli_common.invoke_context.Path")
    def test_debugger_path_resolves(self, pathlib_mock, debug_context_mock):
        pathlib_path_mock = Mock()
        resolve_path_mock = Mock()
        pathlib_path_mock.resolve.return_value = resolve_path_mock
        resolve_path_mock.is_dir.return_value = True
        resolve_path_mock.__str__ = Mock()
        resolve_path_mock.__str__.return_value = "full/path"
        pathlib_mock.return_value = pathlib_path_mock

        debug_context_mock.return_value = "I am the DebugContext"

        debug_context = InvokeContext._get_debug_context(1111, "args", "./path", None)

        self.assertEqual(debug_context, "I am the DebugContext")

        debug_context_mock.assert_called_once_with(
            debug_ports=1111, debug_args="args", debugger_path="full/path", debug_function=None, container_env_vars=None
        )
        resolve_path_mock.is_dir.assert_called_once()
        pathlib_path_mock.resolve.assert_called_once_with(strict=True)
        pathlib_mock.assert_called_once_with("./path")


class TestInvokeContext_get_stacks(TestCase):
    @patch("samcli.commands.local.cli_common.invoke_context.SamLocalStackProvider.get_stacks")
    @patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
    def test_must_pass_custom_region(self, add_account_id_to_global_mock, get_stacks_mock):
        get_stacks_mock.return_value = [Mock(), []]
        invoke_context = InvokeContext("template_file", aws_region="my-custom-region")
        invoke_context._get_stacks()
        get_stacks_mock.assert_called_with(
            "template_file",
            parameter_overrides=None,
            global_parameter_overrides={"AWS::Region": "my-custom-region"},
            language_extensions_enabled=False,
        )


class TestInvokeContext_add_account_id_to_global(TestCase):
    @patch("samcli.commands.local.cli_common.invoke_context.get_boto_client_provider_with_config")
    def test_must_work_with_no_token(self, get_boto_client_provider_mock):
        # Mock STS client to raise exception (no credentials)
        sts_mock = Mock()
        sts_mock.get_caller_identity.side_effect = Exception("No credentials")
        get_boto_client_provider_mock.return_value.return_value = sts_mock

        invoke_context = InvokeContext("template_file")
        # Account ID should not be set when STS call fails
        self.assertIsNone(
            invoke_context._global_parameter_overrides.get("AWS::AccountId")
            if invoke_context._global_parameter_overrides
            else None
        )

    @patch("samcli.commands.local.cli_common.invoke_context.get_boto_client_provider_with_config")
    def test_must_work_with_token(self, get_boto_client_provider_with_config_mock):
        get_boto_client_provider_with_config_mock.return_value.return_value.get_caller_identity.return_value.get.return_value = (
            "210987654321"
        )
        invoke_context = InvokeContext("template_file")
        invoke_context._add_account_id_to_global()
        self.assertEqual(invoke_context._global_parameter_overrides.get("AWS::AccountId"), "210987654321")


class TestInvokeContext_validate_function_logical_ids(TestCase):
    """Tests for _validate_function_logical_ids method"""

    def create_mock_functions(self):
        """Helper method to create standard mock functions for testing"""
        func1 = Mock()
        func1.name = "Function1"
        func1.function_id = "Function1"
        func1.functionname = None
        func1.full_path = "Function1"

        func2 = Mock()
        func2.name = "Function2"
        func2.function_id = "Function2"
        func2.functionname = "MyFunction2"
        func2.full_path = "Function2"

        return func1, func2

    def test_validation_with_valid_names(self):
        """Test that no exception is raised when all function names are valid"""
        # Create mock functions
        func1, func2 = self.create_mock_functions()

        # Create InvokeContext with valid function names
        invoke_context = InvokeContext(template_file="template_file", function_logical_ids=("Function1", "MyFunction2"))

        # Mock the function provider
        function_provider_mock = Mock()
        function_provider_mock.get_all.return_value = [func1, func2]
        invoke_context._function_provider = function_provider_mock

        # Should not raise any exception
        invoke_context._validate_function_logical_ids()

    @parameterized.expand(
        [
            (("InvalidFunction", "AnotherInvalid"), "AnotherInvalid, InvalidFunction"),
            (("Function1", "InvalidFunc", "AnotherInvalid"), "AnotherInvalid, InvalidFunc"),
        ]
    )
    @patch("samcli.commands.local.cli_common.invoke_context.LOG")
    def test_validation_with_invalid_function_names(self, function_logical_ids, expected_invalid_names, log_mock):
        """Test that FunctionNotFound is raised with invalid names"""

        # Create mock functions using helper method
        func1, func2 = self.create_mock_functions()

        # Create InvokeContext with function names (some invalid)
        invoke_context = InvokeContext(template_file="template_file", function_logical_ids=function_logical_ids)

        # Mock the function provider
        function_provider_mock = Mock()
        function_provider_mock.get_all.return_value = [func1, func2]
        invoke_context._function_provider = function_provider_mock

        # Should raise FunctionNotFound
        with self.assertRaises(FunctionNotFound) as ex_ctx:
            invoke_context._validate_function_logical_ids()

        error_message = str(ex_ctx.exception)
        # Verify error message matches sam local invoke pattern
        self.assertIn("Unable to find Function(s) with name(s)", error_message)
        self.assertIn(expected_invalid_names, error_message)

        # Verify LOG.info was called with the proper message
        log_mock.info.assert_called_once()
        log_call_args = log_mock.info.call_args[0][0]
        self.assertIn("not found", log_call_args)
        self.assertIn("Possible options in your template:", log_call_args)

    @parameterized.expand(
        [
            ("none", None),
            ("empty_tuple", ()),
        ]
    )
    def test_validation_with_no_function_filter(self, test_name, function_logical_ids):
        """Test that no validation occurs when function_logical_ids is None or empty"""
        # Create InvokeContext with no function filter
        invoke_context = InvokeContext(template_file="template_file", function_logical_ids=function_logical_ids)

        # Mock the function provider (should not be called)
        function_provider_mock = Mock()
        invoke_context._function_provider = function_provider_mock

        # Should not raise any exception and should not call get_all
        invoke_context._validate_function_logical_ids()

        # Verify get_all was not called since no validation needed
        function_provider_mock.get_all.assert_not_called()

    @parameterized.expand(
        [
            ("FunctionLogicalId", "MyFunction", "FunctionLogicalId", None),
            ("MyFunction", "MyFunction", "FunctionLogicalId", None),
            ("CustomFunctionName", "MyFunction", "FunctionLogicalId", "CustomFunctionName"),
        ]
    )
    def test_validation_matches_function_attributes(self, search_name, func_name, func_id, func_functionname):
        """Test that validation matches against different function attributes"""
        # Create mock function with specified attributes
        func = Mock()
        func.name = func_name
        func.function_id = func_id
        func.functionname = func_functionname

        # Create InvokeContext using search_name
        invoke_context = InvokeContext(template_file="template_file", function_logical_ids=(search_name,))

        # Mock the function provider
        function_provider_mock = Mock()
        function_provider_mock.get_all.return_value = [func]
        invoke_context._function_provider = function_provider_mock

        # Should not raise any exception
        invoke_context._validate_function_logical_ids()


class TestInvokeContextLanguageExtensions:
    def _ctx(self, **kwargs):
        from samcli.commands.local.cli_common.invoke_context import InvokeContext

        defaults = dict(template_file="template.yaml")
        defaults.update(kwargs)
        return InvokeContext(**defaults)

    def test_default_is_false(self):
        assert self._ctx().language_extensions_enabled is False

    def test_explicit_true(self):
        assert self._ctx(language_extensions=True).language_extensions_enabled is True


@patch("samcli.commands.local.cli_common.invoke_context.InvokeContext._add_account_id_to_global")
class TestInvokeContextDurableRoutingEndpoint(TestCase):
    def _context(self, functions, **kwargs):
        context = InvokeContext(template_file="template", **kwargs)
        context._function_provider = Mock()
        context._function_provider.get_all.side_effect = lambda: iter(functions)
        context._function_provider.get.side_effect = lambda key: next(
            (f for f in functions if key in (f.name, f.functionname, f.full_path, f.function_id)), None
        )
        return context

    @patch("samcli.commands.local.cli_common.invoke_context.DurableRoutingEndpoint")
    def test_no_endpoint_without_a_durable_function(self, EndpointMock, _account):
        context = self._context([Mock(durable_config=None)])
        context._create_durable_routing_endpoint()
        EndpointMock.assert_not_called()

    @patch.dict("os.environ", {"DURABLE_EXECUTIONS_EXTERNAL_EMULATOR_PORT": "9999"})
    @patch("samcli.commands.local.cli_common.invoke_context.DurableRoutingEndpoint")
    def test_no_endpoint_for_an_external_emulator(self, EndpointMock, _account):
        context = self._context([Mock(durable_config={"ExecutionTimeout": 60})])
        context._create_durable_routing_endpoint()
        EndpointMock.assert_not_called()

    @patch.dict("os.environ", {}, clear=True)
    @patch("samcli.commands.local.cli_common.invoke_context.DurableRoutingEndpoint")
    def test_unbound_endpoint_reaches_the_runtime_and_stops_before_cleanup(self, EndpointMock, _account):
        context = self._context([Mock(durable_config={"ExecutionTimeout": 60})])
        runtime = Mock()
        context._lambda_runtimes = {context._containers_mode: runtime}

        context._create_durable_routing_endpoint()

        EndpointMock.assert_called_once_with(ANY, stderr=ANY)
        self.assertIs(EndpointMock.call_args.args[0].local_runtime, runtime)
        EndpointMock.return_value.bind.assert_not_called()
        self.assertIs(runtime.durable_routing_endpoint, EndpointMock.return_value)

        order = Mock()
        EndpointMock.return_value.stop.side_effect = lambda: order.stop()
        runtime.clean_runtime_containers.side_effect = lambda: order.clean()
        context.__exit__()
        self.assertEqual(order.mock_calls, [call.stop(), call.clean()])

    @parameterized.expand([("cold", None, False), ("warm", ContainersInitializationMode.LAZY.value, True)])
    @patch.dict("os.environ", {}, clear=True)
    @patch("samcli.commands.local.cli_common.invoke_context.DurableRoutingEndpoint")
    def test_endpoint_runner_keeps_the_debug_context_only_in_warm_mode(
        self, name, warm_mode, keeps_debug_context, EndpointMock, _account
    ):
        context = self._context(
            [Mock(durable_config={"ExecutionTimeout": 60})], warm_container_initialization_mode=warm_mode
        )
        context._debug_context = debug_context = Mock()
        context._lambda_runtimes = {context._containers_mode: Mock()}

        context._create_durable_routing_endpoint()

        self.assertIs(EndpointMock.call_args.args[0].debug_context, debug_context if keeps_debug_context else None)
        self.assertIs(context.local_lambda_runner.debug_context, debug_context)

    def test_emulator_region_is_the_one_the_template_resolver_uses(self, _account):
        # The resolver substitutes --region, else us-east-1, for AWS::Region; AWS_REGION is never read
        for region, env, expected_region in [
            ("eu-west-1", {"AWS_REGION": "ap-south-1"}, "eu-west-1"),
            (None, {"AWS_REGION": "ap-south-1"}, "us-east-1"),
            (None, {}, "us-east-1"),
        ]:
            with self.subTest(region=region, env=env):
                self._check_emulator_options(region, env, expected_region)

    def _check_emulator_options(self, region, env, expected_region):
        function = Mock(durable_config={"ExecutionTimeout": 60}, functionname=None, full_path="Fn", function_id="Fn")
        function.name = "Fn"
        with patch.dict(os.environ, env, clear=True):
            context = self._context([function], aws_region=region)
            options = context._durable_emulator_options()
        self.assertEqual(options["region"], expected_region)
        self.assertEqual(options["account_id"], "123456789012")
        self.assertEqual(options["function_configs"], {"Fn": {"DurableConfig": {"ExecutionTimeout": 60}}})

    def test_emulator_options_use_the_session_account(self, _account):
        context = self._context([])
        context._global_parameter_overrides = {"AWS::AccountId": "111122223333"}
        self.assertEqual(context._durable_emulator_options()["account_id"], "111122223333")
