from unittest import TestCase
from unittest.mock import Mock, patch

from flask import request as flask_request
from parameterized import parameterized

from samcli.local.lambda_service.local_lambda_http_service import LocalLambdaHttpService


# Other tests replace `local_lambda_http_service.request` with a Mock and leave it there, so these tests put Flask's
# request proxy back while they run.
@patch("samcli.local.lambda_service.local_lambda_http_service.request", flask_request)
class TestInvokeQualifierQueryParameter(TestCase):
    """The AWS SDKs and CLI send Invoke's Qualifier as the `Qualifier` query parameter."""

    @patch("samcli.local.lambda_service.local_lambda_http_service.LocalLambdaHttpService._construct_error_handling")
    def _invoke(self, query_string, error_handling_mock):
        service = LocalLambdaHttpService(lambda_runner=Mock(), port=3001, host="127.0.0.1")
        service.create()
        return service._app.test_client().post(
            f"/2015-03-31/functions/HelloWorld/invocations?{query_string}", data=b"{}"
        )

    @parameterized.expand(
        [
            ("alias", "Qualifier=live"),
            ("version", "Qualifier=3"),
            ("latest", "Qualifier=%24LATEST"),
        ]
    )
    @patch.object(LocalLambdaHttpService, "_invoke_request_handler")
    def test_invoke_with_qualifier_reaches_handler(self, _name, query_string, handler_mock):
        handler_mock.return_value = ("ok", 200)

        response = self._invoke(query_string)

        self.assertEqual(response.status_code, 200)
        handler_mock.assert_called_once_with(function_name="HelloWorld")

    @parameterized.expand(
        [
            ("other_parameter", "key=value"),
            ("other_parameter_with_qualifier", "Qualifier=live&key=value"),
            ("lowercase_qualifier", "qualifier=live"),
        ]
    )
    @patch.object(LocalLambdaHttpService, "_invoke_request_handler")
    def test_invoke_with_other_query_parameter_is_rejected(self, _name, query_string, handler_mock):
        response = self._invoke(query_string)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.headers["x-amzn-errortype"], "InvalidRequestContent")
        self.assertIn("Query Parameters are not supported", response.get_data(as_text=True))
        handler_mock.assert_not_called()
