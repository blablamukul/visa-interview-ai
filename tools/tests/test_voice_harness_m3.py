from __future__ import annotations

import unittest

from tools.voice_harness.existing_reservation import (
    BEARER_ENV,
    PLAN_ID_ENV,
    SESSION_ID_ENV,
    WS_URL_ENV,
    _failure_metadata,
    reservation_from_environment,
    run_existing_reservation,
)


class ExistingReservationTests(unittest.IsolatedAsyncioTestCase):
    def test_failure_metadata_contains_only_type_and_source_location(self) -> None:
        try:
            raise RuntimeError("sensitive detail")
        except RuntimeError as exc:
            metadata = _failure_metadata(exc)

        self.assertEqual(metadata["error_type"], "RuntimeError")
        self.assertRegex(metadata["error_location"], r"test_voice_harness_m3\.py:\d+")
        self.assertNotIn("sensitive", str(metadata))

    def environment(self) -> dict[str, str]:
        return {
            BEARER_ENV: "in-memory-bearer",
            PLAN_ID_ENV: "plan_0123456789abcdef01234567",
            SESSION_ID_ENV: "session_m3_01",
            WS_URL_ENV: "wss://example.test/ws/browser",
            "DATABASE_URL": "postgresql+asyncpg://example.invalid/db",
        }

    async def test_runs_exact_ui_reservation_and_requires_completed_persistence(self) -> None:
        observed: dict[str, object] = {}

        async def runner(args, *, environment, token, reservation):
            observed.update(
                args=args,
                environment=environment,
                token=token,
                reservation=reservation,
            )
            return {
                "plan_id": reservation.plan_id,
                "session_id": reservation.session_id,
                "persisted_session_status": "completed",
                "event_count": 12,
                "plan_question_semantic_tokens": ["finance"],
                "spoken_question_semantic_tokens": ["loan"],
            }

        result = await run_existing_reservation(environment=self.environment(), runner=runner)

        self.assertTrue(result["ui_reservation_verified"])
        self.assertNotIn("token", result)
        self.assertNotIn("plan_question_semantic_tokens", result)
        self.assertNotIn("spoken_question_semantic_tokens", result)
        self.assertEqual(observed["token"], "in-memory-bearer")
        self.assertEqual(observed["reservation"].session_id, "session_m3_01")
        self.assertEqual(observed["args"].scenario, "case-plan")
        self.assertEqual(observed["args"].case_profile, "arjun")

    async def test_refuses_partial_or_mismatched_voice_results(self) -> None:
        async def partial(args, *, environment, token, reservation):
            del args, environment, token
            return {
                "plan_id": reservation.plan_id,
                "session_id": reservation.session_id,
                "persisted_session_status": "partial",
            }

        with self.assertRaisesRegex(AssertionError, "did not persist as completed"):
            await run_existing_reservation(environment=self.environment(), runner=partial)

    def test_reservation_validation_is_narrow(self) -> None:
        environment = self.environment()
        self.assertEqual(
            reservation_from_environment(environment).plan_id,
            "plan_0123456789abcdef01234567",
        )
        environment[PLAN_ID_ENV] = "../../other-plan"
        with self.assertRaisesRegex(RuntimeError, "plan ID is invalid"):
            reservation_from_environment(environment)

    async def test_bearer_and_database_are_mandatory_but_never_cli_inputs(self) -> None:
        for missing in (BEARER_ENV, "DATABASE_URL"):
            environment = self.environment()
            environment.pop(missing)
            with self.assertRaises(RuntimeError):
                await run_existing_reservation(environment=environment)


if __name__ == "__main__":
    unittest.main()
