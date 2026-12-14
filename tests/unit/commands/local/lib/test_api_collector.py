from unittest import TestCase
from unittest.mock import Mock

from parameterized import parameterized

from samcli.lib.providers.api_collector import ApiCollector
from samcli.lib.providers.provider import Cors
from samcli.local.apigw.authorizers.authorizer import Authorizer
from samcli.local.apigw.local_apigw_service import LocalApigwService
from samcli.local.apigw.route import Route


class TestApiCollector_linking_authorizer(TestCase):
    def setUp(self):
        self.apigw_id = "apigw1"

        self.api_collector = ApiCollector()

    @parameterized.expand(
        [
            (  # test link default authorizer
                [
                    Route(
                        function_name="func1",
                        path="path1",
                        methods=["get"],
                        stack_path="path1",
                        authorizer_name=None,
                        use_default_authorizer=True,
                    )
                ],
                {
                    "auth1": Authorizer(authorizer_name="auth1", type="token1", payload_version="1.0"),
                    "auth2": Authorizer(authorizer_name="auth2", type="token2", payload_version="1.0"),
                },
                "auth1",
                [
                    Route(
                        function_name="func1",
                        path="path1",
                        methods=["get"],
                        stack_path="path1",
                        authorizer_name="auth1",
                        authorizer_object=Authorizer(authorizer_name="auth1", type="token1", payload_version="1.0"),
                        use_default_authorizer=True,
                    )
                ],
            ),
            (  # test link non existant default authorizer
                [
                    Route(
                        function_name="func1",
                        path="path1",
                        methods=["get"],
                        stack_path="path1",
                        authorizer_name=None,
                        use_default_authorizer=True,
                    )
                ],
                {
                    "auth1": Authorizer(authorizer_name="auth1", type="token1", payload_version="1.0"),
                    "auth2": Authorizer(authorizer_name="auth2", type="token2", payload_version="1.0"),
                },
                None,
                [
                    Route(
                        function_name="func1",
                        path="path1",
                        methods=["get"],
                        stack_path="path1",
                        authorizer_name=None,
                        authorizer_object=None,
                        use_default_authorizer=True,
                    )
                ],
            ),
            (  # test no authorizer defined in route
                [
                    Route(
                        function_name="func1",
                        path="path1",
                        methods=["get"],
                        stack_path="path1",
                        authorizer_name=None,
                        use_default_authorizer=False,
                    )
                ],
                {
                    "auth1": Authorizer(authorizer_name="auth1", type="token1", payload_version="1.0"),
                    "auth2": Authorizer(authorizer_name="auth2", type="token2", payload_version="1.0"),
                },
                "auth1",
                [
                    Route(
                        function_name="func1",
                        path="path1",
                        methods=["get"],
                        stack_path="path1",
                        authorizer_name=None,
                        authorizer_object=None,
                        use_default_authorizer=False,
                    )
                ],
            ),
            (  # test linking defined authorizer
                [
                    Route(
                        function_name="func1",
                        path="path1",
                        methods=["get"],
                        stack_path="path1",
                        authorizer_name="auth2",
                    )
                ],
                {
                    "auth1": Authorizer(authorizer_name="auth1", type="token1", payload_version="1.0"),
                    "auth2": Authorizer(authorizer_name="auth2", type="token2", payload_version="1.0"),
                },
                "auth1",
                [
                    Route(
                        function_name="func1",
                        path="path1",
                        methods=["get"],
                        stack_path="path1",
                        authorizer_name="auth2",
                        authorizer_object=Authorizer(authorizer_name="auth2", type="token2", payload_version="1.0"),
                    )
                ],
            ),
            (  # test linking unsupported authorizer
                [
                    Route(
                        function_name="func1",
                        path="path1",
                        methods=["get"],
                        stack_path="path1",
                        authorizer_name="unsupported",
                    )
                ],
                {
                    "auth1": Authorizer(authorizer_name="auth1", type="token1", payload_version="1.0"),
                    "auth2": Authorizer(authorizer_name="auth2", type="token2", payload_version="1.0"),
                },
                "auth1",
                [
                    Route(
                        function_name="func1",
                        path="path1",
                        methods=["get"],
                        stack_path="path1",
                        authorizer_name=None,
                        authorizer_object=None,
                    )
                ],
            ),
        ]
    )
    def test_link_authorizers(self, routes, authorizers, default_authorizer, expected_routes):
        self.api_collector._route_per_resource[self.apigw_id] = routes
        self.api_collector._authorizers_per_resources[self.apigw_id] = authorizers
        self.api_collector._default_authorizer_per_resource[self.apigw_id] = default_authorizer

        self.api_collector._link_authorizers()

        self.assertEqual(self.api_collector._route_per_resource, {self.apigw_id: expected_routes})


class TestApiCollector_dedupe_function_routes(TestCase):
    def setUp(self):
        self.auth1 = Authorizer(authorizer_name="MyAuthorizer", type="REQUEST", payload_version="1.0")
        self.auth2 = Authorizer(authorizer_name="OtherAuthorizer", type="REQUEST", payload_version="1.0")

    def test_any_with_authorizer_and_explicit_options_without_authorizer(self):
        """Issue #9165: explicit OPTIONS (NONE) must not drop ANY route's authorizer or duplicate OPTIONS."""
        collector = ApiCollector()
        any_route = Route(
            function_name="AuthorizedFunction",
            path="/{proxy+}",
            methods=["ANY"],
            authorizer_name="MyAuthorizer",
        )
        options_route = Route(
            function_name="AuthorizedFunction",
            path="/{proxy+}",
            methods=["OPTIONS"],
            authorizer_name=None,
        )
        collector.add_routes("Api", [any_route, options_route])
        collector.add_authorizers("Api", {"MyAuthorizer": self.auth1})

        api = collector.get_api()

        self.assertEqual(len(api.routes), 2)
        routes_by_auth = {r.authorizer_name: r for r in api.routes}
        self.assertEqual(
            routes_by_auth["MyAuthorizer"].methods,
            ["DELETE", "GET", "HEAD", "PATCH", "POST", "PUT"],
        )
        self.assertEqual(routes_by_auth["MyAuthorizer"].authorizer_object, self.auth1)
        self.assertEqual(routes_by_auth[None].methods, ["OPTIONS"])
        self.assertIsNone(routes_by_auth[None].authorizer_object)

    def test_explicit_options_before_any_with_authorizer(self):
        """Explicit OPTIONS takes precedence over ANY regardless of template resource order."""
        collector = ApiCollector()
        options_route = Route(
            function_name="AuthorizedFunction",
            path="/{proxy+}",
            methods=["OPTIONS"],
            authorizer_name=None,
        )
        any_route = Route(
            function_name="AuthorizedFunction",
            path="/{proxy+}",
            methods=["ANY"],
            authorizer_name="MyAuthorizer",
        )
        collector.add_routes("Api", [options_route, any_route])
        collector.add_authorizers("Api", {"MyAuthorizer": self.auth1})

        api = collector.get_api()

        self.assertEqual(len(api.routes), 2)
        routes_by_auth = {r.authorizer_name: r for r in api.routes}
        self.assertEqual(
            routes_by_auth["MyAuthorizer"].methods,
            ["DELETE", "GET", "HEAD", "PATCH", "POST", "PUT"],
        )
        self.assertEqual(routes_by_auth[None].methods, ["OPTIONS"])

    def test_same_path_and_function_different_authorizers_not_merged(self):
        """Methods with distinct authorizers on the same path/function must stay separate."""
        routes = [
            Route(
                function_name="Func",
                path="/items",
                methods=["GET"],
                authorizer_name="MyAuthorizer",
                authorizer_object=self.auth1,
            ),
            Route(
                function_name="Func",
                path="/items",
                methods=["POST"],
                authorizer_name="OtherAuthorizer",
                authorizer_object=self.auth2,
            ),
        ]

        deduped = ApiCollector.dedupe_function_routes(routes)

        self.assertEqual(len(deduped), 2)
        by_auth = {r.authorizer_name: r for r in deduped}
        self.assertEqual(by_auth["MyAuthorizer"].methods, ["GET"])
        self.assertEqual(by_auth["MyAuthorizer"].authorizer_object, self.auth1)
        self.assertEqual(by_auth["OtherAuthorizer"].methods, ["POST"])
        self.assertEqual(by_auth["OtherAuthorizer"].authorizer_object, self.auth2)

    def test_same_path_function_and_authorizer_still_merged_without_duplicate_methods(self):
        """Routes sharing function, path, and authorizer still merge and deduplicate methods."""
        routes = [
            Route(
                function_name="Func",
                path="/items",
                methods=["ANY"],
                authorizer_name="MyAuthorizer",
                authorizer_object=self.auth1,
            ),
            Route(
                function_name="Func",
                path="/items",
                methods=["OPTIONS"],
                authorizer_name="MyAuthorizer",
                authorizer_object=self.auth1,
            ),
        ]

        deduped = ApiCollector.dedupe_function_routes(routes)

        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0].authorizer_name, "MyAuthorizer")
        self.assertEqual(
            deduped[0].methods,
            ["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"],
        )

    def test_normalize_cors_methods_does_not_add_options_when_path_already_has_options_route(self):
        """API-level CORS must not stamp OPTIONS onto an authorized route when an OPTIONS route already exists."""
        any_route = Route(
            function_name="AuthorizedFunction",
            path="/{proxy+}",
            methods=["DELETE", "GET", "HEAD", "PATCH", "POST", "PUT"],
            authorizer_name="MyAuthorizer",
            authorizer_object=self.auth1,
        )
        options_route = Route(
            function_name="AuthorizedFunction",
            path="/{proxy+}",
            methods=["OPTIONS"],
            authorizer_name=None,
        )
        other_route = Route(
            function_name="OtherFunction",
            path="/health",
            methods=["GET"],
        )

        normalized = ApiCollector.normalize_cors_methods(
            [any_route, options_route, other_route],
            Cors(allow_origin="*"),
        )

        self.assertNotIn("OPTIONS", normalized[0].methods)
        self.assertEqual(normalized[1].methods, ["OPTIONS"])
        self.assertIn("OPTIONS", normalized[2].methods)

    def test_any_route_does_not_mutate_class_any_http_methods(self):
        """Creating or deduping ANY routes must not mutate Route.ANY_HTTP_METHODS."""
        original = list(Route.ANY_HTTP_METHODS)
        routes = [
            Route(function_name="Func", path="/a", methods=["ANY"]),
            Route(function_name="Func", path="/a", methods=["GET"]),
        ]
        ApiCollector.dedupe_function_routes(routes)
        self.assertEqual(Route.ANY_HTTP_METHODS, original)

    def test_local_apigw_service_mounts_any_and_options_with_distinct_authorizers(self):
        """LocalApigwService routes GET to the authorized ANY route and OPTIONS to the unauthenticated route."""
        collector = ApiCollector()
        collector.add_routes(
            "Api",
            [
                Route(
                    function_name="AuthorizedFunction",
                    path="/{proxy+}",
                    methods=["ANY"],
                    authorizer_name="MyAuthorizer",
                ),
                Route(
                    function_name="AuthorizedFunction",
                    path="/{proxy+}",
                    methods=["OPTIONS"],
                    authorizer_name=None,
                ),
            ],
        )
        collector.add_authorizers("Api", {"MyAuthorizer": self.auth1})
        api = collector.get_api()

        service = LocalApigwService(api=api, lambda_runner=Mock())
        service.create()

        get_route = service._dict_of_routes["/<path:proxy>:GET"]
        options_route = service._dict_of_routes["/<path:proxy>:OPTIONS"]
        self.assertEqual(get_route.authorizer_name, "MyAuthorizer")
        self.assertEqual(get_route.authorizer_object, self.auth1)
        self.assertIsNone(options_route.authorizer_name)
        self.assertIsNone(options_route.authorizer_object)
