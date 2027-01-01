"""
Unit test for Lambda container management
"""

from unittest import TestCase
from unittest.mock import ANY, patch, Mock

from parameterized import parameterized, param

from samcli.commands.local.lib.debug_context import DebugContext
from samcli.lib.utils.packagetype import IMAGE, ZIP
from samcli.local.docker.exceptions import InvalidRuntimeException
from samcli.local.docker.lambda_container import LambdaContainer, Runtime, RIE_LOG_LEVEL_ENV_VAR
from samcli.local.docker.lambda_debug_settings import DebuggingNotSupported
from samcli.local.docker.lambda_image import RAPID_IMAGE_TAG_PREFIX

RUNTIMES_WITH_ENTRYPOINT = [Runtime.dotnet6.value, Runtime.dotnet8.value, Runtime.dotnet10.value, Runtime.go1x.value]

RUNTIMES_WITH_BOOTSTRAP_ENTRYPOINT = [
    Runtime.nodejs16x.value,
    Runtime.nodejs18x.value,
    Runtime.nodejs20x.value,
    Runtime.nodejs22x.value,
    Runtime.nodejs24x.value,
    Runtime.nodejs26x.value,
    Runtime.python38.value,
    Runtime.python39.value,
    Runtime.python310.value,
    Runtime.python311.value,
    Runtime.python312.value,
    Runtime.python313.value,
    Runtime.python314.value,
    Runtime.python315.value,
    Runtime.dotnet6.value,
    Runtime.dotnet8.value,
    Runtime.dotnet10.value,
]

RUNTIMES_WITH_DEBUG_ENV_VARS_ONLY = [
    Runtime.java25.value,
    Runtime.java21.value,
    Runtime.java17.value,
    Runtime.java17al2023.value,
    Runtime.java11.value,
    Runtime.java11al2023.value,
    Runtime.java8al2.value,
    Runtime.java8al2023.value,
    Runtime.dotnet6.value,
    Runtime.go1x.value,
]

RUNTIMES_WITH_ENTRYPOINT_OVERRIDES = RUNTIMES_WITH_ENTRYPOINT + RUNTIMES_WITH_BOOTSTRAP_ENTRYPOINT

ALL_RUNTIMES = [r.value for r in Runtime]


class TestLambdaContainer_init(TestCase):
    def setUp(self):
        self.runtime = "nodejs20.x"
        self.handler = "handler"
        self.code_dir = "codedir"
        self.image_config = None
        self.imageuri = None
        self.packagetype = ZIP
        self.env_var = {"var": "value"}
        self.memory_mb = 1024
        self.debug_options = DebugContext(
            debug_args="a=b c=d e=f", debug_ports=[1235], container_env_vars={"debug_var": "debug_value"}
        )
        self.function_name = "function_name"

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_debug_settings")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    def test_must_configure_container_properly_zip(
        self,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_debug_settings_mock,
        get_exposed_ports_mock,
        get_image_mock,
        mock_get_validated_client,
    ):
        image = IMAGE
        ports = {"a": "b"}
        addtl_options = {}
        addtl_volumes = {}
        debug_settings = ([1, 2, 3], {"a": "b"})
        expected_cmd = []

        get_image_mock.return_value = image
        get_exposed_ports_mock.return_value = ports
        get_debug_settings_mock.return_value = debug_settings
        get_additional_options_mock.return_value = addtl_options
        get_additional_volumes_mock.return_value = addtl_volumes
        expected_env_vars = {**self.env_var, **debug_settings[1]}

        # Mock the docker client
        docker_client_mock = Mock()
        mock_get_validated_client.return_value = docker_client_mock

        image_builder_mock = Mock()

        container = LambdaContainer(
            image_config=self.image_config,
            imageuri=self.imageuri,
            packagetype=self.packagetype,
            runtime=self.runtime,
            handler=self.handler,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=image_builder_mock,
            architecture="arm64",
            env_vars=self.env_var,
            memory_mb=self.memory_mb,
            debug_options=self.debug_options,
            function_full_path=self.function_name,
        )

        self.assertEqual(image, container._image)
        self.assertEqual(expected_cmd, container._cmd)
        self.assertEqual("/var/task", container._working_dir)
        self.assertEqual(self.code_dir, container._host_dir)
        self.assertEqual(ports, container._exposed_ports)
        self.assertEqual(debug_settings[0], container._entrypoint)
        self.assertEqual(expected_env_vars, container._env_vars)
        self.assertEqual(self.memory_mb, container._memory_limit_mb)

        get_image_mock.assert_called_with(
            image_builder_mock, self.runtime, self.packagetype, self.imageuri, [], "arm64", self.function_name, None
        )
        get_exposed_ports_mock.assert_called_with(self.debug_options)
        get_debug_settings_mock.assert_called_with(self.runtime, self.debug_options)
        get_additional_options_mock.assert_called_with(self.runtime, self.debug_options)
        get_additional_volumes_mock.assert_called_with(self.runtime, self.debug_options)

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_config")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    @patch.object(LambdaContainer, "_get_debug_settings")
    def test_must_configure_container_properly_image_no_debug(
        self,
        get_debug_settings_mock,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_exposed_ports_mock,
        get_image_mock,
        get_config_mock,
        mock_get_validated_client,
    ):
        self.packagetype = IMAGE
        self.imageuri = "mylambda_image:v1"
        self.runtime = None

        image = IMAGE
        ports = {"a": "b"}
        addtl_options = {}
        addtl_volumes = {}
        expected_cmd = ["mycommand"]

        get_image_mock.return_value = image
        get_debug_settings_mock.return_value = (LambdaContainer._get_default_entry_point(), {})
        get_config_mock.return_value = {
            "Cmd": ["mycommand"],
            "Entrypoint": ["my-additional-entrypoint"],
            "WorkingDir": "/var/mytask",
        }
        get_exposed_ports_mock.return_value = ports
        get_additional_options_mock.return_value = addtl_options
        get_additional_volumes_mock.return_value = addtl_volumes
        expected_env_vars = {**self.env_var}

        # Mock the docker client
        docker_client_mock = Mock()
        mock_get_validated_client.return_value = docker_client_mock

        image_builder_mock = Mock()

        container = LambdaContainer(
            image_config=self.image_config,
            imageuri=self.imageuri,
            packagetype=self.packagetype,
            runtime=self.runtime,
            handler=self.handler,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=image_builder_mock,
            architecture="arm64",
            env_vars=self.env_var,
            memory_mb=self.memory_mb,
            debug_options=self.debug_options,
            function_full_path=self.function_name,
        )

        self.assertEqual(image, container._image)
        self.assertEqual(expected_cmd, container._cmd)
        self.assertEqual(get_config_mock()["WorkingDir"], container._working_dir)
        self.assertEqual(self.code_dir, container._host_dir)
        self.assertEqual(ports, container._exposed_ports)
        self.assertEqual(
            LambdaContainer._get_default_entry_point() + get_config_mock()["Entrypoint"], container._entrypoint
        )
        self.assertEqual({**expected_env_vars, **{"AWS_LAMBDA_FUNCTION_HANDLER": "mycommand"}}, container._env_vars)
        self.assertEqual(self.memory_mb, container._memory_limit_mb)

        get_image_mock.assert_called_with(
            image_builder_mock, self.runtime, self.packagetype, self.imageuri, [], "arm64", self.function_name, None
        )
        get_exposed_ports_mock.assert_called_with(self.debug_options)
        get_additional_options_mock.assert_called_with(self.runtime, self.debug_options)
        get_additional_volumes_mock.assert_called_with(self.runtime, self.debug_options)

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_config")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    def test_must_configure_container_properly_image_debug(
        self,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_exposed_ports_mock,
        get_image_mock,
        get_config_mock,
        mock_get_validated_client,
    ):
        self.packagetype = IMAGE
        self.imageuri = "mylambda_image:v1"
        self.runtime = None
        self.architecture = "x86_64"

        image = IMAGE
        ports = {"a": "b"}
        addtl_options = {}
        addtl_volumes = {}
        expected_cmd = ["mycommand"]

        get_image_mock.return_value = image
        get_config_mock.return_value = {
            "Cmd": ["mycommand"],
            "Entrypoint": ["my-additional-entrypoint"],
            "WorkingDir": "/var/mytask",
        }
        get_exposed_ports_mock.return_value = ports
        get_additional_options_mock.return_value = addtl_options
        get_additional_volumes_mock.return_value = addtl_volumes
        expected_env_vars = {
            **self.env_var,
            **self.debug_options.container_env_vars,
            **{"AWS_LAMBDA_FUNCTION_HANDLER": "mycommand"},
        }

        # Mock the docker client
        docker_client_mock = Mock()
        mock_get_validated_client.return_value = docker_client_mock

        image_builder_mock = Mock()

        container = LambdaContainer(
            image_config=self.image_config,
            imageuri=self.imageuri,
            packagetype=self.packagetype,
            runtime=self.runtime,
            handler=self.handler,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=image_builder_mock,
            architecture=self.architecture,
            env_vars=self.env_var,
            memory_mb=self.memory_mb,
            debug_options=self.debug_options,
            function_full_path=self.function_name,
        )

        self.assertEqual(image, container._image)
        self.assertEqual(expected_cmd, container._cmd)
        self.assertEqual(get_config_mock()["WorkingDir"], container._working_dir)
        self.assertEqual(self.code_dir, container._host_dir)
        self.assertEqual(ports, container._exposed_ports)
        # Dis-regard Entrypoint when debug args are present.
        self.assertEqual(
            LambdaContainer._get_default_entry_point() + self.debug_options.debug_args.split(" "), container._entrypoint
        )
        self.assertEqual(expected_env_vars, container._env_vars)
        self.assertEqual(self.memory_mb, container._memory_limit_mb)

        get_image_mock.assert_called_with(
            image_builder_mock, self.runtime, IMAGE, self.imageuri, [], "x86_64", self.function_name, None
        )
        get_exposed_ports_mock.assert_called_with(self.debug_options)
        get_additional_options_mock.assert_called_with(self.runtime, self.debug_options)
        get_additional_volumes_mock.assert_called_with(self.runtime, self.debug_options)

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_config")
    @patch.object(LambdaContainer, "_get_image")
    def test_must_not_duplicate_entrypoint_for_image_debug_with_runtime(
        self, get_image_mock, get_config_mock, mock_get_validated_client
    ):
        get_image_mock.return_value = IMAGE
        get_config_mock.return_value = {"Cmd": ["app.lambda_handler"], "Entrypoint": ["/lambda-entrypoint.sh"]}
        mock_get_validated_client.return_value = Mock()

        toolkit_debug_args = (
            "/var/lang/bin/python3.13 /tmp/lambci_debug_files/py_debug_wrapper.py "
            "--listen 0.0.0.0:5858 --wait-for-client --log-to-stderr /var/runtime/bootstrap.py"
        )
        debug_options = DebugContext(debug_ports=[5858], debugger_path="/tmp/debugger", debug_args=toolkit_debug_args)

        container = LambdaContainer(
            image_config=None,
            imageuri="mylambda_image:v1",
            packagetype=IMAGE,
            runtime="python3.13",
            handler=None,
            code_dir=None,
            layers=[],
            lambda_image=Mock(),
            architecture="x86_64",
            env_vars={},
            memory_mb=2048,
            debug_options=debug_options,
            function_full_path="TBOMAPIFunction",
        )

        self.assertEqual(
            LambdaContainer._get_default_entry_point() + toolkit_debug_args.split(" "),
            container._entrypoint,
        )

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_config")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    def test_must_configure_container_properly_image_with_imageconfig_debug(
        self,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_exposed_ports_mock,
        get_image_mock,
        get_config_mock,
        mock_get_validated_client,
    ):
        self.packagetype = IMAGE
        self.imageuri = "mylambda_image:v1"
        self.runtime = None
        self.image_config = {
            "Command": ["my-imageconfig-command"],
            "EntryPoint": ["my-imageconfig-entrypoint"],
            "WorkingDirectory": "/var/myimageconfigtask",
        }

        image = IMAGE
        ports = {"a": "b"}
        addtl_options = {}
        addtl_volumes = {}
        expected_cmd = ["my-imageconfig-command"]

        get_image_mock.return_value = image
        get_config_mock.return_value = {
            "Cmd": ["mycommand"],
            "Entrypoint": ["my-additional-entrypoint"],
            "WorkingDir": "/var/mytask",
        }
        get_exposed_ports_mock.return_value = ports
        get_additional_options_mock.return_value = addtl_options
        get_additional_volumes_mock.return_value = addtl_volumes
        expected_env_vars = {**self.env_var, **self.debug_options.container_env_vars}

        # Mock the docker client
        docker_client_mock = Mock()
        mock_get_validated_client.return_value = docker_client_mock

        image_builder_mock = Mock()

        container = LambdaContainer(
            image_config=self.image_config,
            imageuri=self.imageuri,
            packagetype=self.packagetype,
            runtime=self.runtime,
            handler=self.handler,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=image_builder_mock,
            architecture="x86_64",
            env_vars=self.env_var,
            memory_mb=self.memory_mb,
            debug_options=self.debug_options,
            function_full_path=self.function_name,
        )

        self.assertEqual(image, container._image)
        self.assertEqual(expected_cmd, container._cmd)
        self.assertEqual(self.image_config["WorkingDirectory"], container._working_dir)
        self.assertEqual(self.code_dir, container._host_dir)
        self.assertEqual(ports, container._exposed_ports)
        self.assertEqual(
            LambdaContainer._get_default_entry_point() + self.debug_options.debug_args.split(" "), container._entrypoint
        )
        self.assertEqual(
            {**expected_env_vars, **{"AWS_LAMBDA_FUNCTION_HANDLER": "my-imageconfig-command"}}, container._env_vars
        )
        self.assertEqual(self.memory_mb, container._memory_limit_mb)

        get_image_mock.assert_called_with(
            image_builder_mock, self.runtime, IMAGE, self.imageuri, [], "x86_64", self.function_name, None
        )
        get_exposed_ports_mock.assert_called_with(self.debug_options)
        get_additional_options_mock.assert_called_with(self.runtime, self.debug_options)
        get_additional_volumes_mock.assert_called_with(self.runtime, self.debug_options)

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_config")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    @patch.object(LambdaContainer, "_get_debug_settings")
    def test_must_configure_container_properly_image_with_imageconfig_no_debug(
        self,
        get_debug_settings_mock,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_exposed_ports_mock,
        get_image_mock,
        get_config_mock,
        mock_get_validated_client,
    ):
        self.packagetype = IMAGE
        self.imageuri = "mylambda_image:v1"
        self.runtime = None
        self.image_config = {
            "Command": ["my-imageconfig-command"],
            "EntryPoint": ["my-imageconfig-entrypoint"],
            "WorkingDirectory": "/var/myimageconfigtask",
        }

        image = IMAGE
        ports = {"a": "b"}
        addtl_options = {}
        addtl_volumes = {}
        expected_cmd = ["my-imageconfig-command"]

        get_image_mock.return_value = image
        get_config_mock.return_value = {
            "Cmd": ["mycommand"],
            "Entrypoint": ["my-additional-entrypoint"],
            "WorkingDir": "/var/mytask",
        }
        get_exposed_ports_mock.return_value = ports
        get_debug_settings_mock.return_value = (LambdaContainer._get_default_entry_point(), {})
        get_additional_options_mock.return_value = addtl_options
        get_additional_volumes_mock.return_value = addtl_volumes
        expected_env_vars = {**self.env_var}

        # Mock the docker client
        docker_client_mock = Mock()
        mock_get_validated_client.return_value = docker_client_mock

        image_builder_mock = Mock()

        container = LambdaContainer(
            image_config=self.image_config,
            imageuri=self.imageuri,
            packagetype=self.packagetype,
            runtime=self.runtime,
            handler=self.handler,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=image_builder_mock,
            architecture="x86_64",
            env_vars=self.env_var,
            memory_mb=self.memory_mb,
            debug_options=self.debug_options,
            function_full_path=self.function_name,
        )

        self.assertEqual(image, container._image)
        self.assertEqual(expected_cmd, container._cmd)
        self.assertEqual(self.image_config["WorkingDirectory"], container._working_dir)
        self.assertEqual(self.code_dir, container._host_dir)
        self.assertEqual(ports, container._exposed_ports)
        self.assertEqual(
            LambdaContainer._get_default_entry_point() + self.image_config["EntryPoint"],
            container._entrypoint,
            "x86_64",
        )
        self.assertEqual(
            {**expected_env_vars, **{"AWS_LAMBDA_FUNCTION_HANDLER": "my-imageconfig-command"}}, container._env_vars
        )
        self.assertEqual(self.memory_mb, container._memory_limit_mb)

        get_image_mock.assert_called_with(
            image_builder_mock, self.runtime, self.packagetype, self.imageuri, [], "x86_64", self.function_name, None
        )
        get_exposed_ports_mock.assert_called_with(self.debug_options)
        get_additional_options_mock.assert_called_with(self.runtime, self.debug_options)
        get_additional_volumes_mock.assert_called_with(self.runtime, self.debug_options)

    @patch("samcli.local.docker.utils.get_validated_container_client")
    def test_must_fail_for_unsupported_runtime(self, mock_get_validated_client):
        runtime = "foo"

        image_builder_mock = Mock()

        # Mock the docker client
        docker_client_mock = Mock()
        mock_get_validated_client.return_value = docker_client_mock

        with self.assertRaises(InvalidRuntimeException) as context:
            LambdaContainer(
                runtime=runtime,
                imageuri=self.imageuri,
                handler=self.handler,
                packagetype=self.packagetype,
                image_config=self.image_config,
                code_dir=self.code_dir,
                layers=[],
                lambda_image=image_builder_mock,
                architecture="x86_64",
            )

        self.assertEqual(
            str(context.exception),
            "Unsupported Lambda runtime: foo. For a list of supported runtimes, please visit https://docs.aws.amazon.com/lambda/latest/dg/lambda-runtimes.html",
        )

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_debug_settings")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    def test_must_not_fail_for_custom_runtime(
        self,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_debug_settings_mock,
        get_exposed_ports_mock,
        get_image_mock,
        mock_get_validated_client,
    ):
        # 'custom' (customer-managed runtime) is not a Runtime enum value; the invoke image is
        # supplied via --invoke-image, so it must pass the guard instead of raising.
        get_image_mock.return_value = IMAGE
        get_exposed_ports_mock.return_value = {}
        get_debug_settings_mock.return_value = ([], {})
        get_additional_options_mock.return_value = {}
        get_additional_volumes_mock.return_value = {}
        mock_get_validated_client.return_value = Mock()

        container = LambdaContainer(
            runtime="custom",
            imageuri=self.imageuri,
            handler=self.handler,
            packagetype=self.packagetype,
            image_config=self.image_config,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=Mock(),
            architecture="x86_64",
        )

        self.assertEqual(IMAGE, container._image)

    @parameterized.expand(
        [
            param({"Entrypoint": ["/lambda-entrypoint.sh"]}, ["/lambda-entrypoint.sh"]),
            param({"Entrypoint": ["/my-entrypoint"], "Cmd": ["ignored"]}, ["/my-entrypoint"]),
            param({"Entrypoint": None, "Cmd": ["python3"]}, ["/var/runtime/bootstrap"]),
            param({}, ["/var/runtime/bootstrap"]),
        ]
    )
    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_config")
    @patch.object(LambdaContainer, "_get_image")
    def test_must_start_custom_runtime_from_image_entrypoint_with_handler(
        self, runtime_image_config, expected_entrypoint, get_image_mock, get_config_mock, mock_get_validated_client
    ):
        # A CMR runtime starts the way Lambda starts it: the runtime image's ENTRYPOINT, or /var/runtime/bootstrap
        # when the image sets none, with the handler as its only argument in place of the image's CMD.
        get_image_mock.return_value = IMAGE
        get_config_mock.return_value = runtime_image_config
        mock_get_validated_client.return_value = Mock()

        container = LambdaContainer(
            runtime="custom",
            imageuri=self.imageuri,
            handler=self.handler,
            packagetype=self.packagetype,
            image_config=self.image_config,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=Mock(),
            architecture="x86_64",
            env_vars=self.env_var,
        )

        self.assertEqual(LambdaContainer._get_default_entry_point() + expected_entrypoint, container._entrypoint)
        self.assertEqual([self.handler], container._cmd)
        self.assertEqual("/var/task", container._working_dir)
        self.assertEqual("/var/task", container._env_vars["LAMBDA_TASK_ROOT"])
        self.assertEqual("/var/runtime", container._env_vars["LAMBDA_RUNTIME_DIR"])
        self.assertEqual("value", container._env_vars["var"])

    @parameterized.expand(
        [
            param("python3.12", "python3.12"),
            param("nodejs20.x", "nodejs20.x"),
            param("java21", "java21"),
            param("dotnet8", "dotnet8"),
            param("makefile", "custom"),
            param(None, "custom"),
        ]
    )
    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_debug_settings")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    def test_must_select_debug_settings_by_build_method_for_custom_runtime(
        self,
        build_method,
        expected_debug_runtime,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_debug_settings_mock,
        get_exposed_ports_mock,
        get_image_mock,
        mock_get_validated_client,
    ):
        # 'custom' names no language, so the debug settings are those of the runtime that Metadata.BuildMethod
        # names. A BuildMethod that is not a runtime (makefile) or no BuildMethod keeps 'custom'.
        get_image_mock.return_value = IMAGE
        get_exposed_ports_mock.return_value = {}
        get_debug_settings_mock.return_value = ([], {})
        get_additional_options_mock.return_value = {}
        get_additional_volumes_mock.return_value = {}
        mock_get_validated_client.return_value = Mock()

        LambdaContainer(
            runtime="custom",
            imageuri=self.imageuri,
            handler=self.handler,
            packagetype=self.packagetype,
            image_config=self.image_config,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=Mock(),
            architecture="x86_64",
            debug_options=self.debug_options,
            build_method=build_method,
        )

        get_debug_settings_mock.assert_called_with(expected_debug_runtime, self.debug_options)
        get_additional_options_mock.assert_called_with(expected_debug_runtime, self.debug_options)
        get_additional_volumes_mock.assert_called_with(expected_debug_runtime, self.debug_options)

    @parameterized.expand(
        [
            # (runtime, debugging, debug entry replaces the image ENTRYPOINT, expected flag)
            param("custom", True, True, True),  # e.g. BuildMethod python3.12, nodejs20.x, dotnet8
            param("custom", True, False, False),  # e.g. BuildMethod java21: keeps the ENTRYPOINT
            param("custom", False, False, False),  # not debugging
            param("python3.12", True, True, False),  # not a customer-managed runtime
        ]
    )
    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_debug_settings")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    @patch.object(LambdaContainer, "_get_config", return_value={})
    def test_must_record_when_debug_replaces_custom_runtime_entrypoint(
        self,
        runtime,
        debugging,
        replaces_entrypoint,
        expected,
        get_config_mock,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_debug_settings_mock,
        get_exposed_ports_mock,
        get_image_mock,
        mock_get_validated_client,
    ):
        default_entry = LambdaContainer._get_default_entry_point()
        entry = default_entry + ["/var/lang/bin/python3.12"] if replaces_entrypoint else default_entry
        get_image_mock.return_value = IMAGE
        get_exposed_ports_mock.return_value = {}
        get_debug_settings_mock.return_value = (entry, {})
        get_additional_options_mock.return_value = {}
        get_additional_volumes_mock.return_value = {}
        mock_get_validated_client.return_value = Mock()

        container = LambdaContainer(
            runtime=runtime,
            imageuri=self.imageuri,
            handler=self.handler,
            packagetype=self.packagetype,
            image_config=self.image_config,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=Mock(),
            architecture="x86_64",
            debug_options=self.debug_options if debugging else None,
            build_method="python3.12",
        )

        self.assertEqual(container._debug_replaces_runtime_entrypoint, expected)

    @parameterized.expand(
        [
            # (debug replaced the ENTRYPOINT, emulator status, emulator body, expect the warning)
            param(True, 502, b"", True),  # the runtime never started
            param(True, 502, b'{"errorType": "Runtime.ImportModuleError"}', False),  # the function's own error
            param(True, 200, b"", False),
            param(False, 502, b"", False),  # not a debugged custom runtime
        ]
    )
    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_debug_settings")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    @patch.object(LambdaContainer, "_get_config", return_value={})
    def test_must_warn_when_debugged_custom_runtime_never_starts(
        self,
        replaces_entrypoint,
        status_code,
        body,
        expect_warning,
        get_config_mock,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_debug_settings_mock,
        get_exposed_ports_mock,
        get_image_mock,
        mock_get_validated_client,
    ):
        default_entry = LambdaContainer._get_default_entry_point()
        get_image_mock.return_value = IMAGE
        get_exposed_ports_mock.return_value = {}
        get_debug_settings_mock.return_value = (
            default_entry + ["/var/lang/bin/python3.12"] if replaces_entrypoint else default_entry,
            {},
        )
        get_additional_options_mock.return_value = {}
        get_additional_volumes_mock.return_value = {}
        mock_get_validated_client.return_value = Mock()
        container = LambdaContainer(
            runtime="custom",
            imageuri=self.imageuri,
            handler=self.handler,
            packagetype=self.packagetype,
            image_config=self.image_config,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=Mock(),
            architecture="x86_64",
            debug_options=self.debug_options,
            build_method="python3.12",
        )

        container._on_http_response(status_code, body)
        with (
            patch("samcli.local.docker.container.Container.wait_for_result") as base_wait_mock,
            patch("samcli.local.docker.lambda_container.LOG") as log_mock,
        ):
            container.wait_for_result("full_path", "{}", Mock(), Mock(), start_timer=None, tenant_id="t1")

        base_wait_mock.assert_called_once_with("full_path", "{}", ANY, ANY, start_timer=None, tenant_id="t1")
        if expect_warning:
            log_mock.warning.assert_called_once()
            self.assertIn("the runtime exited before it started", log_mock.warning.call_args[0][0])
        else:
            log_mock.warning.assert_not_called()

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_debug_settings")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    def test_must_not_use_build_method_for_other_runtimes(
        self,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_debug_settings_mock,
        get_exposed_ports_mock,
        get_image_mock,
        mock_get_validated_client,
    ):
        get_image_mock.return_value = IMAGE
        get_exposed_ports_mock.return_value = {}
        get_debug_settings_mock.return_value = ([], {})
        get_additional_options_mock.return_value = {}
        get_additional_volumes_mock.return_value = {}
        mock_get_validated_client.return_value = Mock()

        LambdaContainer(
            runtime=self.runtime,
            imageuri=self.imageuri,
            handler=self.handler,
            packagetype=self.packagetype,
            image_config=self.image_config,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=Mock(),
            architecture="x86_64",
            debug_options=self.debug_options,
            build_method="esbuild",
        )

        get_debug_settings_mock.assert_called_with(self.runtime, self.debug_options)
        get_additional_options_mock.assert_called_with(self.runtime, self.debug_options)

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_config")
    @patch.object(LambdaContainer, "_get_image")
    def test_must_debug_custom_runtime_with_build_method_entrypoint(
        self, get_image_mock, get_config_mock, mock_get_validated_client
    ):
        # Debug settings that replace the start command are kept as they are: no image ENTRYPOINT or handler is added.
        get_image_mock.return_value = IMAGE
        get_config_mock.return_value = {"Entrypoint": ["/lambda-entrypoint.sh"]}
        mock_get_validated_client.return_value = Mock()

        container = LambdaContainer(
            runtime="custom",
            imageuri=self.imageuri,
            handler=self.handler,
            packagetype=self.packagetype,
            image_config=self.image_config,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=Mock(),
            architecture="x86_64",
            debug_options=self.debug_options,
            build_method="python3.12",
        )

        self.assertEqual(
            LambdaContainer._get_default_entry_point()
            + ["/var/lang/bin/python3.12", "a=b", "c=d", "e=f", "/var/runtime/bootstrap.py"],
            container._entrypoint,
        )
        self.assertEqual([], container._cmd)
        self.assertEqual("/var/task", container._env_vars["LAMBDA_TASK_ROOT"])

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_config")
    @patch.object(LambdaContainer, "_get_image")
    def test_must_debug_custom_java_runtime_from_image_entrypoint(
        self, get_image_mock, get_config_mock, mock_get_validated_client
    ):
        # Java's debug settings only set _JAVA_OPTIONS and keep the default start command, so a Java CMR runtime
        # still starts from the image's ENTRYPOINT with the handler when debugging.
        get_image_mock.return_value = IMAGE
        get_config_mock.return_value = {"Entrypoint": ["/lambda-entrypoint.sh"]}
        mock_get_validated_client.return_value = Mock()

        container = LambdaContainer(
            runtime="custom",
            imageuri=self.imageuri,
            handler=self.handler,
            packagetype=self.packagetype,
            image_config=self.image_config,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=Mock(),
            architecture="x86_64",
            debug_options=self.debug_options,
            build_method="java21",
        )

        self.assertEqual(LambdaContainer._get_default_entry_point() + ["/lambda-entrypoint.sh"], container._entrypoint)
        self.assertEqual([self.handler], container._cmd)
        self.assertIn("-agentlib:jdwp", container._env_vars["_JAVA_OPTIONS"])
        self.assertEqual("/var/task", container._env_vars["LAMBDA_TASK_ROOT"])
        self.assertEqual("/var/runtime", container._env_vars["LAMBDA_RUNTIME_DIR"])

    @parameterized.expand(
        [
            param("makefile", "Debugging is not currently supported for custom"),
            param(None, "Debugging is not currently supported for custom"),
            param("ruby3.3", "Debugging is not currently supported for ruby3.3"),
            param("provided.al2023", "Debugging is not currently supported for provided.al2023"),
        ]
    )
    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_image")
    def test_must_raise_existing_error_when_build_method_has_no_debug_settings(
        self, build_method, expected_message, get_image_mock, mock_get_validated_client
    ):
        get_image_mock.return_value = IMAGE
        mock_get_validated_client.return_value = Mock()

        with self.assertRaises(DebuggingNotSupported) as context:
            LambdaContainer(
                runtime="custom",
                imageuri=self.imageuri,
                handler=self.handler,
                packagetype=self.packagetype,
                image_config=self.image_config,
                code_dir=self.code_dir,
                layers=[],
                lambda_image=Mock(),
                architecture="x86_64",
                debug_options=self.debug_options,
                build_method=build_method,
            )

        self.assertEqual(str(context.exception), expected_message)

    @patch("samcli.local.docker.utils.get_validated_container_client")
    @patch.object(LambdaContainer, "_get_image")
    @patch.object(LambdaContainer, "_get_exposed_ports")
    @patch.object(LambdaContainer, "_get_debug_settings")
    @patch.object(LambdaContainer, "_get_additional_options")
    @patch.object(LambdaContainer, "_get_additional_volumes")
    def test_debug_options_attribute_is_set(
        self,
        get_additional_volumes_mock,
        get_additional_options_mock,
        get_debug_settings_mock,
        get_exposed_ports_mock,
        get_image_mock,
        mock_get_validated_client,
    ):
        """Test that the debug_options attribute is properly set on the container"""
        image = "test-image"
        ports = {"5858": "5858"}
        addtl_options = {}
        addtl_volumes = {}
        debug_settings = (["/var/rapid/aws-lambda-rie"], {})

        get_image_mock.return_value = image
        get_exposed_ports_mock.return_value = ports
        get_debug_settings_mock.return_value = debug_settings
        get_additional_options_mock.return_value = addtl_options
        get_additional_volumes_mock.return_value = addtl_volumes

        # Mock the docker client
        docker_client_mock = Mock()
        mock_get_validated_client.return_value = docker_client_mock

        image_builder_mock = Mock()

        # Test with debug options
        debug_options = DebugContext(
            debug_ports=[5858], debugger_path="/path/to/debugger", debug_args="--debug", debug_function="test_func"
        )

        container = LambdaContainer(
            runtime=self.runtime,
            imageuri=self.imageuri,
            handler=self.handler,
            packagetype=self.packagetype,
            image_config=self.image_config,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=image_builder_mock,
            architecture="x86_64",
            debug_options=debug_options,
            function_full_path=self.function_name,
        )

        # Verify that debug_options attribute is set correctly
        self.assertEqual(container.debug_options, debug_options)

        # Test with None debug options
        container_no_debug = LambdaContainer(
            runtime=self.runtime,
            imageuri=self.imageuri,
            handler=self.handler,
            packagetype=self.packagetype,
            image_config=self.image_config,
            code_dir=self.code_dir,
            layers=[],
            lambda_image=image_builder_mock,
            architecture="x86_64",
            debug_options=None,
            function_full_path=self.function_name,
        )

        # Verify that debug_options attribute is None when no debug options provided
        self.assertIsNone(container_no_debug.debug_options)

    @parameterized.expand(
        [
            (
                None,
                "error",
            ),
            (
                "0",
                "error",
            ),
            ("1", "debug"),
        ]
    )
    def test_rie_debug_levels(self, rie_env_var, expected_log_level):
        with patch("samcli.local.docker.lambda_container.os.environ", {RIE_LOG_LEVEL_ENV_VAR: rie_env_var}):
            self.assertIn(expected_log_level, LambdaContainer._get_default_entry_point())


class TestLambdaContainer_get_exposed_ports(TestCase):
    def test_must_map_same_port_on_host_and_container(self):
        debug_options = DebugContext(debug_ports=[12345])
        expected = {port: port for port in debug_options.debug_ports}
        result = LambdaContainer._get_exposed_ports(debug_options)

        self.assertEqual(expected, result)

    def test_must_map_multiple_ports_on_host_and_container(self):
        debug_options = DebugContext(debug_ports=[12345, 67890])
        expected = {port: port for port in debug_options.debug_ports}
        result = LambdaContainer._get_exposed_ports(debug_options)

        self.assertEqual(expected, result)

    def test_empty_ports_list(self):
        debug_options = DebugContext(debug_ports=[])
        result = LambdaContainer._get_exposed_ports(debug_options)

        self.assertEqual(None, result)

    def test_none_ports_specified(self):
        debug_options = DebugContext(debug_ports=None)
        result = LambdaContainer._get_exposed_ports(debug_options)

        self.assertEqual(None, result)

    def test_must_skip_if_port_is_not_given(self):
        self.assertIsNone(LambdaContainer._get_exposed_ports(None), "No ports should be exposed")


class TestLambdaContainer_get_image(TestCase):
    def test_must_return_build_image(self):
        expected = f"public.ecr.aws/lambda/foo:1.0-{RAPID_IMAGE_TAG_PREFIX}-x.y.z"

        image_builder = Mock()
        image_builder.build.return_value = expected

        self.assertEqual(
            LambdaContainer._get_image(
                lambda_image=image_builder,
                runtime="foo1.0",
                packagetype=ZIP,
                image=None,
                layers=[],
                function_name=None,
                architecture="x86_64",
            ),
            expected,
        )

        image_builder.build.assert_called_with(
            "foo1.0", ZIP, None, [], "x86_64", function_name=None, runtime_config=None
        )


class TestLambdaContainer_get_debug_settings(TestCase):
    def setUp(self):
        self.debug_ports = [1235]
        self.debug_args = "a=b c=d e=f"
        self.debug_options = DebugContext(debug_ports=[1235], debug_args="a=b c=d e=f")

    def test_must_skip_if_debug_port_is_not_specified(self):
        self.assertEqual(
            (LambdaContainer._get_default_entry_point(), {}),
            LambdaContainer._get_debug_settings("runtime", None),
            "Must not provide entrypoint if debug port is not given",
        )

    @parameterized.expand([param(r) for r in ALL_RUNTIMES])
    def test_must_provide_entrypoint_for_certain_runtimes_only(self, runtime):
        if runtime in RUNTIMES_WITH_ENTRYPOINT_OVERRIDES:
            result, _ = LambdaContainer._get_debug_settings(runtime, self.debug_options)
            self.assertIsNotNone(result, "{} runtime must provide entrypoint".format(runtime))

        elif runtime in RUNTIMES_WITH_DEBUG_ENV_VARS_ONLY:
            result, _ = LambdaContainer._get_debug_settings(runtime, self.debug_options)
            self.assertEqual(
                ["/var/rapid/aws-lambda-rie", "--log-level", "error"],
                result,
                "{} runtime must not override entrypoint".format(runtime),
            )

        else:
            with self.assertRaises(DebuggingNotSupported):
                LambdaContainer._get_debug_settings(runtime, self.debug_options)

    @parameterized.expand([param(r) for r in RUNTIMES_WITH_DEBUG_ENV_VARS_ONLY])
    def test_must_provide_container_env_vars(self, runtime):
        _, container_env_vars = LambdaContainer._get_debug_settings(runtime, self.debug_options)

        self.assertIsNotNone(container_env_vars)

    @parameterized.expand([param(r) for r in sorted(set(RUNTIMES_WITH_BOOTSTRAP_ENTRYPOINT))])
    def test_debug_arg_must_be_split_by_spaces_and_appended_to_bootstrap_based_entrypoint(self, runtime):
        """
        Debug args list is appended as arguments to bootstrap-args, which is past the fourth position in the array
        """
        expected_debug_args = ["a=b", "c=d", "e=f"]
        result, _ = LambdaContainer._get_debug_settings(runtime, self.debug_options)
        actual = result[4:7]

        self.assertTrue(all(debug_arg in actual for debug_arg in expected_debug_args))

    @parameterized.expand([param(r) for r in RUNTIMES_WITH_ENTRYPOINT])
    def test_must_provide_entrypoint_even_without_debug_args(self, runtime):
        debug_options = DebugContext(debug_ports=[1235], debug_args=None)
        result, _ = LambdaContainer._get_debug_settings(runtime, debug_options)

        self.assertIsNotNone(result)

    @parameterized.expand([(2, "-delveAPI=2"), (2, "-delveAPI 2"), (1, None)])
    def test_delve_api_version_can_be_read_from_debug_args(self, version, debug_args):
        debug_options = DebugContext(debug_ports=[1235], debug_args=debug_args)
        _, env_vars = LambdaContainer._get_debug_settings(Runtime.go1x.value, debug_options)

        self.assertEqual(env_vars.get("_AWS_LAMBDA_GO_DELVE_API_VERSION"), version)


class TestLambdaContainer_get_additional_options(TestCase):
    def test_no_additional_options_when_debug_options_is_none(self):
        debug_options = DebugContext(debug_ports=None)

        result = LambdaContainer._get_additional_options("runtime", debug_options)
        self.assertIsNone(result)

    @parameterized.expand([param(r) for r in RUNTIMES_WITH_ENTRYPOINT if not r.startswith("go")])
    def test_default_value_returned_for_non_go_runtimes(self, runtime):
        debug_options = DebugContext(debug_ports=[1235])

        result = LambdaContainer._get_additional_options(runtime, debug_options)
        self.assertEqual(result, {})

    @parameterized.expand([param(r) for r in RUNTIMES_WITH_ENTRYPOINT if r.startswith("go")])
    def test_go_runtime_returns_additional_options(self, runtime):
        expected = {"security_opt": ["seccomp:unconfined"], "cap_add": ["SYS_PTRACE"]}

        debug_options = DebugContext(debug_ports=[1235])

        result = LambdaContainer._get_additional_options(runtime, debug_options)
        self.assertEqual(result, expected)


class TestLambdaContainer_get_additional_volumes(TestCase):
    @parameterized.expand([param(r) for r in RUNTIMES_WITH_ENTRYPOINT if r.startswith("go")])
    def test_no_additional_volumes_when_debug_options_is_none(self, runtime):
        expected = {}

        debug_options = DebugContext(debug_ports=None)

        result = LambdaContainer._get_additional_volumes(runtime, debug_options)
        self.assertEqual(result, expected)

    @parameterized.expand([param(r) for r in RUNTIMES_WITH_ENTRYPOINT if r.startswith("go")])
    def test_no_additional_volumes_when_debuggr_path_is_none(self, runtime):
        expected = {}
        debug_options = DebugContext(debug_ports=[1234])

        result = LambdaContainer._get_additional_volumes(runtime, debug_options)

        self.assertEqual(result, expected)

    @parameterized.expand([param(r) for r in RUNTIMES_WITH_ENTRYPOINT if r.startswith("go")])
    def test_additional_volumes_returns_volume_with_debugger_path_is_set(self, runtime):
        expected = {
            "/somepath": {"bind": "/tmp/lambci_debug_files", "mode": "ro"},
        }

        debug_options = DebugContext(debug_ports=[1234], debugger_path="/somepath")

        result = LambdaContainer._get_additional_volumes(runtime, debug_options)
        print(result)
        self.assertEqual(result, expected)
