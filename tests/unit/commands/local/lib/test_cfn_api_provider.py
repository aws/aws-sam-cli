import json
import tempfile
from collections import OrderedDict
from unittest import TestCase

from unittest.mock import patch, Mock
from parameterized import parameterized

from samcli.lib.providers.api_provider import ApiProvider
from samcli.lib.providers.cfn_api_provider import CfnApiProvider
from samcli.local.apigw.route import Route
from samcli.local.apigw.authorizers.lambda_authorizer import LambdaAuthorizer
from tests.unit.commands.local.lib.test_sam_api_provider import make_swagger
from samcli.lib.providers.provider import Cors, Stack


def make_mock_stacks_from_template(template):
    stack_mock = Stack("", "", Mock(), parameters=None, template_dict=template)
    return [stack_mock]


class TestApiProviderWithApiGatewayRestRoute(TestCase):
    def setUp(self):
        self.binary_types = ["image/png", "image/jpg"]
        self.input_routes = [
            Route(path="/path1", methods=["GET", "POST"], function_name="SamFunc1"),
            Route(path="/path2", methods=["PUT", "GET"], function_name="SamFunc1"),
            Route(path="/path3", methods=["DELETE"], function_name="SamFunc1"),
        ]

    def test_with_no_apis(self):
        template = {"Resources": {"Api1": {"Type": "AWS::ApiGateway::RestApi", "Properties": {}}}}

        provider = ApiProvider(make_mock_stacks_from_template(template))

        self.assertEqual(provider.routes, [])

    def test_with_inline_swagger_apis(self):
        template = {
            "Resources": {
                "Api1": {"Type": "AWS::ApiGateway::RestApi", "Properties": {"Body": make_swagger(self.input_routes)}}
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertCountEqual(self.input_routes, provider.routes)

    def test_with_swagger_as_local_file(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as fp:
            filename = fp.name

            swagger = make_swagger(self.input_routes)

            json.dump(swagger, fp)
            fp.flush()

            template = {
                "Resources": {"Api1": {"Type": "AWS::ApiGateway::RestApi", "Properties": {"BodyS3Location": filename}}}
            }

            provider = ApiProvider(make_mock_stacks_from_template(template))
            self.assertCountEqual(self.input_routes, provider.routes)

    def test_body_with_swagger_as_local_file_expect_fail(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as fp:
            filename = fp.name

            swagger = make_swagger(self.input_routes)

            json.dump(swagger, fp)
            fp.flush()

            template = {"Resources": {"Api1": {"Type": "AWS::ApiGateway::RestApi", "Properties": {"Body": filename}}}}
            self.assertRaises(Exception, ApiProvider, template)

    @patch("samcli.lib.providers.cfn_base_api_provider.SwaggerReader")
    def test_with_swagger_as_both_body_and_uri_called(self, SwaggerReaderMock):
        body = {"some": "body"}
        filename = "somefile.txt"

        template = {
            "Resources": {
                "Api1": {"Type": "AWS::ApiGateway::RestApi", "Properties": {"BodyS3Location": filename, "Body": body}}
            }
        }

        SwaggerReaderMock.return_value.read.return_value = make_swagger(self.input_routes)

        cwd = "foo"
        provider = ApiProvider(make_mock_stacks_from_template(template), cwd=cwd)
        self.assertCountEqual(self.input_routes, provider.routes)
        SwaggerReaderMock.assert_called_with(definition_body=body, definition_uri=filename, working_dir=cwd)

    def test_swagger_with_any_method(self):
        routes = [Route(path="/path", methods=["any"], function_name="SamFunc1")]

        expected_routes = [
            Route(
                path="/path",
                methods=["GET", "DELETE", "PUT", "POST", "HEAD", "OPTIONS", "PATCH"],
                function_name="SamFunc1",
            )
        ]

        template = {
            "Resources": {"Api1": {"Type": "AWS::ApiGateway::RestApi", "Properties": {"Body": make_swagger(routes)}}}
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertCountEqual(expected_routes, provider.routes)

    def test_with_binary_media_types(self):
        template = {
            "Resources": {
                "Api1": {
                    "Type": "AWS::ApiGateway::RestApi",
                    "Properties": {"Body": make_swagger(self.input_routes, binary_media_types=self.binary_types)},
                }
            }
        }

        expected_binary_types = sorted(self.binary_types)
        expected_apis = [
            Route(path="/path1", methods=["GET", "POST"], function_name="SamFunc1"),
            Route(path="/path2", methods=["PUT", "GET"], function_name="SamFunc1"),
            Route(path="/path3", methods=["DELETE"], function_name="SamFunc1"),
        ]

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertCountEqual(expected_apis, provider.routes)
        self.assertCountEqual(provider.api.binary_media_types, expected_binary_types)

    def test_with_binary_media_types_in_swagger_and_on_resource(self):
        input_routes = [Route(path="/path", methods=["OPTIONS"], function_name="SamFunc1")]
        extra_binary_types = ["text/html"]

        template = {
            "Resources": {
                "Api1": {
                    "Type": "AWS::ApiGateway::RestApi",
                    "Properties": {
                        "BinaryMediaTypes": extra_binary_types,
                        "Body": make_swagger(input_routes, binary_media_types=self.binary_types),
                    },
                }
            }
        }

        expected_binary_types = sorted(self.binary_types + extra_binary_types)
        expected_routes = [Route(path="/path", methods=["OPTIONS"], function_name="SamFunc1")]

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertCountEqual(expected_routes, provider.routes)
        self.assertCountEqual(provider.api.binary_media_types, expected_binary_types)


class TestCloudFormationStageValues(TestCase):
    def setUp(self):
        self.binary_types = ["image/png", "image/jpg"]
        self.input_routes = [
            Route(path="/path1", methods=["GET", "POST"], function_name="SamFunc1"),
            Route(path="/path2", methods=["PUT", "GET"], function_name="SamFunc1"),
            Route(path="/path3", methods=["DELETE"], function_name="SamFunc1"),
        ]

    def test_provider_parse_stage_name(self):
        template = {
            "Resources": {
                "Stage": {"Type": "AWS::ApiGateway::Stage", "Properties": {"StageName": "dev", "RestApiId": "TestApi"}},
                "TestApi": {
                    "Type": "AWS::ApiGateway::RestApi",
                    "Properties": {
                        "Body": {
                            "swagger": "2.0",
                            "paths": {
                                "/path": {
                                    "get": {
                                        "x-amazon-apigateway-integration": {
                                            "httpMethod": "POST",
                                            "type": "aws_proxy",
                                            "uri": {
                                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31"
                                                "/functions/${NoApiEventFunction.Arn}/invocations"
                                            },
                                            "responses": {},
                                        }
                                    }
                                }
                            },
                        }
                    },
                },
            }
        }
        provider = ApiProvider(make_mock_stacks_from_template(template))
        route1 = Route(path="/path", methods=["GET"], function_name="NoApiEventFunction")

        self.assertIn(route1, provider.routes)
        self.assertEqual(provider.api.stage_name, "dev")
        self.assertEqual(provider.api.stage_variables, None)

    def test_provider_stage_variables(self):
        template = {
            "Resources": {
                "Stage": {
                    "Type": "AWS::ApiGateway::Stage",
                    "Properties": {
                        "StageName": "dev",
                        "Variables": {"vis": "data", "random": "test", "foo": "bar"},
                        "RestApiId": "TestApi",
                    },
                },
                "TestApi": {
                    "Type": "AWS::ApiGateway::RestApi",
                    "Properties": {
                        "Body": {
                            "swagger": "2.0",
                            "paths": {
                                "/path": {
                                    "get": {
                                        "x-amazon-apigateway-integration": {
                                            "httpMethod": "POST",
                                            "type": "aws_proxy",
                                            "uri": {
                                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31"
                                                "/functions/${NoApiEventFunction.Arn}/invocations"
                                            },
                                            "responses": {},
                                        }
                                    }
                                }
                            },
                        }
                    },
                },
            }
        }
        provider = ApiProvider(make_mock_stacks_from_template(template))
        route1 = Route(path="/path", methods=["GET"], function_name="NoApiEventFunction")
        self.assertIn(route1, provider.routes)
        self.assertEqual(provider.api.stage_name, "dev")
        self.assertEqual(provider.api.stage_variables, {"vis": "data", "random": "test", "foo": "bar"})

    def test_multi_stage_get_all(self):
        resources = OrderedDict(
            {
                "ProductionApi": {
                    "Type": "AWS::ApiGateway::RestApi",
                    "Properties": {
                        "Body": {
                            "swagger": "2.0",
                            "paths": {
                                "/path": {
                                    "get": {
                                        "x-amazon-apigateway-integration": {
                                            "httpMethod": "POST",
                                            "type": "aws_proxy",
                                            "uri": {
                                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31"
                                                "/functions/${NoApiEventFunction.Arn}/invocations"
                                            },
                                            "responses": {},
                                        }
                                    }
                                },
                                "/anotherpath": {
                                    "post": {
                                        "x-amazon-apigateway-integration": {
                                            "httpMethod": "POST",
                                            "type": "aws_proxy",
                                            "uri": {
                                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31"
                                                "/functions/${NoApiEventFunction.Arn}/invocations"
                                            },
                                            "responses": {},
                                        }
                                    }
                                },
                            },
                        }
                    },
                }
            }
        )
        resources["StageDev"] = {
            "Type": "AWS::ApiGateway::Stage",
            "Properties": {
                "StageName": "dev",
                "Variables": {"vis": "data", "random": "test", "foo": "bar"},
                "RestApiId": "ProductionApi",
            },
        }
        resources["StageProd"] = {
            "Type": "AWS::ApiGateway::Stage",
            "Properties": {
                "StageName": "Production",
                "Variables": {"vis": "prod data", "random": "test", "foo": "bar"},
                "RestApiId": "ProductionApi",
            },
        }
        template = {"Resources": resources}
        provider = ApiProvider(make_mock_stacks_from_template(template))

        result = [f for f in provider.get_all()]
        routes = result[0].routes

        route1 = Route(path="/path", methods=["GET"], function_name="NoApiEventFunction")
        route2 = Route(path="/anotherpath", methods=["POST"], function_name="NoApiEventFunction")
        self.assertEqual(len(routes), 2)
        self.assertIn(route1, routes)
        self.assertIn(route2, routes)

        self.assertEqual(provider.api.stage_name, "Production")
        self.assertEqual(provider.api.stage_variables, {"vis": "prod data", "random": "test", "foo": "bar"})


class TestCloudFormationResourceMethod(TestCase):
    def setUp(self):
        self.binary_types = ["image/png", "image/jpg"]
        self.input_routes = [
            Route(path="/path1", methods=["GET", "POST"], function_name="SamFunc1"),
            Route(path="/path2", methods=["PUT", "GET"], function_name="SamFunc1"),
            Route(path="/path3", methods=["DELETE"], function_name="SamFunc1"),
        ]

    def test_basic_rest_api_resource_method(self):
        template = {
            "Resources": {
                "TestApi": {"Type": "AWS::ApiGateway::RestApi", "Properties": {"StageName": "Prod"}},
                "ApiResource": {"Properties": {"PathPart": "{proxy+}", "RestApiId": "TestApi"}},
                "ApiMethod": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {"HttpMethod": "POST", "RestApiId": "TestApi", "ResourceId": "ApiResource"},
                },
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))

        self.assertEqual(provider.routes, [Route(function_name=None, path="/{proxy+}", methods=["POST"])])

    def test_resolve_correct_resource_path(self):
        resources = {
            "RootApiResource": {
                "Tyoe": "AWS::ApiGateway::Resource",
                "Properties": {"PathPart": "root", "ResourceId": "TestApi"},
            }
        }
        beta_resource = {
            "Tyoe": "AWS::ApiGateway::Resource",
            "Properties": {"PathPart": "beta", "ResourceId": "TestApi", "ParentId": "RootApiResource"},
        }
        resources["BetaApiResource"] = beta_resource
        provider = CfnApiProvider()
        full_path = provider.resolve_resource_path(resources, beta_resource, "/test")
        self.assertEqual(full_path, "/root/beta/test")

    def test_resolve_correct_multi_parent_resource_path(self):
        template = {
            "Resources": {
                "TestApi": {"Type": "AWS::ApiGateway::Resource", "Properties": {"StageName": "Prod"}},
                "RootApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "root", "ResourceId": "TestApi"},
                },
                "V1ApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "v1", "ResourceId": "TestApi", "ParentId": "RootApiResource"},
                },
                "AlphaApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "alpha", "ResourceId": "TestApi", "ParentId": "V1ApiResource"},
                },
                "BetaApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "beta", "ResourceId": "TestApi", "ParentId": "V1ApiResource"},
                },
                "AlphaApiMethod": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {"HttpMethod": "GET", "RestApiId": "TestApi", "ResourceId": "AlphaApiResource"},
                },
                "BetaAlphaApiMethod": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {"HttpMethod": "POST", "RestApiId": "TestApi", "ResourceId": "BetaApiResource"},
                },
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertCountEqual(
            provider.routes,
            [
                Route(path="/root/v1/beta", methods=["POST"], function_name=None),
                Route(path="/root/v1/alpha", methods=["GET"], function_name=None),
            ],
        )

    def test_resource_with_method_correct_routes(self):
        template = {
            "Resources": {
                "TestApi": {"Type": "AWS::ApiGateway::Resource", "Properties": {"StageName": "Prod"}},
                "BetaApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "beta", "ResourceId": "TestApi"},
                },
                "BetaAlphaApiMethod": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {"HttpMethod": "ANY", "RestApiId": "TestApi", "ResourceId": "BetaApiResource"},
                },
            }
        }
        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertCountEqual(
            provider.routes,
            [
                Route(
                    path="/beta",
                    methods=["POST", "GET", "DELETE", "HEAD", "OPTIONS", "PATCH", "PUT"],
                    function_name=None,
                )
            ],
        )

    def test_method_integration_uri(self):
        template = {
            "Resources": {
                "TestApi": {"Type": "AWS::ApiGateway::Resource", "Properties": {"StageName": "Prod"}},
                "RootApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "root", "ResourceId": "TestApi"},
                },
                "V1ApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "v1", "ResourceId": "TestApi", "ParentId": "RootApiResource"},
                },
                "AlphaApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "alpha", "ResourceId": "TestApi", "ParentId": "V1ApiResource"},
                },
                "BetaApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "beta", "ResourceId": "TestApi", "ParentId": "V1ApiResource"},
                },
                "AlphaApiMethod": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "GET",
                        "RestApiId": "TestApi",
                        "ResourceId": "AlphaApiResource",
                        "Integration": {
                            "Uri": {
                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31/"
                                "functions"
                                "/${AWSBetaLambdaFunction.Arn}/invocations} "
                            }
                        },
                    },
                },
                "BetaAlphaApiMethod": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "POST",
                        "RestApiId": "TestApi",
                        "ResourceId": "BetaApiResource",
                        "Integration": {
                            "Uri": {
                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31/"
                                "functions"
                                "/${AWSLambdaFunction.Arn}/invocations}"
                            }
                        },
                    },
                },
                "AWSAlphaLambdaFunction": {
                    "Type": "AWS::Lambda::Function",
                    "Properties": {"Code": ".", "Handler": "main.run_test", "Runtime": "Python3.9"},
                },
                "AWSBetaLambdaFunction": {
                    "Type": "AWS::Lambda::Function",
                    "Properties": {"Code": ".", "Handler": "main.run_test", "Runtime": "Python3.9"},
                },
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertCountEqual(
            provider.routes,
            [
                Route(path="/root/v1/beta", methods=["POST"], function_name="AWSLambdaFunction"),
                Route(path="/root/v1/alpha", methods=["GET"], function_name="AWSBetaLambdaFunction"),
            ],
        )

    def test_binary_media_types_method(self):
        template = {
            "Resources": {
                "TestApi": {"Type": "AWS::ApiGateway::Resource", "Properties": {"StageName": "Prod"}},
                "RootApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "root", "ResourceId": "TestApi"},
                },
                "V1ApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "v1", "ResourceId": "TestApi", "ParentId": "RootApiResource"},
                },
                "AlphaApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "alpha", "ResourceId": "TestApi", "ParentId": "V1ApiResource"},
                },
                "BetaApiResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {"PathPart": "beta", "ResourceId": "TestApi", "ParentId": "V1ApiResource"},
                },
                "AlphaApiMethod": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "GET",
                        "RestApiId": "TestApi",
                        "ResourceId": "AlphaApiResource",
                        "Integration": {
                            "Uri": {
                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31/"
                                "functions"
                                "/${AWSBetaLambdaFunction.Arn}/invocations} "
                            },
                            "ContentHandling": "CONVERT_TO_BINARY",
                            "ContentType": "image~1jpg",
                        },
                    },
                },
                "BetaAlphaApiMethod": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "POST",
                        "RestApiId": "TestApi",
                        "ResourceId": "BetaApiResource",
                        "Integration": {
                            "Uri": {
                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31/"
                                "functions"
                                "/${AWSLambdaFunction.Arn}/invocations}"
                            },
                            "ContentHandling": "CONVERT_TO_BINARY",
                            "ContentType": "image~1png",
                        },
                    },
                },
                "AWSAlphaLambdaFunction": {
                    "Type": "AWS::Lambda::Function",
                    "Properties": {"Code": ".", "Handler": "main.run_test", "Runtime": "Python3.9"},
                },
                "AWSBetaLambdaFunction": {
                    "Type": "AWS::Lambda::Function",
                    "Properties": {"Code": ".", "Handler": "main.run_test", "Runtime": "Python3.9"},
                },
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertCountEqual(provider.api.binary_media_types, ["image/png", "image/jpg"])

    def test_cdk(self):
        template = {
            "AWSTemplateFormatVersion": "2010-09-09",
            "Resources": {
                "HelloHandler2E4FBA4D": {
                    "Type": "AWS::Lambda::Function",
                    "Properties": {"Code": ".", "Handler": "main.handler", "Runtime": "python3.9"},
                    "DependsOn": ["HelloHandlerServiceRole11EF7C63"],
                },
                "EndpointEEF1FD8F": {"Type": "AWS::ApiGateway::RestApi", "Properties": {"Name": "Endpoint"}},
                "EndpointDeploymentStageprodB78BEEA0": {
                    "Type": "AWS::ApiGateway::Stage",
                    "Properties": {
                        "RestApiId": {"Ref": "EndpointEEF1FD8F"},
                        "DeploymentId": {"Ref": "EndpointDeployment318525DA37c0e38727e25b4317827bf43e918fbf"},
                        "StageName": "prod",
                    },
                },
                "Endpointproxy39E2174E": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {
                        "ParentId": {"Fn::GetAtt": ["EndpointEEF1FD8F", "RootResourceId"]},
                        "PathPart": "{proxy+}",
                        "RestApiId": {"Ref": "EndpointEEF1FD8F"},
                    },
                },
                "EndpointproxyANYC09721C5": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "ANY",
                        "ResourceId": {"Ref": "Endpointproxy39E2174E"},
                        "RestApiId": {"Ref": "EndpointEEF1FD8F"},
                        "AuthorizationType": "NONE",
                        "Integration": {
                            "IntegrationHttpMethod": "POST",
                            "Type": "AWS_PROXY",
                            "Uri": {
                                "Fn::Join": [
                                    "",
                                    [
                                        "arn:",
                                        {"Ref": "AWS::Partition"},
                                        ":apigateway:",
                                        {"Ref": "AWS::Region"},
                                        "lambda:path/2015-03-31/functions/",
                                        {"Fn::GetAtt": ["HelloHandler2E4FBA4D", "Arn"]},
                                        "/invocations",
                                    ],
                                ]
                            },
                        },
                    },
                },
                "EndpointANY485C938B": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "ANY",
                        "ResourceId": {"Fn::GetAtt": ["EndpointEEF1FD8F", "RootResourceId"]},
                        "RestApiId": {"Ref": "EndpointEEF1FD8F"},
                        "AuthorizationType": "NONE",
                        "Integration": {
                            "IntegrationHttpMethod": "POST",
                            "Type": "AWS_PROXY",
                            "Uri": {
                                "Fn::Join": [
                                    "",
                                    [
                                        "arn:",
                                        {"Ref": "AWS::Partition"},
                                        ":apigateway:",
                                        {"Ref": "AWS::Region"},
                                        "lambda:path/2015-03-31/functions/",
                                        {"Fn::GetAtt": ["HelloHandler2E4FBA4D", "Arn"]},
                                        "/invocations",
                                    ],
                                ]
                            },
                        },
                    },
                },
            },
            "Parameters": {
                "HelloHandlerCodeS3Bucket4359A483": {
                    "Type": "String",
                    "Description": 'S3 bucket for asset "CdkWorkshopStack/HelloHandler/Code"',
                },
                "HelloHandlerCodeS3VersionKey07D12610": {
                    "Type": "String",
                    "Description": 'S3 key for asset version "CdkWorkshopStack/HelloHandler/Code"',
                },
            },
            "Outputs": {
                "Endpoint8024A810": {
                    "Value": {
                        "Fn::Join": [
                            "",
                            [
                                "https://",
                                {"Ref": "EndpointEEF1FD8F"},
                                ".execute-api.",
                                {"Ref": "AWS::Region"},
                                ".",
                                {"Ref": "AWS::URLSuffix"},
                                "/",
                                {"Ref": "EndpointDeploymentStageprodB78BEEA0"},
                                "/",
                            ],
                        ]
                    },
                    "Export": {"Name": "CdkWorkshopStack:Endpoint8024A810"},
                }
            },
        }
        provider = ApiProvider(make_mock_stacks_from_template(template))
        proxy_paths = [Route(path="/{proxy+}", methods=Route.ANY_HTTP_METHODS, function_name="HelloHandler2E4FBA4D")]
        root_paths = [Route(path="/", methods=Route.ANY_HTTP_METHODS, function_name="HelloHandler2E4FBA4D")]
        self.assertCountEqual(provider.routes, proxy_paths + root_paths)


class TestCloudFormationProviderWithApiGatewayV2(TestCase):
    def setUp(self):
        self.input_routes = [
            Route(path="/path1", methods=["GET", "POST"], function_name="SamFunc1"),
            Route(path="/path2", methods=["PUT", "GET"], function_name="SamFunc1"),
            Route(path="/path3", methods=["DELETE"], function_name="SamFunc1"),
        ]

    def test_with_no_apis(self):
        template = {"Resources": {"Api1": {"Type": "AWS::ApiGatewayV2::Api", "Properties": {}}}}

        provider = ApiProvider(make_mock_stacks_from_template(template))

        self.assertEqual(provider.routes, [])

    def test_with_inline_swagger_apis(self):
        template = {
            "Resources": {
                "Api1": {"Type": "AWS::ApiGatewayV2::Api", "Properties": {"Body": make_swagger(self.input_routes)}}
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertCountEqual(self.input_routes, provider.routes)

    def test_with_swagger_as_local_file(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as fp:
            filename = fp.name

            swagger = make_swagger(self.input_routes)

            json.dump(swagger, fp)
            fp.flush()

            template = {
                "Resources": {"Api1": {"Type": "AWS::ApiGatewayV2::Api", "Properties": {"BodyS3Location": filename}}}
            }

            provider = ApiProvider(make_mock_stacks_from_template(template))
            self.assertCountEqual(self.input_routes, provider.routes)

    def test_body_with_swagger_as_local_file_expect_fail(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as fp:
            filename = fp.name

            swagger = make_swagger(self.input_routes)

            json.dump(swagger, fp)
            fp.flush()

            template = {"Resources": {"Api1": {"Type": "AWS::ApiGatewayV2::Api", "Properties": {"Body": filename}}}}
            self.assertRaises(Exception, ApiProvider, template)

    @patch("samcli.lib.providers.cfn_base_api_provider.SwaggerReader")
    def test_with_swagger_as_both_body_and_uri_called(self, SwaggerReaderMock):
        body = {"some": "body"}
        filename = "somefile.txt"

        template = {
            "Resources": {
                "Api1": {"Type": "AWS::ApiGatewayV2::Api", "Properties": {"BodyS3Location": filename, "Body": body}}
            }
        }

        SwaggerReaderMock.return_value.read.return_value = make_swagger(self.input_routes)

        cwd = "foo"
        provider = ApiProvider(make_mock_stacks_from_template(template), cwd=cwd)
        self.assertCountEqual(self.input_routes, provider.routes)
        SwaggerReaderMock.assert_called_with(definition_body=body, definition_uri=filename, working_dir=cwd)

    def test_swagger_with_any_method(self):
        routes = [Route(path="$default", methods=["any"], function_name="SamFunc1")]

        expected_routes = [
            Route(
                path="$default",
                methods=["GET", "DELETE", "PUT", "POST", "HEAD", "OPTIONS", "PATCH"],
                function_name="SamFunc1",
            )
        ]

        template = {
            "Resources": {"Api1": {"Type": "AWS::ApiGatewayV2::Api", "Properties": {"Body": make_swagger(routes)}}}
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertEqual(expected_routes, provider.routes)

    def test_with_quick_create_default_route(self):
        expected_routes = [
            Route(
                path="$default",
                methods=["X-AMAZON-APIGATEWAY-ANY-METHOD"],
                function_name="SamFunc1",
            )
        ]

        template = {
            "Resources": {
                "Api1": {
                    "Type": "AWS::ApiGatewayV2::Api",
                    "Properties": {
                        "Target": "arn:aws:apigateway:us-east-1:lambda:path/2015-03-31/functions/arn:aws:lambda:us-east-1"
                        ":123456789012:function:SamFunc1/invocations",
                        "ProtocolType": "HTTP",
                    },
                }
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertEqual(expected_routes, provider.routes)

    def test_with_quick_create_defined_route(self):
        expected_routes = [
            Route(
                path="/path1",
                methods=["GET"],
                function_name="SamFunc1",
            )
        ]

        template = {
            "Resources": {
                "Api1": {
                    "Type": "AWS::ApiGatewayV2::Api",
                    "Properties": {
                        "Target": "arn:aws:apigateway:us-east-1:lambda:path/2015-03-31/functions/arn:aws:lambda:us-east-1"
                        ":123456789012:function:SamFunc1/invocations",
                        "RouteKey": "GET /path1",
                        "ProtocolType": "HTTP",
                    },
                }
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertEqual(expected_routes, provider.routes)

    def test_with_cors(self):
        expected_cors = Cors(
            allow_origin="https://example.com",
            allow_methods="GET,OPTIONS",
            allow_headers="x-apigateway-header",
            max_age=600,
            expose_headers="x-total-count",
        )

        template = {
            "Resources": {
                "Api1": {
                    "Type": "AWS::ApiGatewayV2::Api",
                    "Properties": {
                        "CorsConfiguration": {
                            "AllowHeaders": ["x-apigateway-header"],
                            "AllowMethods": ["GET"],
                            "AllowOrigins": ["https://example.com"],
                            "ExposeHeaders": ["x-total-count"],
                            "MaxAge": 600,
                        }
                    },
                }
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertEqual(expected_cors, provider.api.cors)


class TestCloudFormationProviderWithApiGatewayV2Route(TestCase):
    def test_basic_http_api_routes(self):
        template = {
            "Resources": {
                "TestHttpApi": {
                    "Type": "AWS::ApiGatewayV2::Api",
                    "Properties": {"name": "testHttpApi", "ProtocolType": "HTTP"},
                },
                "HttpApiRoute": {
                    "Type": "AWS::ApiGatewayV2::Route",
                    "Properties": {
                        "ApiId": "TestHttpApi",
                        "RouteKey": "POST /{proxy+}",
                        "Target": "integrations/HttpApiIntegration",
                    },
                },
                "HttpApiIntegration": {
                    "Type": "AWS::ApiGatewayV2::Integration",
                    "Properties": {
                        "ApiId": "TestHttpApi",
                        "PayloadFormatVersion": "2.0",
                        "IntegrationUri": "arn:aws:apigateway:us-east-1:lambda:path/2015-03-31/functions/"
                        "arn:aws:lambda:us-east-1:123456789012:function:SamFunc1/invocations",
                    },
                },
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))

        self.assertEqual(provider.routes, [Route(function_name="SamFunc1", path="/{proxy+}", methods=["POST"])])

    def test_http_api_routes_no_integration(self):
        template = {
            "Resources": {
                "TestHttpApi": {
                    "Type": "AWS::ApiGatewayV2::Api",
                    "Properties": {"name": "testHttpApi", "ProtocolType": "HTTP"},
                },
                "HttpApiRoute": {
                    "Type": "AWS::ApiGatewayV2::Route",
                    "Properties": {"ApiId": "TestHttpApi", "RouteKey": "POST /{proxy+}"},
                },
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))

        self.assertEqual(provider.routes, [])

    def test_http_api_default_route(self):
        template = {
            "Resources": {
                "TestHttpApi": {
                    "Type": "AWS::ApiGatewayV2::Api",
                    "Properties": {"name": "testHttpApi", "ProtocolType": "HTTP"},
                },
                "HttpApiRoute": {
                    "Type": "AWS::ApiGatewayV2::Route",
                    "Properties": {
                        "ApiId": "TestHttpApi",
                        "RouteKey": "$default",
                        "Target": "integrations/HttpApiIntegration",
                    },
                },
                "HttpApiIntegration": {
                    "Type": "AWS::ApiGatewayV2::Integration",
                    "Properties": {
                        "ApiId": "TestHttpApi",
                        "PayloadFormatVersion": "2.0",
                        "IntegrationUri": "arn:aws:apigateway:us-east-1:lambda:path/2015-03-31/functions/"
                        "arn:aws:lambda:us-east-1:123456789012:function:SamFunc1/invocations",
                    },
                },
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))

        self.assertEqual(
            provider.routes,
            [Route(function_name="SamFunc1", path="$default", methods=["X-AMAZON-APIGATEWAY-ANY-METHOD"])],
        )

    def test_http_api_wrong_route(self):
        template = {
            "Resources": {
                "TestHttpApi": {
                    "Type": "AWS::ApiGatewayV2::Api",
                    "Properties": {"name": "testHttpApi", "ProtocolType": "HTTP"},
                },
                "HttpApiRoute": {
                    "Type": "AWS::ApiGatewayV2::Route",
                    "Properties": {
                        "ApiId": "TestHttpApi",
                        "RouteKey": "GET",
                        "Target": "integrations/HttpApiIntegration",
                    },
                },
                "HttpApiIntegration": {
                    "Type": "AWS::ApiGatewayV2::Integration",
                    "Properties": {
                        "ApiId": "TestHttpApi",
                        "PayloadFormatVersion": "2.0",
                        "IntegrationUri": "arn:aws:apigateway:us-east-1:lambda:path/2015-03-31/functions/"
                        "arn:aws:lambda:us-east-1:123456789012:function:SamFunc1/invocations",
                    },
                },
            }
        }

        self.assertRaises(Exception, ApiProvider, template)


class TestCloudFormationWithApiGatewayV2Stage(TestCase):
    def test_provider_parse_stage_name(self):
        template = {
            "Resources": {
                "Stage": {"Type": "AWS::ApiGatewayV2::Stage", "Properties": {"StageName": "dev", "ApiId": "TestApi"}},
                "TestApi": {
                    "Type": "AWS::ApiGatewayV2::Api",
                    "Properties": {
                        "Body": {
                            "openapi": "3.0",
                            "paths": {
                                "/path": {
                                    "get": {
                                        "x-amazon-apigateway-integration": {
                                            "httpMethod": "POST",
                                            "type": "aws_proxy",
                                            "uri": {
                                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31"
                                                "/functions/${NoApiEventFunction.Arn}/invocations"
                                            },
                                            "responses": {},
                                        }
                                    }
                                }
                            },
                        }
                    },
                },
            }
        }
        provider = ApiProvider(make_mock_stacks_from_template(template))
        route1 = Route(path="/path", methods=["GET"], function_name="NoApiEventFunction")

        self.assertIn(route1, provider.routes)
        self.assertEqual(provider.api.stage_name, "dev")
        self.assertEqual(provider.api.stage_variables, None)

    def test_provider_stage_variables(self):
        template = {
            "Resources": {
                "Stage": {
                    "Type": "AWS::ApiGatewayV2::Stage",
                    "Properties": {
                        "StageName": "dev",
                        "Variables": {"vis": "data", "random": "test", "foo": "bar"},
                        "ApiId": "TestApi",
                    },
                },
                "TestApi": {
                    "Type": "AWS::ApiGatewayV2::Api",
                    "Properties": {
                        "Body": {
                            "openapi": "3.0",
                            "paths": {
                                "/path": {
                                    "get": {
                                        "x-amazon-apigateway-integration": {
                                            "httpMethod": "POST",
                                            "type": "aws_proxy",
                                            "uri": {
                                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31"
                                                "/functions/${NoApiEventFunction.Arn}/invocations"
                                            },
                                            "responses": {},
                                        }
                                    }
                                }
                            },
                        }
                    },
                },
            }
        }
        provider = ApiProvider(make_mock_stacks_from_template(template))
        route1 = Route(path="/path", methods=["GET"], function_name="NoApiEventFunction")
        self.assertIn(route1, provider.routes)
        self.assertEqual(provider.api.stage_name, "dev")
        self.assertEqual(provider.api.stage_variables, {"vis": "data", "random": "test", "foo": "bar"})

    def test_multi_stage_get_all(self):
        resources = OrderedDict(
            {
                "ProductionApi": {
                    "Type": "AWS::ApiGatewayV2::Api",
                    "Properties": {
                        "Body": {
                            "openapi": "3.0",
                            "paths": {
                                "/path": {
                                    "get": {
                                        "x-amazon-apigateway-integration": {
                                            "httpMethod": "POST",
                                            "type": "aws_proxy",
                                            "uri": {
                                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31"
                                                "/functions/${NoApiEventFunction.Arn}/invocations"
                                            },
                                            "responses": {},
                                        }
                                    }
                                },
                                "/anotherpath": {
                                    "post": {
                                        "x-amazon-apigateway-integration": {
                                            "httpMethod": "POST",
                                            "type": "aws_proxy",
                                            "uri": {
                                                "Fn::Sub": "arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31"
                                                "/functions/${NoApiEventFunction.Arn}/invocations"
                                            },
                                            "responses": {},
                                        }
                                    }
                                },
                            },
                        }
                    },
                }
            }
        )
        resources["StageDev"] = {
            "Type": "AWS::ApiGatewayV2::Stage",
            "Properties": {
                "StageName": "dev",
                "Variables": {"vis": "data", "random": "test", "foo": "bar"},
                "ApiId": "ProductionApi",
            },
        }
        resources["StageProd"] = {
            "Type": "AWS::ApiGatewayV2::Stage",
            "Properties": {
                "StageName": "Production",
                "Variables": {"vis": "prod data", "random": "test", "foo": "bar"},
                "ApiId": "ProductionApi",
            },
        }
        template = {"Resources": resources}
        provider = ApiProvider(make_mock_stacks_from_template(template))

        result = [f for f in provider.get_all()]
        routes = result[0].routes

        route1 = Route(path="/path", methods=["GET"], function_name="NoApiEventFunction")
        route2 = Route(path="/anotherpath", methods=["POST"], function_name="NoApiEventFunction")
        self.assertEqual(len(routes), 2)
        self.assertIn(route1, routes)
        self.assertIn(route2, routes)

        self.assertEqual(provider.api.stage_name, "Production")
        self.assertEqual(provider.api.stage_variables, {"vis": "prod data", "random": "test", "foo": "bar"})


class TestApiGatewayMethodCorsSettings(TestCase):
    def test_cors_set_in_method(self):
        expected_cors = Cors(
            allow_origin="*",
            allow_methods="DELETE,GET,HEAD,OPTIONS,PATCH,POST,PUT",
            allow_headers="Content-Type,X-Amz-Date,Authorization,X-Api-Key,X-Amz-Security-Token,X-Amz-User-Agent",
            max_age=None,
            allow_credentials=None,
        )

        template = {
            "Resources": {
                "ApiOPTIONS": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "OPTIONS",
                        "Integration": {
                            "IntegrationResponses": [
                                {
                                    "ResponseParameters": {
                                        "method.response.header.Access-Control-Allow-Headers": "'Content-Type,X-Amz-Date,Authorization,X-Api-Key,X-Amz-Security-Token,X-Amz-User-Agent'",
                                        "method.response.header.Access-Control-Allow-Origin": "'*'",
                                        "method.response.header.Access-Control-Allow-Methods": "'OPTIONS,GET,PUT,POST,DELETE,PATCH,HEAD'",
                                    },
                                    "StatusCode": "204",
                                }
                            ]
                        },
                    },
                },
            }
        }
        provider = ApiProvider(make_mock_stacks_from_template(template))
        # CORS should now be on the route, not globally on the API
        self.assertEqual(len(provider.routes), 1)
        route = provider.routes[0]
        self.assertEqual(expected_cors, route.cors)

    def test_multiple_options_methods_with_different_cors(self):
        """Test that multiple OPTIONS methods with different CORS configurations are handled correctly per-route"""
        template = {
            "Resources": {
                "PostResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {
                        "PathPart": "post",
                    },
                },
                "PutResource": {
                    "Type": "AWS::ApiGateway::Resource",
                    "Properties": {
                        "PathPart": "put",
                    },
                },
                "ApiGatewayMethodPostOptions": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "OPTIONS",
                        "ResourceId": "PostResource",
                        "Integration": {
                            "IntegrationResponses": [
                                {
                                    "StatusCode": "200",
                                    "ResponseParameters": {
                                        "method.response.header.Access-Control-Allow-Origin": "'*'",
                                        "method.response.header.Access-Control-Allow-Headers": "'Content-Type,X-Amz-Date,Authorization'",
                                        "method.response.header.Access-Control-Allow-Methods": "'OPTIONS,POST'",
                                    },
                                }
                            ],
                        },
                    },
                },
                "ApiGatewayMethodPutOptions": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "OPTIONS",
                        "ResourceId": "PutResource",
                        "Integration": {
                            "IntegrationResponses": [
                                {
                                    "StatusCode": "200",
                                    "ResponseParameters": {
                                        "method.response.header.Access-Control-Allow-Origin": "'*'",
                                        "method.response.header.Access-Control-Allow-Headers": "'Content-Type,X-Amz-Date,Authorization'",
                                        "method.response.header.Access-Control-Allow-Methods": "'OPTIONS,PUT'",
                                    },
                                }
                            ],
                        },
                    },
                },
            }
        }

        provider = ApiProvider(make_mock_stacks_from_template(template))

        # Find the routes
        post_route = None
        put_route = None
        for route in provider.routes:
            if route.path == "/post":
                post_route = route
            elif route.path == "/put":
                put_route = route

        # Verify both routes exist
        self.assertIsNotNone(post_route, "Post route should exist")
        self.assertIsNotNone(put_route, "Put route should exist")

        # Verify each route has its own CORS configuration
        self.assertIsNotNone(post_route.cors, "Post route should have CORS")
        self.assertIsNotNone(put_route.cors, "Put route should have CORS")

        # Verify the CORS methods are different
        self.assertEqual(post_route.cors.allow_methods, "OPTIONS,POST", "Post route should allow OPTIONS,POST")
        self.assertEqual(put_route.cors.allow_methods, "OPTIONS,PUT", "Put route should allow OPTIONS,PUT")

        # Verify other CORS properties are the same
        self.assertEqual(post_route.cors.allow_origin, "*")
        self.assertEqual(put_route.cors.allow_origin, "*")
        self.assertEqual(post_route.cors.allow_headers, "Content-Type,X-Amz-Date,Authorization")
        self.assertEqual(put_route.cors.allow_headers, "Content-Type,X-Amz-Date,Authorization")

    def test_cors_not_set_for_other_integration_responses(self):
        template = {
            "Resources": {
                "APIMethod": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "GET",
                        "Integration": {
                            "IntegrationResponses": [
                                {
                                    "ResponseParameters": {
                                        "method.response.header.Header": "Some-header",
                                    },
                                    "StatusCode": "200",
                                }
                            ]
                        },
                    },
                }
            }
        }
        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertIsNone(provider.api.cors)

    def test_empty_integration_array(self):
        template = {
            "Resources": {
                "APIMethod": {
                    "Type": "AWS::ApiGateway::Method",
                    "Properties": {
                        "HttpMethod": "GET",
                        "Integration": {"IntegrationResponses": None},
                    },
                }
            }
        }
        provider = ApiProvider(make_mock_stacks_from_template(template))
        self.assertIsNone(provider.api.cors)


class TestExtractResourcesWithDisableAuthorizerFlag(TestCase):
    @parameterized.expand(
        [
            ("when enabled doesn't extract authorizer", True),
            ("when disabled extracts authorizer", False),
        ]
    )
    @patch("samcli.lib.providers.cfn_api_provider.CfnApiProvider._get_route_function_name")
    def test_extract_resources_apigw_v2_route(self, _, disable_authorizer, mock_get_route_function_name: Mock):
        template = {
            "Resources": {
                "MyRoute": {
                    "Type": "AWS::ApiGatewayV2::Route",
                    "Properties": {
                        "ApiId": "MockApiId",
                        "AuthorizationType": "CUSTOM",
                        "RouteKey": "Get /Test",
                        "Target": "DummyTarget",
                        "AuthorizerId": "AuthorizerId",
                        "OperationName": "MockOperation",
                    },
                },
            }
        }
        mock_get_route_function_name.return_value = ("Dummy", "Values")
        provider = CfnApiProvider()
        mock_collector = Mock()
        mock_collector.add_routes = Mock()
        provider._extract_cfn_gateway_v2_route(
            stack_path="stack_path",
            resources={},
            logical_id="MyRoute",
            route_resource=template["Resources"]["MyRoute"],
            collector=mock_collector,
            disable_authorizer=disable_authorizer,
        )

        if disable_authorizer:
            route = mock_collector.add_routes.call_args[0][1][0]
            self.assertIsNone(route.authorizer_name)

        if not disable_authorizer:
            mock_collector.add_routes.assert_called()
            route = mock_collector.add_routes.call_args[0][1][0]
            self.assertEqual(route.authorizer_name, "AuthorizerId")

    @parameterized.expand(
        [("when disable authorizer flag is enabled", True), ("when disable authorizer flag is disabled", False)]
    )
    @patch("samcli.lib.providers.cfn_api_provider.CfnApiProvider._extract_cfn_gateway_v2_authorizer")
    @patch("samcli.lib.providers.cfn_api_provider.CfnApiProvider._extract_cloud_formation_authorizer")
    def test_extract_resources_skips_authorizer_resource(
        self,
        _,
        disable_authorizer,
        mock_extract_cfn_gateway_v2_authorizer: Mock,
        mock_extract_cloud_formation_authorizer: Mock,
    ):
        template = {
            "Resources": {
                "AuthorizerV2": {
                    "Type": "AWS::ApiGatewayV2::Authorizer",
                    "Properties": {"ApiId": "DummyId", "AuthorizerType": "REQUEST", "Name": "my-authorizer-v2"},
                },
                "Authorizer": {
                    "Type": "AWS::ApiGateway::Authorizer",
                    "Properties": {"Name": "my-authorizer", "RestApiId": "DummyId", "Type": "TOKEN"},
                },
            }
        }
        provider = CfnApiProvider()
        mock_collector = Mock()
        provider.extract_resources(
            stacks=make_mock_stacks_from_template(template),
            collector=mock_collector,
            disable_authorizer=disable_authorizer,
        )

        if disable_authorizer:
            mock_extract_cfn_gateway_v2_authorizer.assert_not_called()
            mock_extract_cloud_formation_authorizer.assert_not_called()
        if not disable_authorizer:
            mock_extract_cfn_gateway_v2_authorizer.assert_called_once()  # Testing inverse
            mock_extract_cloud_formation_authorizer.assert_called_once()

    @parameterized.expand(
        [("when enabled does not extract authorizer", True), ("when disabled extracts authorizer", False)]
    )
    def test_extract_api_gateway_method(self, _, disable_authorizer):
        template = {
            "MyMethod": {
                "Type": "AWS::ApiGateway::Method",
                "Properties": {
                    "HttpMethod": "GET",
                    "ResourceId": "DummyId",
                    "RestApiId": "DummyId",
                    "AuthorizerId": "AuthorizerId",
                },
            }
        }
        provider = CfnApiProvider()
        mock_collector = Mock()
        mock_collector.add_routes = Mock()

        provider._extract_cloud_formation_method(
            stack_path="",
            resources={},
            logical_id="MyMethod",
            method_resource=template["MyMethod"],
            collector=mock_collector,
            disable_authorizer=disable_authorizer,
        )

        route = mock_collector.add_routes.call_args.args[1][0]

        if disable_authorizer:
            self.assertIsNone(route.authorizer_name)
        if not disable_authorizer:
            self.assertEqual(route.authorizer_name, "AuthorizerId")


class TestCollectLambdaAuthorizersWithApiGatewayV1Resources(TestCase):
    @parameterized.expand(
        [
            (  # test token auth WITHOUT validation
                {
                    "Properties": {
                        "Type": "TOKEN",
                        "RestApiId": "my-rest-api",
                        "Name": "my-auth-name",
                        "AuthorizerUri": "arn",
                        "IdentitySource": "method.request.header.auth",
                    }
                },
                {
                    "my-auth-id": LambdaAuthorizer(
                        payload_version="1.0",
                        authorizer_name="my-auth-name",
                        type=LambdaAuthorizer.TOKEN,
                        lambda_name="my-lambda",
                        identity_sources=["method.request.header.auth"],
                    )
                },
            ),
            (  # test token auth WITH validation
                {
                    "Properties": {
                        "Type": "TOKEN",
                        "RestApiId": "my-rest-api",
                        "Name": "my-auth-name",
                        "AuthorizerUri": "arn",
                        "IdentitySource": "method.request.header.auth",
                        "IdentityValidationExpression": "*",
                    }
                },
                {
                    "my-auth-id": LambdaAuthorizer(
                        payload_version="1.0",
                        authorizer_name="my-auth-name",
                        type=LambdaAuthorizer.TOKEN,
                        lambda_name="my-lambda",
                        identity_sources=["method.request.header.auth"],
                        validation_string="*",
                    )
                },
            ),
            (  # test request auth
                {
                    "Properties": {
                        "Type": "REQUEST",
                        "RestApiId": "my-rest-api",
                        "Name": "my-auth-name",
                        "AuthorizerUri": "arn",
                        "IdentitySource": "method.request.header.auth, method.request.querystring.abc",
                    }
                },
                {
                    "my-auth-id": LambdaAuthorizer(
                        payload_version="1.0",
                        authorizer_name="my-auth-name",
                        type=LambdaAuthorizer.REQUEST,
                        lambda_name="my-lambda",
                        identity_sources=["method.request.header.auth", "method.request.querystring.abc"],
                    )
                },
            ),
        ]
    )
    @patch("samcli.commands.local.lib.swagger.integration_uri.LambdaUri.get_function_name")
    @patch("samcli.commands.local.lib.validators.lambda_auth_props.LambdaAuthorizerV1Validator.validate")
    def test_collect_v1_lambda_authorizer(self, resource, expected_authorizer, validator_mock, get_func_name_mock):
        lambda_auth_logical_id = "my-auth-id"

        # mock ARN resolving function
        auth_lambda_func_name = "my-lambda"
        get_func_name_mock.return_value = auth_lambda_func_name

        validator_mock.return_value = True

        mock_collector = Mock()
        mock_collector.add_authorizers = Mock()

        CfnApiProvider._extract_cloud_formation_authorizer(lambda_auth_logical_id, resource, mock_collector)

        mock_collector.add_authorizers.assert_called_with("my-rest-api", expected_authorizer)


class TestCollectLambdaAuthorizersWithApiGatewayV2Resources(TestCase):
    @patch("samcli.commands.local.lib.swagger.integration_uri.LambdaUri.get_function_name")
    @patch("samcli.commands.local.lib.validators.lambda_auth_props.LambdaAuthorizerV2Validator.validate")
    def test_collect_v2_lambda_authorizer(self, validator_mock, get_func_name_mock):
        identity_sources = ["$request.header.auth", "$context.something"]

        properties = {
            "Properties": {
                "AuthorizerType": "REQUEST",
                "ApiId": "my-rest-api",
                "Name": "my-auth-name",
                "AuthorizerUri": "arn",
                "IdentitySource": identity_sources,
                "AuthorizerPayloadFormatVersion": "2.0",
            }
        }

        expected_authorizers = {
            "my-auth-id": LambdaAuthorizer(
                payload_version="2.0",
                authorizer_name="my-auth-name",
                type=LambdaAuthorizer.REQUEST,
                lambda_name="my-lambda",
                identity_sources=identity_sources,
            )
        }

        lambda_auth_logical_id = "my-auth-id"

        # mock ARN resolving function
        auth_lambda_func_name = "my-lambda"
        get_func_name_mock.return_value = auth_lambda_func_name

        mock_collector = Mock()
        mock_collector.add_authorizers = Mock()

        validator_mock.return_value = True

        CfnApiProvider._extract_cfn_gateway_v2_authorizer(lambda_auth_logical_id, properties, mock_collector)

        mock_collector.add_authorizers.assert_called_with("my-rest-api", expected_authorizers)
