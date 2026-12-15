import errno
import ipaddress
import json
import threading
from unittest import TestCase
from unittest.mock import Mock, patch

import requests
from flask import request as flask_request
from parameterized import parameterized
from werkzeug.test import create_environ, run_wsgi_app

from samcli.local.lambda_service import local_lambda_http_service
from samcli.local.lambda_service.durable_routing_endpoint import DurableRoutingEndpoint, _OnlyFrom

# The tests below patch threading.Thread for the endpoint's server thread, which is the same class
REAL_THREAD = threading.Thread


def _runner():
    runner = Mock()
    runner.is_debugging.return_value = False
    runner.get_function.return_value = Mock(durable_config=None)

    def invoke(name, event, stdout, **_kwargs):
        stdout.write_str(json.dumps({"invoked": name, "event": json.loads(event)}))

    runner.invoke.side_effect = invoke
    return runner


# Other test modules replace the module's request with a Mock and do not restore it
@patch.object(local_lambda_http_service, "request", flask_request)
class TestDurableRoutingEndpointServes(TestCase):
    def test_serves_the_invoke_route_to_the_subnet(self):
        runner = _runner()
        # 127.0.0.1 stands in for the network gateway, which is an address of this machine on Linux
        endpoint = DurableRoutingEndpoint(runner)
        url = endpoint.bind("127.0.0.1", "127.0.0.0/8")
        try:
            self.assertRegex(url, r"^http://127\.0\.0\.1:\d+$")
            response = requests.post(
                f"{url}/2015-03-31/functions/ChildPlain:$LATEST/invocations", data=b'{"n": 4}', timeout=10
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"invoked": "ChildPlain", "event": {"n": 4}})
            self.assertFalse(runner.invoke.call_args.kwargs["handler_invocation"])
        finally:
            endpoint.stop()
        with self.assertRaises(requests.exceptions.ConnectionError):
            requests.post(f"{url}/2015-03-31/functions/ChildPlain/invocations", data=b"{}", timeout=2)

    def test_refuses_callers_outside_the_subnet(self):
        runner = _runner()
        endpoint = DurableRoutingEndpoint(runner)
        url = endpoint.bind("127.0.0.1", "240.11.2.0/24")
        try:
            response = requests.post(f"{url}/2015-03-31/functions/ChildPlain/invocations", data=b"{}", timeout=10)
        finally:
            endpoint.stop()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers["x-amzn-errortype"], "AccessDeniedException")
        self.assertEqual(response.json(), {"Type": "User", "Message": "Requests from 127.0.0.1 are not accepted"})
        runner.invoke.assert_not_called()


class TestOnlyFrom(TestCase):
    @parameterized.expand([("missing", None), ("malformed", "not-an-address")])
    def test_refuses_a_caller_without_a_valid_address(self, name, remote):
        app = Mock()
        environ = create_environ()
        environ.pop("REMOTE_ADDR", None)
        if remote:
            environ["REMOTE_ADDR"] = remote

        body, status, headers = run_wsgi_app(_OnlyFrom(ipaddress.ip_network("240.0.0.0/24"), app), environ)

        self.assertEqual(status, "403 FORBIDDEN")
        self.assertEqual(headers["x-amzn-errortype"], "AccessDeniedException")
        self.assertIn(f"Requests from {remote} are not accepted", b"".join(body).decode())
        app.assert_not_called()


class TestDurableRoutingEndpointBinds(TestCase):
    def test_falls_back_to_loopback_when_gateway_is_not_local(self):
        # 192.0.2.1 (TEST-NET-1) is no address of this machine, so binding it fails with EADDRNOTAVAIL
        endpoint = DurableRoutingEndpoint(_runner())
        url = endpoint.bind("192.0.2.1", "192.0.2.0/24")
        try:
            self.assertRegex(url, r"^http://host\.docker\.internal:\d+$")
            port = url.rsplit(":", 1)[1]
            with patch.object(local_lambda_http_service, "request", flask_request):
                response = requests.post(
                    f"http://127.0.0.1:{port}/2015-03-31/functions/ChildPlain/invocations", data=b"{}", timeout=10
                )
            self.assertEqual(response.status_code, 200)
        finally:
            endpoint.stop()

    @patch("samcli.local.lambda_service.durable_routing_endpoint.make_server")
    @patch("samcli.local.lambda_service.durable_routing_endpoint.socket.socket")
    def test_other_bind_errors_are_raised(self, socket_mock, make_server_mock):
        socket_mock.return_value.__enter__.return_value.bind.side_effect = OSError(errno.EACCES, "denied")
        with self.assertRaises(OSError) as raised:
            DurableRoutingEndpoint(_runner()).bind("192.0.2.1", "192.0.2.0/24")
        self.assertEqual(raised.exception.errno, errno.EACCES)
        make_server_mock.assert_not_called()

    @parameterized.expand([("no gateway", None, None), ("no subnet", "240.0.0.1", None)])
    @patch("samcli.local.lambda_service.durable_routing_endpoint.threading.Thread")
    @patch("samcli.local.lambda_service.durable_routing_endpoint.make_server")
    def test_without_gateway_and_subnet_uses_loopback(self, name, gateway, subnet, make_server_mock, _thread):
        make_server_mock.return_value = Mock(server_port=4567)
        self.assertEqual(DurableRoutingEndpoint(_runner()).bind(gateway, subnet), "http://host.docker.internal:4567")
        make_server_mock.assert_called_once()
        self.assertEqual(make_server_mock.call_args.args[:2], ("127.0.0.1", 0))

    @patch("samcli.local.lambda_service.durable_routing_endpoint.threading.Thread")
    @patch("samcli.local.lambda_service.durable_routing_endpoint.make_server")
    def test_binds_once_across_threads(self, make_server_mock, _thread):
        make_server_mock.return_value = Mock(server_port=4567)
        endpoint = DurableRoutingEndpoint(_runner())
        results = []
        threads = [
            REAL_THREAD(target=lambda: results.append(endpoint.bind("127.0.0.1", "127.0.0.0/8"))) for _ in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        make_server_mock.assert_called_once()
        self.assertEqual(results, ["http://127.0.0.1:4567"] * 8)

    def test_stop_without_bind_is_a_no_op(self):
        DurableRoutingEndpoint(Mock()).stop()
