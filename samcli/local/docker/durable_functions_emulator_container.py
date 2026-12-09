"""
Container for AWS Lambda Durable Functions Emulator.
"""

import hashlib
import json
import logging
import os
import socket
import time
import uuid
from http import HTTPStatus
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import docker
import requests

from samcli.commands.exceptions import UserException
from samcli.lib.build.utils import _get_host_architecture
from samcli.lib.clients.lambda_client import DurableFunctionsClient
from samcli.lib.providers.provider import Function
from samcli.local.docker.container_client import ContainerClient
from samcli.local.docker.utils import (
    get_validated_container_client,
    is_image_current,
    to_posix_path,
)

LOG = logging.getLogger(__name__)


class DurableFunctionsEmulatorContainer:
    """
    Manages the durable functions emulator container.
    """

    _RAPID_SOURCE_PATH = Path(__file__).parent.joinpath("..", "rapid").resolve()
    _EMULATOR_IMAGE_PREFIX = "public.ecr.aws/durable-functions/aws-durable-execution-emulator"
    _CONTAINER_NAME = "sam-durable-execution-emulator"
    _EMULATOR_DATA_DIR_NAME = ".durable-executions-local"
    _EMULATOR_DEFAULT_STORE_TYPE = "sqlite"
    EMULATOR_PORT = 9014

    """
    The emulator and the durable Lambda containers talk to each other over this network by container
    name, so neither has to publish a port on anything but the loopback interface of the host.
    """
    NETWORK_NAME = "sam-durable-execution"
    _HOST_INTERFACE = "127.0.0.1"

    """
    Allow overriding the emulator to a local instance of the emulator server.
    This is useful for testing changes in the underlying testing library that
    implements the state management logic.
    """
    ENV_EXTERNAL_EMULATOR_PORT = "DURABLE_EXECUTIONS_EXTERNAL_EMULATOR_PORT"

    """
    Allow overriding the emulator to use a different storetype. The valid options
    are either sqlite (default), or filesystem. The filesystem has a more verbose
    persistence style which can be useful for debugging.
    """
    ENV_STORE_TYPE = "DURABLE_EXECUTIONS_STORE_TYPE"

    """
    Allow overriding the timescale used by the emulator. For example, if you have
    a context.wait(3 months), you probably don't want to actually wait 3 months in
    a local development loop. This lets you override that!
    """
    ENV_TIME_SCALE = "DURABLE_EXECUTIONS_TIME_SCALE"

    """
    Capture the logs from the emulator on cleanup - this can be useful for debugging
    what happened, since once the container is gone, the logs are too.
    """
    ENV_CAPTURE_LOGS = "DURABLE_EXECUTIONS_CAPTURE_LOGS"

    """
    Allow overriding the container name. This enables running multiple emulator containers
    simultaneously without conflicts.
    """
    ENV_CONTAINER_NAME = "DURABLE_EXECUTIONS_CONTAINER_NAME"

    """
    Allow overriding the emulator port. This enables running multiple emulator containers
    on different ports simultaneously.
    """
    ENV_EMULATOR_PORT = "DURABLE_EXECUTIONS_EMULATOR_PORT"

    """
    Allow pinning to a specific emulator image tag/version
    """
    ENV_EMULATOR_IMAGE_TAG = "DURABLE_EXECUTIONS_EMULATOR_IMAGE_TAG"
    _INLINE_CONFIG_LIMIT = 65536
    _DATA_DIR = "/tmp/.durable-executions-local"
    _DEFAULT_LAMBDA_ENDPOINT = "http://host.docker.internal:3001"

    def __init__(
        self,
        container_client=None,
        existing_container=None,
        skip_pull_image=False,
        lambda_endpoint: Optional[str] = None,
        function_configs: Optional[Dict[str, Any]] = None,
    ):
        self._container_client_param = container_client
        self._validated_container_client: Optional[ContainerClient] = None
        self.container = existing_container
        self.lambda_client: Optional[DurableFunctionsClient] = None
        self._skip_pull_image = skip_pull_image
        self.lambda_endpoint = lambda_endpoint
        self._function_configs = function_configs
        self._session_id: Optional[str] = None

        self.port = self._get_emulator_port()

        if self._is_external_emulator():
            self._container_name = None  # Not needed in external mode
            LOG.info(f"Using external durable functions emulator: localhost:{self.port}")
        else:
            self._container_name = self._get_emulator_container_name()
            LOG.debug(f"Emulator port: {self.port}")

    def _is_external_emulator(self):
        """Check if we're using an external emulator via environment variable."""
        return bool(os.environ.get(self.ENV_EXTERNAL_EMULATOR_PORT))

    def _get_emulator_container_name(self):
        """Get container name from environment variable or use default."""
        return os.environ.get(self.ENV_CONTAINER_NAME, self._CONTAINER_NAME)

    @property
    def network_endpoint(self):
        """URL that containers on NETWORK_NAME use to reach the emulator."""
        return f"http://{self._container_name}:{self.port}"

    def get_or_create_network(self):
        """Get the network shared with the durable Lambda containers, creating it if needed."""
        try:
            return self._container_client.networks.get(self.NETWORK_NAME)
        except docker.errors.NotFound:
            pass
        try:
            return self._container_client.networks.create(self.NETWORK_NAME, driver="bridge", check_duplicate=True)
        except docker.errors.APIError as create_error:
            # The create fails if another SAM CLI process created the network after the lookup, in which
            # case it exists now. Otherwise the create failed for a real reason, so report that one.
            try:
                return self._container_client.networks.get(self.NETWORK_NAME)
            except docker.errors.NotFound:
                raise UserException(
                    f"Failed to create the {self.NETWORK_NAME} network for durable functions: {create_error}",
                    wrapped_from=create_error.__class__.__name__,
                ) from create_error

    @staticmethod
    def _cmd_flag(cmd: List[str], flag: str) -> Optional[str]:
        """Return value for ``flag`` from ``cmd``, or None."""
        prefix = f"{flag}="
        for idx, arg in enumerate(cmd):
            if arg == flag and idx + 1 < len(cmd):
                return cmd[idx + 1]
            if isinstance(arg, str) and arg.startswith(prefix):
                return arg[len(prefix) :]
        return None

    def _function_configs_spec(self) -> Optional[Tuple[str, Optional[str]]]:
        """Return ``(flag_value, file_body)`` for ``--function-configs``."""
        if self._function_configs is None:
            return None
        serialized = json.dumps(self._function_configs, sort_keys=True, separators=(",", ":"))
        if len(serialized.encode("utf-8")) <= self._INLINE_CONFIG_LIMIT:
            return serialized, None
        digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:12]
        return f"file://{self._DATA_DIR}/function-configs-{digest}.json", serialized

    @staticmethod
    def _is_endpoint_active(endpoint: Optional[str]) -> bool:
        """Return True if a host TCP listener responds on ``endpoint``."""
        if not endpoint:
            return False
        parsed = urlparse(endpoint)
        if not parsed.hostname or not parsed.port:
            return False
        hosts = ["127.0.0.1", parsed.hostname] if parsed.hostname == "host.docker.internal" else [parsed.hostname]
        for host in hosts:
            try:
                with socket.create_connection((host, parsed.port), timeout=0.2):
                    return True
            except OSError:
                continue
        return False

    def _has_valid_network(self, container) -> bool:
        """Whether ``container`` is attached to NETWORK_NAME and bound only to loopback."""
        attrs = container.attrs or {}
        net_settings = attrs.get("NetworkSettings") or {}
        networks = net_settings.get("Networks") or {}
        host_ips = [
            b.get("HostIp")
            for bindings in (net_settings.get("Ports"), (attrs.get("HostConfig") or {}).get("PortBindings"))
            for port in (bindings or {}).values()
            for b in (port or [])
        ]
        return self.NETWORK_NAME in networks and bool(host_ips) and all(ip == self._HOST_INTERFACE for ip in host_ips)

    def _is_reusable(self, container) -> bool:
        """Whether a running emulator container matches network isolation and config."""
        if not self._has_valid_network(container):
            return False
        cmd = ((container.attrs or {}).get("Config") or {}).get("Cmd") or []
        if self.lambda_endpoint is not None and self._cmd_flag(cmd, "--lambda-endpoint") != self.lambda_endpoint:
            return False
        spec = self._function_configs_spec()
        if spec is not None and self._cmd_flag(cmd, "--function-configs") != spec[0]:
            return False
        return True

    def _get_port(self, external_port_env_var, override_port_env_var, default_port):
        """
        Get port from environment variables. External emulator port takes first priority,
        followed by any override set.

        Args:
            external_port_env_var: External emulator port environment variable
            override_port_env_var: Override port environment variable
            default_port: Default port if neither environment variable is set

        Returns:
            int: The port number

        Raises:
            RuntimeError: If port value is not a valid integer
        """
        port_str = os.environ.get(external_port_env_var) or os.environ.get(override_port_env_var)
        if port_str:
            try:
                return int(port_str)
            except ValueError:
                env_var = external_port_env_var if os.environ.get(external_port_env_var) else override_port_env_var
                raise RuntimeError(f"Invalid port number in {env_var}: {port_str}")
        return default_port

    def _get_emulator_port(self):
        """
        Get the emulator port from environment variable or use default.

        External emulator mode allows developers to run against their own local testing server
        directly, skipping container creation for a faster development loop instead of needing
        to build a new emulator image.
        """
        return self._get_port(self.ENV_EXTERNAL_EMULATOR_PORT, self.ENV_EMULATOR_PORT, self.EMULATOR_PORT)

    def _get_emulator_image_tag(self):
        """Get the emulator image tag from environment variable or use default."""
        return os.environ.get(self.ENV_EMULATOR_IMAGE_TAG, "latest")

    def _get_emulator_image(self):
        """Get the full emulator image name with tag."""
        return f"{self._EMULATOR_IMAGE_PREFIX}:{self._get_emulator_image_tag()}"

    def _get_emulator_store_type(self):
        """Get the store type from environment variable or use default."""
        store_type = os.environ.get(self.ENV_STORE_TYPE, self._EMULATOR_DEFAULT_STORE_TYPE)
        LOG.debug(f"Creating durable functions emulator container with store type: {store_type}")
        return store_type

    def _get_emulator_time_scale(self):
        """Get the execution time scale from environment variable or use default timescale of 1."""
        return os.environ.get(self.ENV_TIME_SCALE, "1")

    def _get_emulator_data_dir(self):
        """Get the path to the emulator data directory."""
        base = os.path.join(os.getcwd(), self._EMULATOR_DATA_DIR_NAME)
        return os.path.join(base, self._session_id) if self._session_id else base

    def _capture_emulator_logs(self):
        """Capture and save emulator container logs to file."""
        if not os.environ.get(self.ENV_CAPTURE_LOGS) or not self.container:
            return

        try:
            logs = self.container.logs().decode("utf-8")
            emulator_data_dir = self._get_emulator_data_dir()
            timestamp = time.strftime("%Y-%m-%dT%H-%M-%S")
            log_file = os.path.join(emulator_data_dir, f"durable-execution-emulator-{timestamp}.log")
            with open(log_file, "w") as f:
                f.write(logs)
            LOG.info(f"Emulator logs saved to {log_file}")
        except Exception as e:
            LOG.warning(f"Failed to capture emulator logs: {e}")

    def _get_emulator_environment(self):
        """
        Get the environment variables for the emulator container.
        """
        return {
            "DURABLE_EXECUTION_TIME_SCALE": self._get_emulator_time_scale(),
        }

    @property
    def _container_client(self) -> ContainerClient:
        """
        Lazy initialization of the container client (Docker or Finch).
        Only validates the container runtime when actually accessed.
        This prevents unnecessary container runtime validation for builds that don't require containers.
        """
        if self._validated_container_client is None:
            self._validated_container_client = self._container_client_param or get_validated_container_client()
        return self._validated_container_client

    def _get_emulator_binary_name(self):
        """Get the emulator binary name based on current architecture."""
        arch = _get_host_architecture()
        return f"aws-durable-execution-emulator-{arch}"

    def _pull_image_if_needed(self):
        local_image_exists = False
        """Pull the emulator image if it doesn't exist locally or is out of date."""
        try:
            self._container_client.images.get(self._get_emulator_image())
            local_image_exists = True
            LOG.debug(f"Emulator image {self._get_emulator_image()} exists locally")
            if is_image_current(self._container_client, self._get_emulator_image()):
                LOG.debug("Local emulator image is up-to-date")
                return

            LOG.debug("Local image is out of date and will be updated to the latest version")
        except docker.errors.ImageNotFound:
            LOG.debug(f"Pulling emulator image {self._get_emulator_image()}...")

        try:
            if self._skip_pull_image and local_image_exists:
                LOG.debug("Skipping pulling new emulator image")
                return
            self._container_client.pull_image_and_wait(self._get_emulator_image())
            LOG.info(f"Successfully pulled image {self._get_emulator_image()}")
        except Exception as e:
            if local_image_exists:
                LOG.debug(
                    f"Using existing local emulator image since we failed to pull emulator image "
                    f"{self._get_emulator_image()}: {e}"
                )
            else:
                raise UserException(
                    f"Failed to pull emulator image {self._get_emulator_image()}: {e}",
                    wrapped_from=e.__class__.__name__,
                ) from e

    def start(self):
        """Start the emulator container."""
        # Skip starting container if using external emulator
        if self._is_external_emulator():
            LOG.info("Using external durable functions emulator, skipping container start")
            return

        """
        Create persistent volume for execution data to be stored in.
        This will be at the current working directory. If a user is running `sam local invoke` in the same
        directory as their SAM template, then they will see this `.durable-executions-local/` directory there.
        """
        emulator_data_dir = self._get_emulator_data_dir()
        os.makedirs(emulator_data_dir, exist_ok=True)

        volumes = {
            to_posix_path(emulator_data_dir): {"bind": self._DATA_DIR, "mode": "rw"},
        }

        command = [
            "dex-local-runner",
            "start-server",
            "--host",
            "0.0.0.0",
            "--port",
            str(self.port),
            "--log-level",
            "DEBUG",
            "--lambda-endpoint",
            self.lambda_endpoint or self._DEFAULT_LAMBDA_ENDPOINT,
            "--store-type",
            self._get_emulator_store_type(),
            "--store-path",
            f"{self._DATA_DIR}/durable-executions.db",  # this is the path within the container
        ]

        configs_spec = self._function_configs_spec()
        if configs_spec is not None:
            configs_arg, large_file_contents = configs_spec
            if large_file_contents is not None:
                filename = configs_arg.rsplit("/", 1)[-1]
                with open(os.path.join(emulator_data_dir, filename), "w", encoding="utf-8") as fp:
                    fp.write(large_file_contents)
            command.extend(["--function-configs", configs_arg])

        self._pull_image_if_needed()
        self.get_or_create_network()

        LOG.debug(f"Creating container with name={self._container_name}, port={self.port}")
        self.container = self._container_client.containers.create(
            image=self._get_emulator_image(),
            command=command,
            name=self._container_name,
            # Only SAM CLI on this host talks to the published port; containers use NETWORK_NAME.
            ports={f"{self.port}/tcp": (self._HOST_INTERFACE, self.port)},
            network=self.NETWORK_NAME,
            volumes=volumes,
            environment=self._get_emulator_environment(),
            working_dir=self._DATA_DIR,
            extra_hosts={"host.docker.internal": "host-gateway"},
        )

        # Start the container
        self.container.start()

        # Wait for container to be ready
        self._wait_for_ready()

        # Create lambda client after container is ready
        self.lambda_client = DurableFunctionsClient.create(host="localhost", port=self.port)

        LOG.debug(f"Durable Functions Emulator container started: {self.container.short_id}")

    def start_or_attach(self) -> bool:
        """Create and start a new container or attach to an existing one if available.
        For external emulators, just creates the lambda client.

        Returns:
            bool: True if a running container was attached to, False if a new container was started
        """
        # Handle external emulator
        if self._is_external_emulator():
            self.lambda_client = DurableFunctionsClient.create(host="localhost", port=self.port)
            return True

        try:
            LOG.debug(f"Looking for existing container: {self._container_name}")
            existing_container = self._container_client.containers.get(self._container_name)
        except Exception:
            LOG.debug("No existing container found, creating new one")
            existing_container = None

        if existing_container is not None:
            LOG.debug(f"Found existing container {self._container_name} with status: {existing_container.status}")

            if existing_container.status == "running":
                if self._is_reusable(existing_container):
                    LOG.debug("Reusing existing running emulator container")
                    self.container = existing_container
                    self.lambda_client = DurableFunctionsClient.create(host="localhost", port=self.port)
                    return True
                # Leave another live session's isolated emulator intact only while its callback endpoint is active.
                cmd = ((existing_container.attrs or {}).get("Config") or {}).get("Cmd") or []
                endpoint = self._cmd_flag(cmd, "--lambda-endpoint")
                is_legacy_default = (
                    endpoint == self._DEFAULT_LAMBDA_ENDPOINT and self._cmd_flag(cmd, "--function-configs") is None
                )
                if (
                    self._has_valid_network(existing_container)
                    and not os.environ.get(self.ENV_CONTAINER_NAME)
                    and not os.environ.get(self.ENV_EMULATOR_PORT)
                    and not is_legacy_default
                    and self._is_endpoint_active(endpoint)
                ):
                    old_name = self._container_name
                    self._session_id = uuid.uuid4().hex[:8]
                    self._container_name = f"{self._CONTAINER_NAME}-{self._session_id}"
                    with socket.socket() as sock:
                        sock.bind((self._HOST_INTERFACE, 0))
                        self.port = int(sock.getsockname()[1])
                    LOG.info(
                        "Durable emulator %s is active in another session; starting isolated emulator %s "
                        "(set %s=%s and %s=%s for execution commands)",
                        old_name,
                        self._container_name,
                        self.ENV_CONTAINER_NAME,
                        self._container_name,
                        self.ENV_EMULATOR_PORT,
                        self.port,
                    )
                    try:
                        self.start()
                    except Exception:
                        self.stop()
                        raise
                    return False

            try:
                existing_container.stop()
                existing_container.remove()
            except Exception as e:
                LOG.warning(f"Could not remove existing container: {e}")

        # Create new container
        self.start()
        return False

    def stop(self):
        """Stop and remove the emulator container."""
        if self._is_external_emulator():
            return

        if self.container:
            try:
                self._capture_emulator_logs()
                self.container.stop()
                self.container.remove()
                LOG.debug("Durable Functions Emulator container stopped and removed")
            except docker.errors.NotFound:
                # Container already removed, ignore
                LOG.debug("Container already removed, skipping cleanup")
            except Exception as e:
                LOG.error(f"Error stopping Durable Functions Emulator container: {e}")
            finally:
                self.container = None

    def is_running(self):
        """Check if the emulator container is running."""
        if not self.container:
            return False
        try:
            self.container.reload()
            return self.container.status == "running"
        except Exception:
            return False

    def get_logs(self, tail=50):
        """Get logs from the emulator container."""
        if self.container:
            try:
                return self.container.logs(tail=tail).decode("utf-8")
            except Exception as e:
                return f"Could not retrieve logs: {e}"
        return "Durable Functions Emulator container not started"

    def start_durable_execution(self, execution_name, event, lambda_endpoint, durable_config):
        """Start a durable execution via the emulator API."""
        base_url = f"http://localhost:{self.port}"
        url = f"{base_url}/start-durable-execution"

        payload = {
            "AccountId": "123456789012",
            "FunctionName": "function",
            "FunctionQualifier": "$LATEST",
            "ExecutionName": execution_name,
            "ExecutionTimeoutSeconds": durable_config.get("ExecutionTimeout"),
            "ExecutionRetentionPeriodDays": durable_config.get("RetentionPeriodInDays"),
            "Input": event,
            "LambdaEndpoint": lambda_endpoint,
        }

        try:
            response = requests.post(url, json=payload, timeout=30)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            error_msg = f"Failed to start durable execution: {e}"
            if hasattr(e, "response") and e.response is not None:
                error_msg += f" - Status: {e.response.status_code}, Response: {e.response.text}"
            LOG.error(error_msg)
            raise RuntimeError(error_msg)

    def _wait_for_ready(self, timeout=30):
        """Wait for emulator to be ready."""
        start_time = time.time()
        while time.time() - start_time < timeout:
            try:
                self.container.reload()
                if self.container.status != "running":
                    raise RuntimeError(
                        f"Durable Functions Emulator container exited with status: {self.container.status}"
                    )

                response = requests.get(f"http://localhost:{self.port}/health", timeout=1)
                if response.status_code == HTTPStatus.OK:
                    return
            except requests.exceptions.RequestException:
                pass
            except Exception as e:
                LOG.error(f"Durable Functions Emulator container encounters error during health check: {e}")
                break

            time.sleep(0.5)

        # Get logs for debugging
        logs = ""
        try:
            logs = self.container.logs().decode("utf-8")
            LOG.error(f"Container logs: {logs}")
        except Exception:
            pass

        hint = " Pull emulator image v1.5.0+ for '--function-configs' support." if "--function-configs" in logs else ""
        raise RuntimeError(
            f"Durable Functions Emulator container failed to become ready within {timeout} seconds.{hint} "
            "You may set the DURABLE_EXECUTIONS_EMULATOR_IMAGE_TAG env variable to a specific image "
            "to ensure that you are using a compatible version. "
            f"Check https://${self._get_emulator_image().replace('public.ecr', 'gallery.ecr')}. "
            "and https://github.com/aws/aws-durable-execution-sdk-python-testing/releases "
            "for valid image tags. If the problems persist, you can try updating the SAM CLI version "
            " in case of incompatibility. "
            "You may check the emulator_data_dir for the durable-execution-emulator-{timestamp}.log file which "
            "contains the emulator logs. This may be useful for debugging."
        )


def build_durable_function_configs(functions: Iterable[Function]) -> Dict[str, Any]:
    """Build dex-local-runner ``--function-configs`` map from template functions."""
    configs: Dict[str, Any] = {}
    for func in functions:
        if func.durable_config is None:
            entry: Dict[str, Any] = {}
        else:
            raw = func.durable_config if isinstance(func.durable_config, dict) else {}
            durable: Dict[str, int] = {}
            for key in ("ExecutionTimeout", "RetentionPeriodInDays"):
                raw_val = raw.get(key)
                val = int(raw_val) if isinstance(raw_val, str) and raw_val.isdigit() else raw_val
                if isinstance(val, int) and not isinstance(val, bool) and val >= 1:
                    durable[key] = val
            entry = {"DurableConfig": durable}
        for key in (func.name, func.function_id, func.functionname):
            if isinstance(key, str) and key:
                configs[key] = entry
    return configs
