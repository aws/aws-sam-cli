"""
Reads CLI arguments and performs necessary preparation to be able to run the function
"""

import errno
import ipaddress
import json
import logging
import os
import socket
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, TextIO, Tuple, Type, cast

from dotenv import dotenv_values

from samcli.commands._utils.template import TemplateFailedParsingException, TemplateNotFoundException
from samcli.commands.exceptions import ContainersInitializationException
from samcli.commands.local.cli_common.user_exceptions import DebugContextException, InvokeContextException
from samcli.commands.local.lib.debug_context import DebugContext
from samcli.commands.local.lib.local_lambda import LocalLambdaRunner
from samcli.lib.cfn_language_extensions.sam_integration import resolve_language_extensions_enabled
from samcli.lib.intrinsic_resolver.intrinsics_symbol_table import IntrinsicsSymbolTable
from samcli.lib.providers.provider import Function, Stack
from samcli.lib.providers.sam_function_provider import RefreshableSamFunctionProvider, SamFunctionProvider
from samcli.lib.providers.sam_stack_provider import SamLocalStackProvider
from samcli.lib.utils import osutils
from samcli.lib.utils.async_utils import AsyncContext
from samcli.lib.utils.boto_utils import get_boto_client_provider_with_config
from samcli.lib.utils.packagetype import ZIP
from samcli.lib.utils.stream_writer import StreamWriter
from samcli.local.docker.container_client import ContainerClient
from samcli.local.docker.durable_functions_emulator_container import (
    DurableFunctionsEmulatorContainer,
    build_function_configs,
)
from samcli.local.docker.exceptions import ContainerNotStartableException, PortAlreadyInUse
from samcli.local.docker.lambda_image import LambdaImage
from samcli.local.docker.manager import ContainerManager
from samcli.local.lambda_service.durable_routing_endpoint import DurableRoutingEndpoint
from samcli.local.lambdafn.exceptions import FunctionNotFound
from samcli.local.lambdafn.runtime import LambdaRuntime, WarmLambdaRuntime
from samcli.local.layers.layer_downloader import LayerDownloader

LOG = logging.getLogger(__name__)


class InvalidEnvironmentVariablesFileException(InvokeContextException):
    """
    User provided an environment variables file which couldn't be read by SAM CLI
    """


class NoFunctionIdentifierProvidedException(InvokeContextException):
    """
    If template has more than one function defined and user didn't provide any function logical id
    """


class ContainersInitializationMode(Enum):
    EAGER = "EAGER"
    LAZY = "LAZY"


class ContainersMode(Enum):
    WARM = "WARM"
    COLD = "COLD"


class InvokeContext:
    """
    Sets up a context to invoke Lambda functions locally by parsing all command line arguments necessary for the
    invoke.

    ``start-api`` command will also use this class to read and parse invoke related CLI arguments and setup the
    necessary context to invoke.

    This class *must* be used inside a `with` statement as follows:

        with InvokeContext(**kwargs) as context:
            context.local_lambda_runner.invoke(...)

    This class sets up some resources that need to be cleaned up after the context object is used.
    """

    def __init__(
        self,  # pylint: disable=R0914
        template_file: str,
        function_identifier: Optional[str] = None,
        env_vars_file: Optional[str] = None,
        docker_volume_basedir: Optional[str] = None,
        docker_network: Optional[str] = None,
        log_file: Optional[str] = None,
        skip_pull_image: Optional[bool] = None,
        debug_ports: Optional[Tuple[int]] = None,
        debug_args: Optional[str] = None,
        debugger_path: Optional[str] = None,
        container_env_vars_file: Optional[str] = None,
        parameter_overrides: Optional[Dict] = None,
        layer_cache_basedir: Optional[str] = None,
        force_image_build: Optional[bool] = None,
        aws_region: Optional[str] = None,
        aws_profile: Optional[str] = None,
        warm_container_initialization_mode: Optional[str] = None,
        debug_function: Optional[str] = None,
        shutdown: bool = False,
        container_host: Optional[str] = None,
        container_host_interface: Optional[str] = None,
        add_host: Optional[dict] = None,
        invoke_images: Optional[str] = None,
        mount_symlinks: Optional[bool] = False,
        no_mem_limit: Optional[bool] = False,
        no_watch: Optional[bool] = False,
        container_dns: Optional[Tuple[str]] = None,
        function_logical_ids: Optional[Tuple[str, ...]] = None,
        language_extensions: Optional[bool] = None,
    ) -> None:
        """
        Initialize the context

        Parameters
        ----------
        template_file str
            Name or path to template
        function_identifier str
            Identifier of the single function to invoke (used by 'sam local invoke' command)
        env_vars_file str
            Path to a file containing values for environment variables
        docker_volume_basedir str
            Directory for the Docker volume
        docker_network str
            Docker network identifier
        log_file str
            Path to a file to send container output to. If the file does not exist, it will be created
        skip_pull_image bool
            Should we skip pulling the container image?
        aws_profile str
            Name of the profile to fetch AWS credentials from
        debug_ports tuple(int)
            Ports to bind the debugger to
        debug_args str
            Additional arguments passed to the debugger
        debugger_path str
            Path to the directory of the debugger to mount on Docker
        parameter_overrides dict
            Values for the template parameters
        layer_cache_basedir str
            String representing the path to the layer cache directory
        force_image_build bool
            Whether or not to force build the image
        aws_region str
            AWS region to use
        warm_container_initialization_mode str
            Specifies how SAM cli manages the containers when using start-api or start_lambda.
            Two modes are available:
            "EAGER": Containers for every function are loaded at startup and persist between invocations.
            "LAZY": Containers are only loaded when the function is first invoked and persist for additional invocations
        debug_function str
            The Lambda function logicalId that will have the debugging options enabled in case of warm containers
            option is enabled
        shutdown bool
            Optional. If True, perform a SHUTDOWN event when tearing down containers. Default False.
        container_host string
            Optional. Host of locally emulated Lambda container
        container_host_interface string
            Optional. Interface that Docker host binds ports to
        add_host dict
            Optional. Docker extra hosts support from --add-host parameters
        invoke_images dict
            Optional. A dictionary that defines the custom invoke image URI of each function
        mount_symlinks bool
            Optional. Indicates if symlinks should be mounted inside the container
        container_dns tuple
            Optional. Tuple of DNS server IP addresses for the container
        function_logical_ids tuple(str)
            Optional. Tuple of function logical IDs to filter and make available for local execution.
            Used by 'sam local start-api' and 'sam local start-lambda' commands to limit which
            functions from the template are exposed. If not provided, all functions are available.
        """

        self._template_file = template_file
        self._function_identifier = function_identifier
        self._function_logical_ids = function_logical_ids

        # Validate that function_identifier and function_logical_ids aren't both provided
        # function_identifier is for 'sam local invoke' (single function)
        # function_logical_ids is for 'sam local start-lambda' commands (multiple function filter)
        if self._function_identifier and self._function_logical_ids:
            LOG.warning(
                "Both function_identifier and function_logical_ids were provided. "
                "function_identifier is used for 'sam local invoke' to specify a single function, "
                "while function_logical_ids is used for 'sam local start-lambda' to filter functions. "
                "function_identifier will take precedence for single function invocation."
            )

        self._env_vars_file = env_vars_file
        self._docker_volume_basedir = docker_volume_basedir
        self._docker_network = docker_network
        self._log_file = log_file
        self._skip_pull_image = skip_pull_image
        self._debug_ports = debug_ports
        self._debug_args = debug_args
        self._debugger_path = debugger_path
        self._container_env_vars_file = container_env_vars_file
        self._container_dns = container_dns

        self._parameter_overrides = parameter_overrides
        # Override certain CloudFormation pseudo-parameters based on values provided by customer
        self._global_parameter_overrides: Optional[Dict] = None
        if aws_region:
            self._global_parameter_overrides = {"AWS::Region": aws_region}

        self._layer_cache_basedir = layer_cache_basedir
        self._force_image_build = force_image_build
        self._aws_region = aws_region
        self._aws_profile = aws_profile
        self._shutdown = shutdown
        self._add_account_id_to_global()

        self._container_host = container_host
        self._container_host_interface = container_host_interface

        self._extra_hosts: Optional[Dict] = add_host

        self._invoke_images = invoke_images

        self._containers_mode = ContainersMode.COLD
        self._containers_initializing_mode = ContainersInitializationMode.LAZY

        if warm_container_initialization_mode:
            self._containers_mode = ContainersMode.WARM
            self._containers_initializing_mode = ContainersInitializationMode(warm_container_initialization_mode)

        self._debug_function = debug_function

        self._mount_symlinks: Optional[bool] = mount_symlinks
        self._no_mem_limit = no_mem_limit
        self._no_watch = no_watch

        self._language_extensions_enabled = resolve_language_extensions_enabled(language_extensions)

        # Note(xinhol): despite self._function_provider and self._stacks are initialized as None
        # they will be assigned with a non-None value in __enter__() and
        # it is only used in the context (after __enter__ is called)
        # so we can assume they are not Optional here
        self._function_provider: SamFunctionProvider = None  # type: ignore
        self._stacks: List[Stack] = None  # type: ignore
        self._env_vars_value: Optional[Dict] = None
        self._container_env_vars_value: Optional[Dict] = None
        self._log_file_handle: Optional[TextIO] = None
        self._debug_context: Optional[DebugContext] = None
        self._layers_downloader: Optional[LayerDownloader] = None
        self._container_manager: Optional[ContainerManager] = None
        self._lambda_runtimes: Optional[Dict[ContainersMode, LambdaRuntime]] = None
        self._durable_routing_endpoint: Optional[DurableRoutingEndpoint] = None

        self._local_lambda_runner: Optional[LocalLambdaRunner] = None
        self._initialized_container_ids: List[str] = []

    def __enter__(self) -> "InvokeContext":
        """
        Performs some basic checks and returns itself when everything is ready to invoke a Lambda function.

        :returns InvokeContext: Returns this object
        """

        self._stacks = self._get_stacks()

        self._warn_on_unusable_container_networking()

        _function_providers_class: Dict[ContainersMode, Type[SamFunctionProvider]] = {
            ContainersMode.WARM: RefreshableSamFunctionProvider,
            ContainersMode.COLD: SamFunctionProvider,
        }

        _function_providers_args: Dict[ContainersMode, List[Any]] = {
            ContainersMode.WARM: [self._stacks, self._parameter_overrides, self._global_parameter_overrides],
            ContainersMode.COLD: [self._stacks],
        }

        # --no-watch only applies when --warm-containers is set (RefreshableSamFunctionProvider).
        # SamFunctionProvider (cold mode) has no file watcher, so the flag is meaningless there.
        if self._no_watch and self._containers_mode == ContainersMode.COLD:
            self._no_watch = False
            LOG.warning(
                "--no-watch was supplied without --warm-containers; the flag has no effect "
                "without warm containers and will be ignored."
            )

        # don't resolve the code URI immediately if we passed in docker vol by passing True for use_raw_codeuri
        # this way at the end the code URI will get resolved against the basedir option
        if self._docker_volume_basedir:
            _function_providers_args[self._containers_mode].append(True)

        _function_providers_kwargs: Dict[str, Any] = {}

        if self._function_logical_ids:
            _function_providers_kwargs["function_logical_ids"] = self._function_logical_ids

        if self._no_watch and self._containers_mode == ContainersMode.WARM:
            _function_providers_kwargs["no_watch"] = True

        if self._containers_mode == ContainersMode.WARM:
            _function_providers_kwargs["language_extensions_enabled"] = self._language_extensions_enabled

        self._function_provider = _function_providers_class[self._containers_mode](
            *_function_providers_args[self._containers_mode], **_function_providers_kwargs
        )

        # Validate function logical IDs after provider is initialized
        self._validate_function_logical_ids()

        self._env_vars_value = self._get_env_vars_value(self._env_vars_file)
        self._container_env_vars_value = self._get_env_vars_value(self._container_env_vars_file)
        self._log_file_handle = self._setup_log_file(self._log_file)

        # in case of warm containers && debugging is enabled && if debug-function property is not provided, so
        # if the provided template only contains one lambda function, so debug-function will be set to this function
        # if the template contains multiple functions, a warning message "that the debugging option will be ignored"
        # will be printed
        if self._containers_mode == ContainersMode.WARM and self._debug_ports and not self._debug_function:
            if len(self._function_provider.functions) == 1:
                self._debug_function = list(self._function_provider.functions.keys())[0]
            else:
                LOG.info(
                    "Warning: you supplied debugging options but you did not specify the --debug-function option."
                    " To specify which function you want to debug, please use the --debug-function <function-name>"
                )
                # skipp the debugging
                self._debug_ports = None

        self._debug_context = self._get_debug_context(
            self._debug_ports,
            self._debug_args,
            self._debugger_path,
            self._container_env_vars_value,
            self._debug_function,
        )

        self._container_manager = self._get_container_manager(
            self._docker_network, self._skip_pull_image, self._shutdown
        )

        self._create_durable_routing_endpoint()

        # initialize all lambda function containers upfront
        if self._containers_initializing_mode == ContainersInitializationMode.EAGER:
            self._initialized_container_ids = self._initialize_all_functions_containers()

        for func in self._function_provider.get_all():
            if func.packagetype == ZIP and func.inlinecode:
                LOG.warning(
                    "Warning: Inline code found for function %s."
                    " Invocation of inline code is not supported for sam local commands.",
                    func.function_id,
                )
                break

        return self

    def __exit__(self, *args: Any) -> None:
        """
        Cleanup any necessary opened resources
        """

        if self._log_file_handle:
            self._log_file_handle.close()
            self._log_file_handle = None

        # Stop serving chained invokes before their containers are removed
        if self._durable_routing_endpoint:
            self._durable_routing_endpoint.stop()
            self._durable_routing_endpoint = None

        if self._containers_mode == ContainersMode.WARM:
            self._clean_running_containers_and_related_resources()

        # Clean up durable execution resources if lambda runtime was initialized
        if self._lambda_runtimes:
            self.lambda_runtime.clean_runtime_containers()

    def _has_durable_function(self) -> bool:
        return any(function.durable_config is not None for function in self._function_provider.get_all())

    def _durable_emulator_options(self) -> Dict[str, Any]:
        """
        Template's functions, and the region and account its ARNs resolve to, which the emulator needs to
        accept a chained invoke's target
        """
        overrides = self._global_parameter_overrides or {}
        defaults = IntrinsicsSymbolTable.DEFAULT_PSEUDO_PARAM_VALUES
        return {
            "function_configs": build_function_configs(self._function_provider),
            "region": overrides.get(IntrinsicsSymbolTable.AWS_REGION) or defaults[IntrinsicsSymbolTable.AWS_REGION],
            "account_id": overrides.get(IntrinsicsSymbolTable.AWS_ACCOUNT_ID)
            or defaults[IntrinsicsSymbolTable.AWS_ACCOUNT_ID],
        }

    def _create_durable_routing_endpoint(self) -> None:
        """
        Create the endpoint the durable functions emulator sends chained invokes to. The runtime binds it
        when it starts the emulator. An external emulator is not managed by SAM CLI.
        """
        if not self._has_durable_function():
            return
        if os.environ.get(DurableFunctionsEmulatorContainer.ENV_EXTERNAL_EMULATOR_PORT):
            return
        # In cold mode every invoke creates a container, so a chained target with the debug settings would publish
        # the debug port a second time. In warm mode they are kept, so the debug function keeps its container.
        debug_context = self._debug_context if self._containers_mode == ContainersMode.WARM else None
        self._durable_routing_endpoint = DurableRoutingEndpoint(
            self._create_local_lambda_runner(debug_context), stderr=self.stderr
        )
        self.lambda_runtime.durable_routing_endpoint = self._durable_routing_endpoint

    def _initialize_all_functions_containers(self) -> List[str]:
        """
        Create and run a container for each available lambda function

        Returns:
            List[str]: List of container IDs that were created and started
        """
        LOG.info("Initializing the lambda functions containers.")

        container_ids: List[str] = []

        def initialize_function_container(function: Function) -> None:
            function_config = local_lambda_runner.get_invoke_config(function)
            container = lambda_runtime.run(
                container=None,
                function_config=function_config,
                debug_context=self._debug_context,
                container_host=self._container_host,
                container_host_interface=self._container_host_interface,
                extra_hosts=self._extra_hosts,
                container_dns=self._container_dns,
            )

            # Collect container ID in a thread-safe way
            if container and hasattr(container, "id"):
                container_ids.append(container.id)

        try:
            functions = list(self._function_provider.get_all())
            if functions:
                # The runner and runtime are created lazily and without locking. Create them here, before
                # the containers are initialized in parallel, so that every container shares one runtime.
                # Otherwise each thread can create its own, and with it its own durable functions emulator
                # and warm containers that are never cleaned up.
                local_lambda_runner = self.local_lambda_runner
                lambda_runtime = self.lambda_runtime

            async_context = AsyncContext()
            for function in functions:
                async_context.add_async_task(initialize_function_container, function)

            async_context.run_async(default_executor=False)
            LOG.info("Containers created. Waiting for readiness...")
            LOG.debug("Initialized container IDs: %s", container_ids)

            # Wait for all containers to be ready before returning
            if container_ids:
                self._wait_for_containers_readiness(container_ids)
                LOG.info("All containers are ready.")
            else:
                LOG.info("No containers were created.")

            return container_ids
        except KeyboardInterrupt:
            LOG.debug("Ctrl+C was pressed. Aborting containers initialization")
            self._clean_running_containers_and_related_resources()
            raise
        except (PortAlreadyInUse, ContainerNotStartableException) as ex:
            # Both name the flag the user has to change, so surface them instead of the generic
            # wrapper below. The containers created before the failure still have to be released:
            # this runs from __enter__, so __exit__ never gets the chance to clean them up.
            self._clean_running_containers_and_related_resources()
            raise ex
        except Exception as ex:
            LOG.error("Lambda functions containers initialization failed because of %s", ex)
            self._clean_running_containers_and_related_resources()
            raise ContainersInitializationException("Lambda functions containers initialization failed") from ex

    def _wait_for_containers_readiness(self, container_ids: List[str], max_wait_seconds: int = 30) -> None:
        """
        Wait for all containers to be running using native Docker container status.

        Args:
            container_ids: List of container IDs to check
            max_wait_seconds: Maximum time to wait for all containers to be running
        """
        import time

        from samcli.local.docker.utils import get_validated_container_client

        if not container_ids:
            return

        LOG.info("Waiting for %d containers to be running...", len(container_ids))
        docker_client = get_validated_container_client()
        start_time = time.time()

        while time.time() - start_time < max_wait_seconds:
            running_containers = 0

            for container_id in container_ids:
                try:
                    container = docker_client.containers.get(container_id)

                    # Check if container is running
                    if container.status == "running":
                        running_containers += 1

                except Exception as e:
                    LOG.debug("Error checking container %s: %s", container_id[:12], e)
                    continue

            if running_containers == len(container_ids):
                elapsed = time.time() - start_time
                LOG.info("All %d containers running after %.1f seconds", len(container_ids), elapsed)
                return

            # Log progress every 10 seconds
            elapsed = time.time() - start_time
            if int(elapsed) % 10 == 0 and elapsed > 0:
                LOG.info(
                    "Container status: %d/%d running after %.1f seconds",
                    running_containers,
                    len(container_ids),
                    elapsed,
                )

            time.sleep(0.5)  # Check every 500ms

        # Timeout reached
        elapsed = time.time() - start_time
        running_containers = sum(1 for cid in container_ids if self._is_container_running(docker_client, cid))

        if running_containers < len(container_ids):
            LOG.warning(
                "Container startup timeout after %.1f seconds. %d/%d containers running",
                elapsed,
                running_containers,
                len(container_ids),
            )
        else:
            LOG.info("All containers running after %.1f seconds", elapsed)

    def _is_container_running(self, docker_client: ContainerClient, container_id: str) -> bool:
        """
        Check if a container is currently running.

        Args:
            docker_client: Docker client instance
            container_id: Container ID to check

        Returns:
            bool: True if container is running, False otherwise
        """
        try:
            container = docker_client.containers.get(container_id)
            return bool(container.status == "running")
        except Exception as e:
            LOG.debug("Error checking container %s: %s", container_id[:12], e)
            return False

    def _clean_running_containers_and_related_resources(self) -> None:
        """
        Clean the running containers and any other related open resources,
        it is only used when self.lambda_runtime is a WarmLambdaRuntime
        """
        cast(WarmLambdaRuntime, self.lambda_runtime).clean_running_containers_and_related_resources()
        cast(RefreshableSamFunctionProvider, self._function_provider).stop_observer()

    @staticmethod
    def _resolves_to_loopback(host: str) -> bool:
        """
        Returns True if the given address or hostname refers to a loopback interface.

        A hostname that cannot be resolved is reported as non-loopback: SAM CLI cannot tell
        what it points at, and an unresolvable container host will not be reachable either.
        """
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass

        try:
            # getaddrinfo rather than gethostbyname: the latter resolves IPv4 only, so an
            # IPv6-only name would look unresolvable and be reported as non-loopback.
            address_infos = socket.getaddrinfo(host, None)
        except (OSError, UnicodeError):
            # Unresolvable, or not even encodable as a hostname: getaddrinfo runs the name
            # through the idna codec first, which raises UnicodeError (a ValueError, not an
            # OSError) for something like a label over 63 characters. This check only emits
            # a warning, so a malformed flag value must not abort the command.
            return False

        for address_info in address_infos:
            # Drop any IPv6 scope id ("fe80::1%eth0") before parsing the address.
            address = str(address_info[4][0]).partition("%")[0]
            try:
                if ipaddress.ip_address(address).is_loopback:
                    return True
            except ValueError:
                continue

        return False

    def _warn_on_unusable_container_networking(self) -> None:
        """
        Warns about container networking options that cannot work as written.

        Both checks are warnings rather than errors: the combinations below do not fail
        for every Docker setup, and the same flags are already relied upon by working
        configurations that should keep running.
        """
        # The interface is checked first on purpose: it is normally an IP literal, so it costs
        # a parse, while the container host is normally a name and costs a DNS lookup. Ordering
        # them this way skips that lookup on every run whose interface is not loopback.
        if (
            self._container_host
            and self._container_host_interface
            and self._resolves_to_loopback(self._container_host_interface)
            and not self._resolves_to_loopback(self._container_host)
        ):
            # Stated as a likely cause rather than a certain one. Whether a loopback-bound port
            # is reachable through the given container host depends on the engine: it is not on
            # a Linux engine, where this was measured, but --container-host's own help suggests
            # host.docker.internal for running SAM CLI in a container on macOS, and that
            # combination can work on Docker Desktop. Promising a timeout would be wrong there,
            # and would push those users to 0.0.0.0 for no reason.
            LOG.warning(
                "--container-host is %s while the Lambda container's port is published on %s, a loopback "
                "address of the machine running the container engine. If invocations time out while "
                "connecting to the container, this is the likely cause: on engines where a loopback-bound "
                "port is not reachable through %s, the port is published where %s cannot reach it. Passing "
                "--container-host-interface with an address reachable from %s, such as the bridge gateway, "
                "resolves it. 0.0.0.0 works too but publishes the container's unauthenticated invoke "
                "endpoint on every interface of the machine running the container engine.",
                self._container_host,
                self._container_host_interface,
                self._container_host,
                self._container_host,
                self._container_host,
            )

        if self._docker_network == "host":
            LOG.warning(
                "--docker-network host has no effect and is ignored. Lambda containers are created on the "
                "default bridge network, and a container's network namespace is fixed at creation, so it "
                "cannot be moved into the host namespace afterwards. Omit the flag for the same behaviour, "
                "or pass the name of a user-defined network for the containers to join."
            )

    def _validate_function_logical_ids(self) -> None:
        """
        Validates that all provided function logical IDs exist in the template.
        Raises FunctionNotFound with helpful error message if validation fails.
        """
        if not self._function_logical_ids:
            return  # No filtering requested

        # Get all available function names/IDs from the provider
        all_functions_set = set()
        for func in self._function_provider.get_all():
            all_functions_set.add(func.name)
            all_functions_set.add(func.function_id)
            if func.functionname:
                all_functions_set.add(func.functionname)

        # Check for invalid IDs
        invalid_ids = set(self._function_logical_ids) - all_functions_set

        if invalid_ids:
            # Get all available function full paths, matching sam local invoke pattern
            all_function_full_paths = [f.full_path for f in self._function_provider.get_all()]

            # Format message to match sam local invoke pattern exactly
            invalid_functions_str = ", ".join(sorted(invalid_ids))
            available_function_message = "{} not found. Possible options in your template: {}".format(
                invalid_functions_str, all_function_full_paths
            )
            LOG.info(available_function_message)

            raise FunctionNotFound("Unable to find Function(s) with name(s) '{}'".format(invalid_functions_str))

    def _add_account_id_to_global(self) -> None:
        """
        Attempts to get the Account ID from the current session
        If there is no current session, the standard parameter override for
        AWS::AccountId is used
        """
        client_provider = get_boto_client_provider_with_config(region=self._aws_region, profile=self._aws_profile)

        sts = client_provider("sts")

        try:
            account_id = sts.get_caller_identity().get("Account")
            if account_id:
                if self._global_parameter_overrides is None:
                    self._global_parameter_overrides = {}
                self._global_parameter_overrides["AWS::AccountId"] = account_id
        except Exception:
            LOG.warning("No current session found, using default AWS::AccountId")

    @property
    def function_identifier(self) -> str:
        """
        Returns identifier of the function to invoke. If no function identifier is provided, this method will return
        logicalID of the only function from the template

        :return string: Name of the function
        :raises InvokeContextException: If function identifier is not provided
        """
        if self._function_identifier:
            return self._function_identifier

        # Function Identifier is *not* provided. If there is only one function in the template,
        # default to it.

        all_functions = list(self._function_provider.get_all())
        if len(all_functions) == 1:
            return all_functions[0].name

        # Get all the available function names to print helpful exception message
        all_function_full_paths = [f.full_path for f in all_functions]

        # There are more functions in the template, and function identifier is not provided, hence raise.
        raise NoFunctionIdentifierProvidedException(
            "You must provide a function logical ID when there are more than one functions in your template. "
            "Possible options in your template: {}".format(all_function_full_paths)
        )

    @property
    def language_extensions_enabled(self) -> bool:
        """
        Returns whether CloudFormation language extensions are enabled.

        :return bool: True if language extensions should be processed, False otherwise
        """
        return self._language_extensions_enabled

    @property
    def lambda_runtime(self) -> LambdaRuntime:
        if not self._lambda_runtimes:
            layer_downloader = LayerDownloader(
                self._layer_cache_basedir, self.get_cwd(), self._stacks, mount_symlinks=self._mount_symlinks
            )
            image_builder = LambdaImage(
                layer_downloader, self._skip_pull_image, self._force_image_build, invoke_images=self._invoke_images
            )
            durable_emulator_options = self._durable_emulator_options() if self._has_durable_function() else None
            self._lambda_runtimes = {
                ContainersMode.WARM: WarmLambdaRuntime(
                    self._container_manager,
                    image_builder,
                    mount_symlinks=self._mount_symlinks,
                    no_mem_limit=self._no_mem_limit,
                    no_watch=self._no_watch,
                    durable_emulator_options=durable_emulator_options,
                ),
                ContainersMode.COLD: LambdaRuntime(
                    self._container_manager,
                    image_builder,
                    mount_symlinks=self._mount_symlinks,
                    no_mem_limit=self._no_mem_limit,
                    durable_emulator_options=durable_emulator_options,
                ),
            }
        return self._lambda_runtimes[self._containers_mode]

    @property
    def local_lambda_runner(self) -> LocalLambdaRunner:
        """
        Returns an instance of the runner capable of running Lambda functions locally

        :return samcli.commands.local.lib.local_lambda.LocalLambdaRunner: Runner configured to run Lambda functions
            locally
        """
        if self._local_lambda_runner:
            return self._local_lambda_runner

        self._local_lambda_runner = self._create_local_lambda_runner(self._debug_context)
        return self._local_lambda_runner

    def _create_local_lambda_runner(self, debug_context: Optional[DebugContext]) -> LocalLambdaRunner:
        real_path = str(os.path.dirname(os.path.abspath(self._template_file)))

        return LocalLambdaRunner(
            local_runtime=self.lambda_runtime,
            function_provider=self._function_provider,
            cwd=self.get_cwd(),
            real_path=real_path,
            aws_profile=self._aws_profile,
            aws_region=self._aws_region,
            env_vars_values=self._env_vars_value,
            debug_context=debug_context,
            container_host=self._container_host,
            container_host_interface=self._container_host_interface,
            extra_hosts=self._extra_hosts,
            container_dns=self._container_dns,
        )

    @property
    def initialized_container_ids(self) -> List[str]:
        """
        Returns the list of container IDs that were initialized in EAGER mode

        Returns:
            List[str]: List of container IDs, empty if not in EAGER mode or not initialized
        """
        return self._initialized_container_ids

    @property
    def function_logical_ids(self) -> Optional[Tuple[str, ...]]:
        """
        Returns the tuple of function logical IDs to filter, if provided.

        This is used by 'sam local start-lambda' commands
        to limit which functions from the template are made available for local execution.
        This is different from function_identifier which is used by 'sam local invoke'
        to specify a single function to invoke.

        Returns:
            Optional[Tuple[str, ...]]: Tuple of function logical IDs or None if no filter
        """
        return self._function_logical_ids

    @property
    def stdout(self) -> StreamWriter:
        """
        Returns stream writer for stdout to output Lambda function logs to

        Returns
        -------
        samcli.lib.utils.stream_writer.StreamWriter
            Stream writer for stdout
        """
        stream = self._log_file_handle if self._log_file_handle else osutils.stdout()
        return StreamWriter(stream, auto_flush=True)

    @property
    def stderr(self) -> StreamWriter:
        """
        Returns stream writer for stderr to output Lambda function errors to

        Returns
        -------
        samcli.lib.utils.stream_writer.StreamWriter
            Stream writer for stderr
        """
        stream = self._log_file_handle if self._log_file_handle else osutils.stderr()
        return StreamWriter(stream, auto_flush=True)

    @property
    def stacks(self) -> List[Stack]:
        """
        Returns the list of stacks (including the root stack and all children stacks)

        :return list: list of stacks
        """
        return self._function_provider.stacks

    def get_cwd(self) -> str:
        """
        Get the working directory. This is usually relative to the directory that contains the template. If a Docker
        volume location is specified, it takes preference

        All Lambda function code paths are resolved relative to this working directory

        :return string: Working directory
        """

        cwd = os.path.dirname(os.path.abspath(self._template_file))
        if self._docker_volume_basedir:
            cwd = self._docker_volume_basedir

        return cwd

    @property
    def _is_debugging(self) -> bool:
        return bool(self._debug_context)

    def _get_stacks(self) -> List[Stack]:
        try:
            stacks, _ = SamLocalStackProvider.get_stacks(
                self._template_file,
                parameter_overrides=self._parameter_overrides,
                global_parameter_overrides=self._global_parameter_overrides,
                language_extensions_enabled=self._language_extensions_enabled,
            )
            return stacks
        except (TemplateNotFoundException, TemplateFailedParsingException) as ex:
            LOG.debug("Can't read stacks information, either template is not found or it is invalid", exc_info=ex)
            raise ex

    @staticmethod
    def _get_env_vars_value(filename: Optional[str]) -> Optional[Dict]:
        """
        If the user provided a file containing values of environment variables, this method will read the file and
        return its value. Supports both JSON and .env file formats with automatic detection.

        :param string filename: Path to file containing environment variable values
        :return dict: Value of environment variables, if provided. None otherwise
        :raises InvokeContextException: If the file was not found or could not be parsed as JSON or .env format
        """
        if not filename:
            return None

        # Try to read the file and parse it as JSON or .env
        try:
            with open(filename, "r") as fp:
                content = fp.read()

            # Try JSON first (most common and fastest to validate)
            try:
                return cast(Dict, json.loads(content))
            except json.JSONDecodeError:
                # If JSON parsing fails, try .env format
                LOG.debug("Failed to parse %s as JSON, attempting .env format", filename)
                return InvokeContext._parse_dotenv_file(filename)

        except Exception as ex:
            raise InvalidEnvironmentVariablesFileException(
                "Could not read environment variables overrides from file {}: {}".format(filename, str(ex))
            ) from ex

    @staticmethod
    def _parse_dotenv_file(filename: str) -> Dict:
        """
        Parse a .env file and return environment variables wrapped in Parameters structure.
        All variables from .env files are treated as global variables that apply to all functions.

        :param filename: Path to .env file
        :return: Dict with Parameters key containing parsed environment variables
        :raises InvalidEnvironmentVariablesFileException: If .env file contains no valid key-value pairs
        """
        env_dict = dotenv_values(filename)
        if not env_dict:
            raise InvalidEnvironmentVariablesFileException(
                "Could not read environment variables overrides from file {}: "
                "file is not in valid JSON or .env format".format(filename)
            )
        # Wrap in Parameters structure for consistency with JSON global variables format
        return {"Parameters": dict(env_dict)}

    @staticmethod
    def _setup_log_file(log_file: Optional[str]) -> Optional[TextIO]:
        """
        Open a log file if necessary and return the file handle. This will create a file if it does not exist

        :param string log_file: Path to a file where the logs should be written to
        :return: Handle to the opened log file, if necessary. None otherwise
        """
        if not log_file:
            return None

        return open(log_file, "w", encoding="utf8")

    @staticmethod
    def _get_debug_context(
        debug_ports: Optional[Tuple[int]],
        debug_args: Optional[str],
        debugger_path: Optional[str],
        container_env_vars: Optional[Dict[str, str]],
        debug_function: Optional[str] = None,
    ) -> DebugContext:
        """
        Creates a DebugContext if the InvokeContext is in a debugging mode

        Parameters
        ----------
        debug_ports tuple(int)
             Ports to bind the debugger to
        debug_args str
            Additional arguments passed to the debugger
        debugger_path str
            Path to the directory of the debugger to mount on Docker
        container_env_vars dict
            Dictionary containing debugging based environmental variables.
        debug_function str
            The Lambda function logicalId that will have the debugging options enabled in case of warm containers
            option is enabled

        Returns
        -------
        samcli.commands.local.lib.debug_context.DebugContext
            Object representing the DebugContext

        Raises
        ------
        samcli.commands.local.cli_common.user_exceptions.DebugContext
            When the debugger_path is not valid
        """
        if debug_ports and debugger_path:
            try:
                debugger = Path(debugger_path).resolve(strict=True)
            except OSError as error:
                if error.errno == errno.ENOENT:
                    raise DebugContextException("'{}' could not be found.".format(debugger_path)) from error

                raise error

            if not debugger.is_dir():
                raise DebugContextException("'{}' should be a directory with the debugger in it.".format(debugger_path))
            debugger_path = str(debugger)

        return DebugContext(
            debug_ports=debug_ports,
            debug_args=debug_args,
            debugger_path=debugger_path,
            debug_function=debug_function,
            container_env_vars=container_env_vars,
        )

    @staticmethod
    def _get_container_manager(
        docker_network: Optional[str], skip_pull_image: Optional[bool], shutdown: Optional[bool]
    ) -> ContainerManager:
        """
        Creates a ContainerManager with specified options

        Parameters
        ----------
        docker_network str
            Docker network identifier
        skip_pull_image bool
            Should the manager skip pulling the image
        shutdown bool
            Should SHUTDOWN events be sent when tearing down image

        Returns
        -------
        samcli.local.docker.manager.ContainerManager
            Object representing Docker container manager
        """

        return ContainerManager(
            docker_network_id=docker_network, skip_pull_image=skip_pull_image, do_shutdown_event=shutdown
        )
