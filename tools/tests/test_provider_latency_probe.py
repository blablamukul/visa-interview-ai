from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from tools.provider_latency_probe import describe_probe_error, resolve_azure_realtime_deployments


class AzureDeploymentResolutionTests(unittest.TestCase):
    def test_exact_realtime_deployments_are_resolved_in_role_order(self) -> None:
        secret = json.dumps(
            {
                "roles": {
                    "realtime_default": "gpt-realtime-2.1",
                    "realtime_mini": "gpt-realtime-2.1-mini",
                    "realtime_alternate": "gpt-realtime-2",
                    "judge_default": "gpt-5.6-sol",
                },
                "deployments": {
                    "realtime_default": "gpt-realtime-2.1",
                    "realtime_mini": "gpt-realtime-2.1-mini",
                    "realtime_alternate": "gpt-realtime-2",
                    "judge_default": "gpt-5.6-sol",
                },
            }
        )

        self.assertEqual(
            resolve_azure_realtime_deployments(secret),
            ("gpt-realtime-2.1", "gpt-realtime-2.1-mini", "gpt-realtime-2"),
        )

    def test_websocket_rejection_body_preserves_operation_not_supported(self) -> None:
        error = RuntimeError("server rejected WebSocket connection: HTTP 400")
        error.response = SimpleNamespace(  # type: ignore[attr-defined]
            body=bytearray(
                json.dumps(
                    {
                        "error": {
                            "code": "OperationNotSupported",
                            "message": (
                                "The realtime operation is not supported by this deployment."
                            ),
                        }
                    }
                ).encode()
            )
        )

        code, message = describe_probe_error(error)

        self.assertEqual(code, "OperationNotSupported")
        self.assertIn("not supported", message)


if __name__ == "__main__":
    unittest.main()
