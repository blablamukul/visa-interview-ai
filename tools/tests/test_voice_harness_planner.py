from __future__ import annotations

import json
import traceback
import unittest
from urllib.parse import urlsplit

from tools.voice_harness.planner import (
    planner_url_from_websocket_url,
    reserve_interview_plan,
)


class InterviewPlanReservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_post_returns_the_reserved_plan_and_session(self) -> None:
        observed: dict[str, object] = {}

        def requester(
            method: str,
            url: str,
            body: bytes | None,
            headers: dict[str, str],
            timeout_seconds: float,
        ) -> tuple[int, bytes]:
            observed.update(
                method=method,
                url=url,
                body=json.loads(body or b"{}"),
                headers=dict(headers),
                timeout_seconds=timeout_seconds,
            )
            return 201, json.dumps(
                {
                    "plan_id": "plan_0123456789abcdef01234567",
                    "session_id": "session_reserved_01",
                    "status": "ready",
                }
            ).encode()

        reservation = await reserve_interview_plan(
            "https://example.test/api/interview-plans",
            id_token="fresh-id-token",
            persona_id="strict",
            realism_level="standard",
            requester=requester,
        )

        self.assertEqual(reservation.plan_id, "plan_0123456789abcdef01234567")
        self.assertEqual(reservation.session_id, "session_reserved_01")
        self.assertEqual(reservation.status, "ready")
        self.assertEqual(observed["method"], "POST")
        self.assertEqual(observed["url"], "https://example.test/api/interview-plans")
        self.assertEqual(
            observed["body"],
            {
                "persona_id": "strict",
                "realism_level": "standard",
                "session_kind": "interview",
            },
        )
        self.assertEqual(
            observed["headers"],
            {
                "Accept": "application/json",
                "Authorization": "Bearer fresh-id-token",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(observed["timeout_seconds"], 120.0)

    async def test_pending_plan_is_polled_with_the_same_auth_until_ready(self) -> None:
        calls: list[tuple[str, str, bytes | None, dict[str, str], float]] = []

        def requester(
            method: str,
            url: str,
            body: bytes | None,
            headers: dict[str, str],
            timeout_seconds: float,
        ) -> tuple[int, bytes]:
            calls.append((method, url, body, dict(headers), timeout_seconds))
            status = "pending" if len(calls) == 1 else "ready"
            return 200, json.dumps(
                {
                    "plan_id": "plan_0123456789abcdef01234567",
                    "session_id": "reserved-session-7",
                    "status": status,
                }
            ).encode()

        reservation = await reserve_interview_plan(
            "https://example.test/api/interview-plans",
            id_token="fresh-id-token",
            persona_id="neutral",
            realism_level="full",
            requester=requester,
            poll_interval_seconds=0,
        )

        self.assertEqual(reservation.status, "ready")
        self.assertEqual(
            [(method, url) for method, url, _, _, _ in calls],
            [
                ("POST", "https://example.test/api/interview-plans"),
                (
                    "GET",
                    "https://example.test/api/interview-plans/plan_0123456789abcdef01234567",
                ),
            ],
        )
        self.assertIsNone(calls[1][2])
        self.assertEqual(calls[1][3]["Authorization"], "Bearer fresh-id-token")
        self.assertEqual([call[4] for call in calls], [120.0, 120.0])

    def test_planner_url_is_derived_from_the_websocket_origin_without_query_secrets(self) -> None:
        url = planner_url_from_websocket_url(
            "wss://example.test/ws/browser?token=legacy&id_token=legacy"
        )

        self.assertEqual(url, "https://example.test/api/interview-plans")
        self.assertEqual(urlsplit(url).query, "")

    async def test_plan_failures_do_not_expose_the_bearer_token_or_response_body(self) -> None:
        def requester(
            method: str,
            url: str,
            body: bytes | None,
            headers: dict[str, str],
            timeout_seconds: float,
        ) -> tuple[int, bytes]:
            del method, url, body, headers, timeout_seconds
            return 401, b'{"id_token":"response-secret"}'

        with self.assertRaisesRegex(
            RuntimeError,
            "^Interview plan reservation failed$",
        ) as raised:
            await reserve_interview_plan(
                "https://example.test/api/interview-plans",
                id_token="fresh-id-token",
                persona_id="strict",
                realism_level="standard",
                requester=requester,
            )

        rendered = "".join(traceback.format_exception(raised.exception))
        self.assertNotIn("fresh-id-token", rendered)
        self.assertNotIn("response-secret", rendered)


if __name__ == "__main__":
    unittest.main()
