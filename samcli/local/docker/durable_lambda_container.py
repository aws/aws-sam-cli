"""
Represents Durable Lambda runtime containers.
"""

import logging
import threading
import time
import uuid
from typing import Optional

import click
from flask import has_request_context

from samcli.lib.utils.durable_callback_handler import DurableCallbackHandler
from samcli.lib.utils.durable_formatters import (
    format_execution_details,
    format_execution_started,
    format_next_commands_after_invoke,
)
from samcli.local.docker.lambda_container import LambdaContainer

LOG = logging.getLogger(__name__)


class DurableLambdaContainer(LambdaContainer):
    """
    Represents a Durable Lambda runtime container.
    Extends LambdaContainer to add durable execution support via an emulator container.
    """

    def __init__(self, *args, emulator_container, durable_config, is_warm_runtime=False, **kwargs):
        self.emulator_container = emulator_container
        self.durable_config = durable_config

        """
        Persist the runtime mode -- since we manage the lambda container lifecycle, 
        we need to adhere to the behaviour of the container modes for the HTTP service (cold, lazy, eager)
        """
        self._is_warm_runtime = is_warm_runtime

        # Name the emulator reaches this container by on the emulator's network, set on create
        self._network_host: Optional[str] = None
        self.is_cleaned_up = False
        self._cleanup_lock = threading.Lock()

        self._update_lambda_environment_with_emulator_endpoint(kwargs)
        super().__init__(*args, **kwargs)

    def _is_cli_context(self):
        """
        Detect if we're running in CLI context vs HTTP service context.
        Returns True if running from CLI, False if running from HTTP service.
        """
        return not has_request_context()

    def _update_lambda_environment_with_emulator_endpoint(self, kwargs):
        """
        Set up environment variables for Lambda container to communicate with emulator.

        This is done by setting the AWS_ENDPOINT_URL_LAMBDA to be the emulator, allowing
        calls from the customer code to CheckpointDurableExecution and GetDurableExecutionState
        to be routed to the emulator. A containerized emulator is reached over the network the two
        containers share; an external emulator runs on the host, so it is reached through
        host.docker.internal.
        """
        env_vars = kwargs.get("env_vars", {}) or {}
        if self.emulator_container._is_external_emulator():
            env_vars["AWS_ENDPOINT_URL_LAMBDA"] = f"http://host.docker.internal:{self.emulator_container.port}"
        else:
            env_vars["AWS_ENDPOINT_URL_LAMBDA"] = self.emulator_container.network_endpoint
        kwargs["env_vars"] = env_vars

        # Add extra_hosts to allow Lambda container to resolve host.docker.internal
        extra_hosts = kwargs.get("extra_hosts") or {}
        extra_hosts["host.docker.internal"] = "host-gateway"
        kwargs["extra_hosts"] = extra_hosts

    def _uses_emulator_network(self):
        """
        Whether this container reaches the emulator over the emulator's network. That is every case
        but an external emulator, including --docker-network host: SAM CLI does not run containers in
        host network mode, it only skips joining a network, so the container is on a bridge network
        like any other and can join the emulator's.
        """
        return not self.emulator_container._is_external_emulator()

    def create(self, context):
        if not self._uses_emulator_network():
            return super().create(context)

        # Create the container directly on the emulator's network, under a name the emulator can resolve.
        # Attaching it afterwards with an alias does not work on every runtime: Finch only makes a
        # container resolvable by its name and hostname, and only for containers that joined the
        # network when they were created.
        network = self.emulator_container.get_or_create_network()
        self._network_host = f"sam-durable-function-{uuid.uuid4().hex[:12]}"
        self._container_opts = {
            **(self._container_opts or {}),
            "name": self._network_host,
            "hostname": self._network_host,
            "network": network.name,
        }
        return super().create(context)

    def _get_lambda_container_endpoint(self):
        """
        Get the Lambda container endpoint URL for the emulator to invoke.
        Uses the shared network for a containerized emulator, and the host port for an external one.
        """
        if self._uses_emulator_network():
            return f"http://{self._network_host}:{self.RAPID_PORT_CONTAINER}"
        return f"http://localhost:{self.get_port()}"

    def wait_for_result(
        self,
        full_path,
        event,
        stdout,
        stderr,
        start_timer=None,
        durable_execution_name=None,
        invocation_type="RequestResponse",
        handler_invoke=False,
        tenant_id=None,
    ):
        """
        Override to handle durable execution flow.
        Returns headers dict with execution ARN for durable functions.
        """
        if handler_invoke:
            try:
                return LambdaContainer.wait_for_result(
                    self,
                    full_path=full_path,
                    event=event,
                    stdout=stdout,
                    stderr=stderr,
                    start_timer=start_timer,
                    tenant_id=tenant_id,
                )
            finally:
                self._cleanup_if_needed()

        self.emulator_container.start_or_attach()
        self.start()

        self.start_logs_thread_if_not_alive(stderr)
        LOG.debug("Started logging thread for Lambda container on port %s", self.get_port())

        self._wait_for_socket_connection()

        LOG.debug("Starting durable execution")
        lambda_endpoint = self._get_lambda_container_endpoint()
        result = self.emulator_container.start_durable_execution(
            durable_execution_name, event, lambda_endpoint, self.durable_config
        )
        execution_arn = result.get("ExecutionArn")
        LOG.debug("Received execution ARN: %s", execution_arn)
        headers = {"X-Amz-Durable-Execution-Arn": execution_arn}

        self._show_execution_started(execution_arn)

        if invocation_type == "Event":
            # For async invocations, start background thread and return immediately
            # Container cleanup will happen in the background thread
            def _wait_for_execution_completion():
                try:
                    self._wait_for_execution(execution_arn)
                except Exception as e:
                    LOG.error("Error in async execution completion: %s", e)

            completion_thread = threading.Thread(target=_wait_for_execution_completion, daemon=True)
            completion_thread.start()
        else:
            # For sync invocations, wait for completion before returning
            # Cleanup will happen in _wait_for_execution's finally block
            execution_details = self._wait_for_execution(execution_arn)
            if not self._is_cli_context():
                self._write_execution_result_to_stdout(execution_details, stdout)
            self._show_completion_commands(execution_arn, execution_details)

        return headers

    def _show_execution_started(self, execution_arn: Optional[str]) -> None:
        """
        Display the execution ARN as soon as the execution has been started.

        The ARN is the only identifier the `sam local execution` commands accept, so waiting until
        the execution completes to show it leaves long running, suspended, or interrupted executions
        undiscoverable without --debug. The commands themselves are suggested by the completion
        output, where they really are the next thing to run.

        Note: This only runs through sam local invoke. start-lambda and start-api return the ARN to
              the caller in the X-Amz-Durable-Execution-Arn response header instead.
        """
        if not self._is_cli_context() or not execution_arn:
            return

        # Diagnostic output goes to stderr so that stdout stays reserved for the function result
        click.secho(format_execution_started(execution_arn), fg="yellow", err=True)

    def _show_completion_commands(self, execution_arn: str, execution_details: dict):
        """
        Display execution summary table and next command suggestions after completion.
        Note: This only runs through sam local invoke, we don't show completion commands
              if the invoke request is happening through start-lambda or start-api.
        """
        if not self._is_cli_context():
            return

        summary_text = format_execution_details(execution_arn, execution_details)
        next_commands = format_next_commands_after_invoke(execution_arn)
        click.secho(f"{summary_text}\n{next_commands}", fg="yellow")

    def _write_execution_result_to_stdout(self, execution_details: dict, stdout):
        """Write the execution result to stdout for the HTTP service to read."""
        if not execution_details:
            return

        status = execution_details.get("Status")
        result = execution_details.get("Result")

        if status == "SUCCEEDED" and result:
            stdout.write_str(result)
            stdout.flush()

    def _wait_for_execution(self, execution_arn):
        """Poll the execution status until completion and return the final result."""

        callback_handler = DurableCallbackHandler(self.emulator_container.lambda_client)
        execution_details = None
        callback_thread = None
        stop_callback_prompts = threading.Event()

        try:
            while True:
                try:
                    LOG.debug("Polling execution status for ARN: %s", execution_arn)
                    execution_details = self.emulator_container.lambda_client.get_durable_execution(execution_arn)
                    status = execution_details.get("Status")

                    if status != "RUNNING":
                        stop_callback_prompts.set()  # Signal callback thread to stop
                        if callback_thread and callback_thread.is_alive():
                            callback_thread.join(timeout=0.5)  # Brief wait for thread cleanup
                        return execution_details

                    # Check for pending callbacks (only in CLI context)
                    if self._is_cli_context():
                        callback_id = callback_handler.check_for_pending_callbacks(execution_arn)
                        if callback_id:

                            def _prompt_in_thread():
                                if not stop_callback_prompts.is_set():
                                    # give the function logs time to settle after the invocation is suspended
                                    time.sleep(0.5)
                                    callback_sent = callback_handler.prompt_callback_response(
                                        execution_arn, callback_id, stop_callback_prompts
                                    )
                                    if callback_sent:
                                        click.echo("\n" + "─" * 80)

                            # Start callback prompt in separate thread so it doesn't block polling
                            callback_thread = threading.Thread(target=_prompt_in_thread, daemon=True)
                            callback_thread.start()

                    time.sleep(1)  # Poll every second
                except Exception as e:
                    LOG.error("Error polling execution status: %s", e)
                    break
        finally:
            stop_callback_prompts.set()  # Ensure callback thread knows to stop
            self._cleanup_if_needed()

        return execution_details

    def force_stop(self):
        """Force-stop and delete the container, bypassing no-op stop()/delete() overrides."""
        with self._cleanup_lock:
            if self.is_cleaned_up:
                return
            try:
                self._stop()
                self._delete()
                self.is_cleaned_up = True
            except Exception as e:
                LOG.error("Error stopping/deleting lambda container: %s", e)

    def _cleanup_if_needed(self):
        """
        Clean up container if not in warm runtime mode.
        """
        if not self._is_warm_runtime:
            self.force_stop()

    def stop(self):
        """Override to prevent cleanup during normal invoke flow."""
        # No-op during normal flow - cleanup happens in _cleanup_if_needed()
        pass

    def _stop(self):
        """Internal method to actually stop the container."""
        super().stop()

    def delete(self):
        """Override to prevent cleanup during normal invoke flow."""
        # No-op during normal flow - cleanup happens in _cleanup_if_needed()
        pass

    def _delete(self):
        """Internal method to actually delete the container."""
        super().delete()
