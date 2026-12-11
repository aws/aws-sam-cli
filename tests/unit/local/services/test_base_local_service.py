import signal
from unittest import TestCase
from unittest.mock import Mock, patch, ANY

from parameterized import parameterized, param

from samcli.local.services.base_local_service import BaseLocalService, LambdaOutputParser


class TestLocalHostRunner(TestCase):
    def test_runtime_error_raised_when_app_not_created(self):
        is_debugging = False
        service = BaseLocalService(is_debugging=is_debugging, port=3000, host="127.0.0.1", ssl_context=None)

        with self.assertRaises(RuntimeError):
            service.run()

    def test_run_starts_service_multithreaded(self):
        is_debugging = False  # multithreaded
        service = BaseLocalService(is_debugging=is_debugging, port=3000, host="127.0.0.1", ssl_context=None)

        service._app = Mock()
        app_run_mock = Mock()
        service._app.run = app_run_mock

        service.run()

        app_run_mock.assert_called_once_with(threaded=True, host="127.0.0.1", port=3000, ssl_context=None)

    def test_run_starts_service_singlethreaded(self):
        is_debugging = True  # singlethreaded
        service = BaseLocalService(is_debugging=is_debugging, port=3000, host="127.0.0.1", ssl_context=None)

        service._app = Mock()
        app_run_mock = Mock()
        service._app.run = app_run_mock

        service.run()

        app_run_mock.assert_called_once_with(threaded=False, host="127.0.0.1", port=3000, ssl_context=None)

    @patch("samcli.local.services.base_local_service.Response")
    def test_service_response(self, flask_response_patch):
        flask_response_mock = Mock()

        flask_response_patch.return_value = flask_response_mock

        body = "this is the body"
        status_code = 200
        headers = {"Content-Type": "application/json"}

        actual_response = BaseLocalService.service_response(body, headers, status_code)

        flask_response_patch.assert_called_once_with("this is the body")

        self.assertEqual(actual_response.status_code, 200)
        flask_response_mock.headers.update.assert_called_once_with({"Content-Type": "application/json"})

    @patch("samcli.local.services.base_local_service.signal.signal")
    def test_service_registers_sigterm_interrupt(self, signal_mock):
        service = BaseLocalService(is_debugging=False, port=3000, host="127.0.0.1", ssl_context=None)

        service._app = Mock()
        app_run_mock = Mock()
        service._app.run = app_run_mock

        service.run()

        signal_mock.assert_called_once_with(signal.SIGTERM, ANY)

        app_run_mock.assert_called_once_with(threaded=True, host="127.0.0.1", port=3000, ssl_context=None)

    def test_create_returns_not_implemented(self):
        is_debugging = False
        service = BaseLocalService(is_debugging=is_debugging, port=3000, host="127.0.0.1", ssl_context=None)

        with self.assertRaises(NotImplementedError):
            service.create()

    def test_start_background_raises_when_app_not_created(self):
        svc = BaseLocalService(False, port=0, host="127.0.0.1", ssl_context=None)
        self.assertRaises(RuntimeError, svc.start_background)

    def test_start_background_serves_requests_stops_and_converts_bind_error(self):
        import socket

        import requests
        from flask import Flask

        svc = BaseLocalService(False, port=0, host="127.0.0.1", ssl_context=None)
        svc._app = Flask(__name__)
        svc._app.add_url_rule("/ping", view_func=lambda: ("pong", 200))
        port = svc.start_background()
        try:
            self.assertEqual((port > 0, svc.port), (True, port))
            resp = requests.get(f"http://127.0.0.1:{port}/ping", timeout=5)
            self.assertEqual((resp.status_code, resp.text), (200, "pong"))
        finally:
            svc.stop()
        self.assertEqual((svc._server, svc._server_thread), (None, None))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            busy = BaseLocalService(False, port=sock.getsockname()[1], host="127.0.0.1", ssl_context=None)
            busy._app = Flask(__name__)
            self.assertRaises(OSError, busy.start_background)


class TestLambdaOutputParser(TestCase):
    @parameterized.expand(
        [
            param("with mixed data and json response", 'data\n{"a": "b"}', 'data\n{"a": "b"}'),
            param("with response as string", "response", "response"),
            param("with json response only", '{"a": "b"}', '{"a": "b"}'),
            param("with one new line and json", '\n{"a": "b"}', '\n{"a": "b"}'),
            param("with response only as string", "this is the response line", "this is the response line"),
            param("with whitespaces", 'data\n{"a": "b"}  \n\n\n', 'data\n{"a": "b"}  \n\n\n'),
            param("with empty data", "", ""),
            param("with just new lines", "\n\n", "\n\n"),
            param(
                "with whitespaces",
                "\n   \n   \n",
                "\n   \n   \n",
            ),
        ]
    )
    def test_get_lambda_output_extracts_response(self, test_case_name, stdout_data, expected_response):
        stdout = Mock()
        stdout.getvalue.return_value = stdout_data

        response, is_customer_error = LambdaOutputParser.get_lambda_output(stdout)
        self.assertEqual(response, expected_response)
        self.assertFalse(is_customer_error)

    @parameterized.expand(
        [
            param(
                '{"errorMessage": "has a message", "stackTrace": "has a stacktrace", "errorType": "has a type"}', True
            ),
            param(
                '{"errorMessage": "has a message", "stackTrace": "has a stacktrace", "errorType": "has a type",'
                '"cause": "has a cause"}',
                True,
            ),
            param('{"errorMessage": "has a message", "errorType": "has a type"}', True),
            param(
                '{"error message": "has a message", "stack Trace": "has a stacktrace", "error Type": "has a type"}',
                False,
            ),
            param(
                '{"errorMessage": "has a message", "stackTrace": "has a stacktrace", "errorType": "has a type", '
                '"hasextrakey": "value"}',
                False,
            ),
            param("notat:asdfasdf", False),
            param("errorMessage and stackTrace and errorType are in the string", False),
        ]
    )
    def test_is_lambda_error_response(self, input, exected_result):
        self.assertEqual(LambdaOutputParser.is_lambda_error_response(input), exected_result)
