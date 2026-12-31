"""
Endpoint the durable functions emulator sends chained invokes to
"""

import errno
import ipaddress
import logging
import socket
import threading
from typing import TYPE_CHECKING, Iterable, Optional, Union

from werkzeug.serving import BaseWSGIServer, make_server

from samcli.commands.local.lib.local_lambda import LocalLambdaRunner
from samcli.lib.utils.stream_writer import StreamWriter
from samcli.local.lambda_service.lambda_error_responses import LambdaErrorResponses
from samcli.local.lambda_service.local_lambda_http_service import LocalLambdaHttpService

if TYPE_CHECKING:  # pragma: no cover
    from _typeshed.wsgi import StartResponse, WSGIApplication, WSGIEnvironment

LOG = logging.getLogger(__name__)

LOOPBACK_ADDRESS = "127.0.0.1"
# Reaches the host's loopback from containers that run in a VM, as on Docker Desktop and Finch for macOS
HOST_ALIAS = "host.docker.internal"


class DurableRoutingEndpoint:
    """
    Serves start-lambda's Invoke route to the durable functions emulator, which calls it for each chained
    invoke (context.invoke) and for each handler invocation of a durable child execution.

    It binds on first use, after the emulator joined its network, because some engines create the network's
    gateway only then. It listens on that gateway and answers only callers in the network's subnet. When the
    gateway is not an address of this machine, it listens on the loopback interface and the emulator calls it
    through host.docker.internal.
    """

    def __init__(self, lambda_runner: LocalLambdaRunner, stderr: Optional[StreamWriter] = None) -> None:
        self._lambda_runner = lambda_runner
        self._stderr = stderr
        self._lock = threading.Lock()
        self._server: Optional[BaseWSGIServer] = None
        self._thread: Optional[threading.Thread] = None
        self.url: Optional[str] = None

    def bind(self, network_gateway: Optional[str], network_subnet: Optional[str]) -> str:
        """
        Start serving on a daemon thread, once

        Parameters
        ----------
        network_gateway : Optional[str]
            Gateway address of the emulator's network
        network_subnet : Optional[str]
            Subnet of the emulator's network

        Returns
        -------
        str
            URL the emulator calls
        """
        with self._lock:
            if self.url is None:
                self._bind(network_gateway, network_subnet)
            assert self.url is not None
            return self.url

    def _bind(self, network_gateway: Optional[str], network_subnet: Optional[str]) -> None:
        service = LocalLambdaHttpService(
            lambda_runner=self._lambda_runner, port=0, host=LOOPBACK_ADDRESS, stderr=self._stderr
        )
        service.create()
        app = service._app

        host, public_host = LOOPBACK_ADDRESS, HOST_ALIAS
        if network_gateway and network_subnet and _is_local_address(network_gateway):
            host = public_host = network_gateway
            app = _OnlyFrom(ipaddress.ip_network(network_subnet, strict=False), app)
        server = make_server(host, 0, app, threaded=True)

        self._server = server
        self.url = f"http://{public_host}:{server.server_port}"
        self._thread = threading.Thread(target=server.serve_forever, name="durable-routing-endpoint", daemon=True)
        self._thread.start()
        LOG.debug("Durable functions routing endpoint listening on %s:%s", host, server.server_port)

    def stop(self) -> None:
        with self._lock:
            if self._server is None:
                return
            self._server.shutdown()
            self._server.server_close()
            self._server = None
            # _bind sets the thread with the server
            assert self._thread is not None
            self._thread.join(timeout=5)
            self._thread = None


def _is_local_address(address: str) -> bool:
    """
    Whether this machine can listen on the address. Werkzeug's make_server exits the process when a bind
    fails, so the address is probed with a plain socket first.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((address, 0))
        except OSError as error:
            if error.errno != errno.EADDRNOTAVAIL:
                raise
            LOG.debug("%s is not an address of this machine: %s", address, error)
            return False
    return True


class _OnlyFrom:
    """WSGI middleware that answers 403 to callers outside the subnet"""

    def __init__(self, subnet: Union[ipaddress.IPv4Network, ipaddress.IPv6Network], app: "WSGIApplication") -> None:
        self._subnet = subnet
        self._app = app

    def __call__(self, environ: "WSGIEnvironment", start_response: "StartResponse") -> Iterable[bytes]:
        remote = environ.get("REMOTE_ADDR")
        try:
            allowed = remote is not None and ipaddress.ip_address(remote) in self._subnet
        except ValueError:
            allowed = False
        if not allowed:
            response = LambdaErrorResponses.access_denied(f"Requests from {remote} are not accepted")
            return response(environ, start_response)
        return self._app(environ, start_response)
