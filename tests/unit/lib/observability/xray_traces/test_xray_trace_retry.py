from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock, patch

from botocore.session import Session
from botocore.stub import ANY, Stubber
from parameterized import parameterized

from samcli.lib.observability.xray_traces.xray_event_puller import XRayTracePuller
from samcli.lib.observability.xray_traces.xray_events import XRayTraceEvent


class TestXRayTraceRetry(TestCase):
    @parameterized.expand([(0,), (5,)])
    def test_retries_throttled_batch_without_replaying_delivered_traces(self, delivered_count: int) -> None:
        client = Session().create_client(
            "xray", region_name="us-east-1", aws_access_key_id="testing", aws_secret_access_key="testing"
        )
        self.addCleanup(client.close)
        consumer = Mock()
        puller = XRayTracePuller(client, consumer, max_retries=2)
        trace_ids = [f"1-5e0be100-{number:024x}" for number in range(delivered_count + 1)]
        start_time = datetime(2020, 1, 1, tzinfo=timezone.utc)
        poll_params = {"TimeRangeType": "TraceId", "StartTime": start_time, "EndTime": ANY}
        summaries = {"TraceSummaries": [{"Id": trace_id, "Revision": 1} for trace_id in trace_ids]}

        def stop_after_last_trace(event: XRayTraceEvent) -> None:
            if event.id == trace_ids[-1]:
                puller.stop_tailing()

        consumer.consume.side_effect = stop_after_last_trace

        with (
            Stubber(client) as stubber,
            patch("samcli.lib.observability.xray_traces.xray_event_puller.time.sleep"),
        ):
            stubber.add_response("get_trace_summaries", summaries, poll_params)
            if delivered_count:
                stubber.add_response(
                    "batch_get_traces",
                    {
                        "Traces": [
                            {"Id": trace_id, "Segments": [{"Document": '{"end_time": 1577836920}'}]}
                            for trace_id in trace_ids[:-1]
                        ]
                    },
                    {"TraceIds": trace_ids[:-1]},
                )
            stubber.add_client_error(
                "batch_get_traces",
                service_error_code="ThrottledException",
                http_status_code=429,
                expected_params={"TraceIds": trace_ids[-1:]},
            )
            stubber.add_response("get_trace_summaries", summaries, poll_params)
            stubber.add_response("batch_get_traces", {"Traces": [{"Id": trace_ids[-1]}]}, {"TraceIds": trace_ids[-1:]})

            puller.tail(start_time)

            stubber.assert_no_pending_responses()
        self.assertEqual([call.args[0].id for call in consumer.consume.call_args_list], trace_ids)
