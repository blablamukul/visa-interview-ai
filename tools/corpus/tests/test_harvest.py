from __future__ import annotations

import json
import tempfile
import unittest
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tools.corpus.arctic_shift import (
    ArcticShiftClient,
    ArcticShiftHarvester,
    ArcticShiftHTTPError,
)
from tools.corpus.filtering import (
    classify_primary_visa_scope,
    classify_text,
    normalize_post,
)
from tools.corpus.pii import (
    REDACTION,
    contains_direct_identifier,
    has_author_fields,
    redact_text,
    sanitize_record,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "harvest"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


class _SequencedClient:
    def __init__(
        self,
        pages: list[list[dict[str, Any]]] | None = None,
        *,
        boundary_pages: list[list[dict[str, Any]]] | None = None,
        comment_tree: list[dict[str, Any]] | None = None,
        comments_by_id: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.pages = deque(pages or [])
        self.boundary_pages = deque(boundary_pages or [])
        self.comment_tree = comment_tree or []
        self.comments_by_id = comments_by_id or {}
        self.search_calls: list[dict[str, Any]] = []
        self.comment_calls: list[str] = []
        self.comment_id_calls: list[list[str]] = []

    def search_posts(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.search_calls.append(dict(kwargs))
        if kwargs.get("limit") == "auto":
            if not self.boundary_pages:
                raise AssertionError("unexpected timestamp-boundary request")
            return self.boundary_pages.popleft()
        if not self.pages:
            raise AssertionError("unexpected post-search request")
        return self.pages.popleft()

    def comments_tree(self, post_id: str, *, limit: int = 25_000) -> list[dict[str, Any]]:
        del limit
        self.comment_calls.append(post_id)
        return self.comment_tree

    def comments_by_ids(self, comment_ids: list[str]) -> list[dict[str, Any]]:
        self.comment_id_calls.append(list(comment_ids))
        return [self.comments_by_id[value] for value in comment_ids if value in self.comments_by_id]


class ArcticShiftHarvestTests(unittest.TestCase):
    def test_month_window_paginates_deduplicates_and_resumes_without_refetch(self) -> None:
        first_page = _fixture("posts_page_1.json")["data"]
        second_page = _fixture("posts_page_2.json")["data"]
        with tempfile.TemporaryDirectory() as temporary:
            client = _SequencedClient(
                [first_page, second_page, []],
                boundary_pages=[[second_page[0]], [second_page[1]]],
            )
            harvester = ArcticShiftHarvester(client, cache_root=temporary, page_size=2)

            records = list(
                harvester.harvest_subreddit(
                    "f1visa",
                    start=datetime(2024, 1, 1, tzinfo=UTC),
                    end=datetime(2024, 2, 1, tzinfo=UTC),
                )
            )

            self.assertEqual([record["id"] for record in records], ["post_a", "post_b", "post_c"])
            base_calls = [call for call in client.search_calls if call["limit"] != "auto"]
            self.assertEqual(len(base_calls), 3)
            self.assertEqual(base_calls[1]["after"], 1704240000)
            self.assertFalse(any("author" in record for record in records))
            self.assertNotIn("applicant@example.com", records[0]["selftext"])
            self.assertFalse(contains_direct_identifier(records[0]["selftext"]))

            cache_file = Path(temporary) / "raw" / "posts" / "f1visa" / "2024-01.jsonl"
            self.assertEqual(len(cache_file.read_text(encoding="utf-8").splitlines()), 3)

            no_network = _SequencedClient([])
            resumed = ArcticShiftHarvester(no_network, cache_root=temporary, page_size=2)
            resumed_records = list(
                resumed.harvest_subreddit(
                    "f1visa",
                    start=datetime(2024, 1, 1, tzinfo=UTC),
                    end=datetime(2024, 2, 1, tzinfo=UTC),
                )
            )
            self.assertEqual(resumed_records, records)
            self.assertEqual(no_network.search_calls, [])

            with cache_file.open("a", encoding="utf-8") as output_file:
                output_file.write('{"id": "torn')
            recovered = ArcticShiftHarvester(
                _SequencedClient([]),
                cache_root=temporary,
                page_size=2,
            )
            self.assertEqual(
                list(
                    recovered.harvest_subreddit(
                        "f1visa",
                        start=datetime(2024, 1, 1, tzinfo=UTC),
                        end=datetime(2024, 2, 1, tzinfo=UTC),
                    )
                ),
                records,
            )
            self.assertTrue(cache_file.read_text(encoding="utf-8").endswith("\n"))

    def test_open_month_cache_performs_delta_refresh(self) -> None:
        initial = {
            "id": "old_post",
            "author": "old_author",
            "subreddit": "f1visa",
            "created_utc": 1704672000,
            "title": "F1 visa interview experience",
            "selftext": "Approved after three questions.",
            "permalink": "/r/f1visa/comments/old_post/example/",
        }
        newest = {
            **initial,
            "id": "new_post",
            "created_utc": 1704931200,
            "permalink": "/r/f1visa/comments/new_post/example/",
        }
        with tempfile.TemporaryDirectory() as temporary:
            first_client = _SequencedClient([[initial]])
            first = ArcticShiftHarvester(first_client, cache_root=temporary, page_size=2)
            first_records = list(
                first.harvest_subreddit(
                    "f1visa",
                    start=datetime(2024, 1, 1, tzinfo=UTC),
                    end=datetime(2024, 1, 20, tzinfo=UTC),
                )
            )
            self.assertEqual([record["id"] for record in first_records], ["old_post"])

            delta_client = _SequencedClient([[initial, newest], []], boundary_pages=[[newest]])
            delta = ArcticShiftHarvester(delta_client, cache_root=temporary, page_size=2)
            refreshed = list(
                delta.harvest_subreddit(
                    "f1visa",
                    start=datetime(2024, 1, 1, tzinfo=UTC),
                    end=datetime(2024, 1, 20, tzinfo=UTC),
                )
            )

            self.assertEqual(delta_client.search_calls[0]["after"], initial["created_utc"])
            self.assertEqual([record["id"] for record in refreshed], ["old_post", "new_post"])

    def test_month_cache_backfills_and_filters_requested_range_and_repairs_truncation(self) -> None:
        early = {
            "id": "early",
            "subreddit": "f1visa",
            "created_utc": 1704412800,
            "title": "F1 visa interview experience",
            "selftext": "Approved.",
        }
        late = {
            **early,
            "id": "late",
            "created_utc": 1705708800,
        }
        with tempfile.TemporaryDirectory() as temporary:
            first_client = _SequencedClient(
                [[early, late], []],
                boundary_pages=[[late]],
            )
            harvester = ArcticShiftHarvester(first_client, cache_root=temporary, page_size=2)

            partial_view = list(
                harvester.harvest_subreddit(
                    "f1visa",
                    start=datetime(2024, 1, 15, tzinfo=UTC),
                    end=datetime(2024, 2, 1, tzinfo=UTC),
                )
            )

            self.assertEqual([record["id"] for record in partial_view], ["late"])
            base_call = next(call for call in first_client.search_calls if call["limit"] != "auto")
            self.assertEqual(base_call["after"], 1704067199)

            cached = ArcticShiftHarvester(_SequencedClient([]), cache_root=temporary, page_size=2)
            full_view = list(
                cached.harvest_subreddit(
                    "f1visa",
                    start=datetime(2024, 1, 1, tzinfo=UTC),
                    end=datetime(2024, 2, 1, tzinfo=UTC),
                )
            )
            self.assertEqual([record["id"] for record in full_view], ["early", "late"])

            cache_file = Path(temporary) / "raw" / "posts" / "f1visa" / "2024-01.jsonl"
            cache_file.write_text(cache_file.read_text(encoding="utf-8").splitlines()[0] + "\n")
            repair_client = _SequencedClient(
                [[early, late], []],
                boundary_pages=[[late]],
            )
            repaired = ArcticShiftHarvester(
                repair_client,
                cache_root=temporary,
                page_size=2,
            )
            repaired_view = list(
                repaired.harvest_subreddit(
                    "f1visa",
                    start=datetime(2024, 1, 1, tzinfo=UTC),
                    end=datetime(2024, 2, 1, tzinfo=UTC),
                )
            )
            self.assertEqual([record["id"] for record in repaired_view], ["early", "late"])
            self.assertTrue(repair_client.search_calls)

    def test_timestamp_boundary_expansion_does_not_drop_same_second_posts(self) -> None:
        timestamp = 1704153600
        records = [
            {
                "id": f"post_{suffix}",
                "subreddit": "f1visa",
                "created_utc": timestamp,
                "title": "F1 visa interview experience",
                "selftext": "Approved.",
            }
            for suffix in ("a", "b", "c")
        ]
        with tempfile.TemporaryDirectory() as temporary:
            client = _SequencedClient(
                [records[:2], []],
                boundary_pages=[records],
            )
            harvester = ArcticShiftHarvester(client, cache_root=temporary, page_size=2)

            harvested = list(
                harvester.harvest_subreddit(
                    "f1visa",
                    start=datetime(2024, 1, 1, tzinfo=UTC),
                    end=datetime(2024, 2, 1, tzinfo=UTC),
                )
            )

            self.assertEqual([record["id"] for record in harvested], ["post_a", "post_b", "post_c"])

    def test_inclusive_cursor_repetition_advances_after_boundary_capture(self) -> None:
        timestamp = 1704153600
        records = [
            {
                "id": f"inclusive_{suffix}",
                "subreddit": "f1visa",
                "created_utc": timestamp,
                "title": "F1 visa interview experience",
                "selftext": "Approved.",
            }
            for suffix in ("a", "b", "c")
        ]
        with tempfile.TemporaryDirectory() as temporary:
            client = _SequencedClient(
                [records[:2], records[:2], []],
                boundary_pages=[records, records],
            )
            harvester = ArcticShiftHarvester(client, cache_root=temporary, page_size=2)

            harvested = list(
                harvester.harvest_subreddit(
                    "f1visa",
                    start=datetime(2024, 1, 1, tzinfo=UTC),
                    end=datetime(2024, 2, 1, tzinfo=UTC),
                )
            )

            self.assertEqual(
                [record["id"] for record in harvested],
                ["inclusive_a", "inclusive_b", "inclusive_c"],
            )
            base_calls = [call for call in client.search_calls if call["limit"] != "auto"]
            self.assertEqual(base_calls[-1]["after"], (timestamp * 1_000) + 1)
            self.assertEqual(
                base_calls[-1]["before"],
                int(datetime(2024, 2, 1, tzinfo=UTC).timestamp()) * 1_000,
            )

    def test_future_end_is_clamped_to_the_current_delta_boundary(self) -> None:
        current = datetime(2024, 1, 20, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as temporary:
            client = _SequencedClient([[]])
            harvester = ArcticShiftHarvester(
                client,
                cache_root=temporary,
                now=lambda: current,
            )

            self.assertEqual(
                list(
                    harvester.harvest_subreddit(
                        "f1visa",
                        start=datetime(2024, 1, 1, tzinfo=UTC),
                        end=datetime(2024, 2, 1, tzinfo=UTC),
                    )
                ),
                [],
            )
            self.assertEqual(client.search_calls[0]["before"], int(current.timestamp()))

    def test_comment_tree_is_fetched_only_for_selected_posts_and_cached(self) -> None:
        tree = _fixture("comment_tree.json")["data"]
        selected = {
            "id": "post_a",
            "subreddit": "f1visa",
            "num_comments": 3,
            "selected": True,
        }
        rejected = {
            "id": "post_noise",
            "subreddit": "f1visa",
            "num_comments": 5,
            "selected": False,
        }
        collapsed = {
            "id": "collapsed_comment",
            "author": "collapsed_author",
            "body": "Call +1 202 555 0199 or ask u/collapsed_author.",
            "score": 1,
            "created_utc": 1704153900,
            "parent_id": "t3_post_a",
        }
        with tempfile.TemporaryDirectory() as temporary:
            client = _SequencedClient(
                comment_tree=tree,
                comments_by_id={"collapsed_comment": collapsed},
            )
            harvester = ArcticShiftHarvester(client, cache_root=temporary)

            result = harvester.harvest_selected_comments([rejected, selected])

            self.assertEqual(client.comment_calls, ["post_a"])
            self.assertEqual(list(result), ["post_a"])
            self.assertEqual(
                [comment["id"] for comment in result["post_a"]],
                ["comment_a", "comment_b", "collapsed_comment"],
            )
            self.assertEqual(client.comment_id_calls, [["collapsed_comment"]])
            self.assertFalse(has_author_fields(result))
            self.assertTrue(
                all(not contains_direct_identifier(comment["body"]) for comment in result["post_a"])
            )

            cached = harvester.harvest_selected_comments([selected])
            self.assertEqual(cached, result)
            self.assertEqual(client.comment_calls, ["post_a"])

    def test_empty_comment_tree_is_a_valid_cached_result(self) -> None:
        post = {
            "id": "post_empty",
            "subreddit": "f1visa",
            "num_comments": 0,
            "selected": True,
        }
        with tempfile.TemporaryDirectory() as temporary:
            client = _SequencedClient(comment_tree=[])
            harvester = ArcticShiftHarvester(client, cache_root=temporary)

            self.assertEqual(harvester.harvest_selected_comments([post]), {"post_empty": []})
            self.assertEqual(harvester.harvest_selected_comments([post]), {"post_empty": []})
            self.assertEqual(client.comment_calls, ["post_empty"])

    def test_historical_comment_cache_is_periodically_rechecked(self) -> None:
        clock = [datetime(2026, 1, 1, tzinfo=UTC)]
        first_comment = {
            "kind": "t1",
            "data": {
                "id": "first",
                "body": "Initial analysis.",
                "score": 1,
                "created_utc": 1704153700,
                "parent_id": "t3_post_old",
                "replies": "",
            },
        }
        second_comment = {
            "kind": "t1",
            "data": {
                "id": "second",
                "body": "A later analysis.",
                "score": 2,
                "created_utc": 1704153800,
                "parent_id": "t3_post_old",
                "replies": "",
            },
        }
        post = {
            "id": "post_old",
            "subreddit": "f1visa",
            "num_comments": 1,
            "created_utc": 1704153600,
            "selected": True,
        }
        with tempfile.TemporaryDirectory() as temporary:
            client = _SequencedClient(comment_tree=[first_comment])
            harvester = ArcticShiftHarvester(
                client,
                cache_root=temporary,
                now=lambda: clock[0],
            )
            self.assertEqual(len(harvester.harvest_selected_comments([post])["post_old"]), 1)

            clock[0] = datetime(2026, 2, 2, tzinfo=UTC)
            client.comment_tree = [first_comment, second_comment]
            self.assertEqual(len(harvester.harvest_selected_comments([post])["post_old"]), 2)
            self.assertEqual(client.comment_calls, ["post_old", "post_old"])

    def test_client_retries_transient_errors_and_observes_request_cadence(self) -> None:
        attempts = 0
        clock = [0.0]
        sleeps: list[float] = []

        def requester(url: str, params: dict[str, str], timeout: float) -> dict[str, Any]:
            nonlocal attempts
            del url, params, timeout
            attempts += 1
            if attempts == 1:
                raise ArcticShiftHTTPError(503, "temporary")
            return {"data": []}

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            clock[0] += seconds

        client = ArcticShiftClient(
            requester=requester,
            minimum_interval_seconds=0.75,
            max_attempts=3,
            initial_backoff_seconds=1.0,
            sleep=sleep,
            monotonic=lambda: clock[0],
        )

        self.assertEqual(client.get("/example", {}), {"data": []})
        self.assertEqual(client.get("/example", {}), {"data": []})
        self.assertEqual(attempts, 3)
        self.assertGreaterEqual(sum(sleeps), 1.75)

    def test_client_does_not_retry_permanent_http_error(self) -> None:
        attempts = 0

        def requester(url: str, params: dict[str, str], timeout: float) -> dict[str, Any]:
            nonlocal attempts
            del url, params, timeout
            attempts += 1
            raise ArcticShiftHTTPError(400, "bad request")

        client = ArcticShiftClient(
            requester=requester,
            minimum_interval_seconds=0,
            sleep=lambda seconds: None,
        )
        with self.assertRaises(ArcticShiftHTTPError):
            client.get("/example", {})
        self.assertEqual(attempts, 1)

    def test_client_retries_observed_transient_422(self) -> None:
        attempts = 0

        def requester(url: str, params: dict[str, str], timeout: float) -> dict[str, Any]:
            nonlocal attempts
            del url, params, timeout
            attempts += 1
            if attempts == 1:
                raise ArcticShiftHTTPError(422, "transient cursor rejection")
            return {"data": []}

        client = ArcticShiftClient(
            requester=requester,
            minimum_interval_seconds=0,
            max_attempts=2,
            initial_backoff_seconds=0,
            sleep=lambda seconds: None,
        )

        self.assertEqual(client.get("/example", {}), {"data": []})
        self.assertEqual(attempts, 2)

    def test_client_retries_a_transient_success_response_with_invalid_schema(self) -> None:
        responses = deque([{"unexpected": []}, {"data": []}])
        sleeps: list[float] = []

        def requester(url: str, params: dict[str, str], timeout: float) -> dict[str, Any]:
            del url, params, timeout
            return responses.popleft()

        client = ArcticShiftClient(
            requester=requester,
            minimum_interval_seconds=0,
            max_attempts=2,
            initial_backoff_seconds=0.25,
            sleep=sleeps.append,
        )

        self.assertEqual(
            client.search_posts(subreddit="f1visa", after=0, before=1, limit=1),
            [],
        )
        self.assertEqual(sleeps, [0.25])


class RelevanceClassificationTests(unittest.TestCase):
    def test_each_supported_post_type_has_a_deterministic_classification(self) -> None:
        cases = (
            (
                "interview_experience",
                "F1 visa interview experience - approved",
                "VO: Why this university?\nMe: It matches my research.",
                "f1visa",
            ),
            (
                "tips",
                "F1 visa interview tips",
                "Advice on how to prepare and answer clearly.",
                "f1visa",
            ),
            (
                "question_compilation",
                "Common F1 visa interview questions",
                "Why the US? Who funds you? What course? Why return?",
                "f1visa",
            ),
            (
                "rejection_analysis",
                "Why was my F1 visa rejected under 214(b)?",
                "I was refused and want to understand what went wrong.",
                "visas",
            ),
            (
                "officer_ama",
                "Former US consular officer AMA",
                "Ask me anything about F1 student visa interviews.",
                "visas",
            ),
            (
                "discussion",
                "Should I mention my aunt?",
                "I have an F1 visa interview next week.",
                "f1visa",
            ),
        )
        for expected, title, body, subreddit in cases:
            with self.subTest(post_type=expected):
                first = classify_text(title, body, subreddit=subreddit)
                second = classify_text(title, body, subreddit=subreddit)
                self.assertEqual(first, second)
                self.assertTrue(first.selected)
                self.assertEqual(first.post_type, expected)
                self.assertGreaterEqual(first.relevance_score, 0)
                self.assertLessEqual(first.relevance_score, 1)

    def test_officer_ama_requires_expert_identity_and_f1_context(self) -> None:
        applicant = classify_text(
            "F1 visa interview experience",
            "The visa officer asked me about funding and then approved me.",
            subreddit="f1visa",
        )
        self.assertEqual(applicant.post_type, "interview_experience")

        canada = classify_text(
            "Canada study visa interview experience",
            "The visa officer asked about my college.",
            subreddit="visas",
        )
        self.assertFalse(canada.selected)

        tourist_ama = classify_text(
            "Former US consular officer AMA",
            "Ask me anything about B1/B2 tourist visas and F1 student visas.",
            subreddit="visas",
        )
        self.assertTrue(tourist_ama.selected)

    def test_broad_subreddits_require_explicit_f1_and_reject_other_primary_classes(self) -> None:
        generic_student = classify_text(
            "Student visa interview experience",
            "The officer asked about my university and approved me.",
            subreddit="visas",
        )
        self.assertFalse(generic_student.selected)

        h1b_with_f1_body = classify_text(
            "H1B visa interview experience",
            "I previously held an F1 visa. The officer asked about my employer.",
            subreddit="f1visa",
        )
        self.assertFalse(h1b_with_f1_body.selected)
        self.assertIn("non_f1_primary_title", h1b_with_f1_body.matched_signals)

        explicit_f1 = classify_text(
            "F1 interview experience",
            "The officer asked why I chose this university.",
            subreddit="visas",
        )
        self.assertTrue(explicit_f1.selected)

    def test_removed_or_empty_experience_body_is_not_selected(self) -> None:
        for body in ("", "[removed]", "[deleted]"):
            with self.subTest(body=body):
                result = classify_text(
                    "F1 visa interview experience - approved",
                    body,
                    subreddit="f1visa",
                )
                self.assertFalse(result.selected)
                self.assertIn("missing_experience_body", result.matched_signals)

    def test_operational_f1_post_is_not_selected_as_interview_evidence(self) -> None:
        result = classify_text(
            "OPT start date and unemployment days",
            "My EAD premium processing is delayed.",
            subreddit="f1visa",
        )
        self.assertFalse(result.selected)

        scheduling = classify_text(
            "F1 visa interview appointment slot portal error",
            "The scheduling page will not load.",
            subreddit="f1visa",
        )
        self.assertFalse(scheduling.selected)


class PiiScrubbingTests(unittest.TestCase):
    def test_redacts_reddit_users_email_phone_and_social_handles(self) -> None:
        source = (
            "Ask u/Helpful_User or /u/Other-User; reddit.com/user/ProfileName. "
            "Email person+visa@example.co.in, call +91 98765 43210, "
            "or DM @visa.helper and instagram.com/visa.helper."
        )

        scrubbed = redact_text(source)

        self.assertFalse(contains_direct_identifier(scrubbed))
        self.assertGreaterEqual(scrubbed.count(REDACTION), 5)
        self.assertIn("Ask", scrubbed)

    def test_does_not_treat_transcript_speaker_label_as_a_username(self) -> None:
        transcript = "User: I answered clearly. Officer: Why this university?"
        self.assertEqual(redact_text(transcript), transcript)

    def test_redacts_labeled_person_names_but_preserves_roles_and_institutions(self) -> None:
        transcript = (
            "Officer: What is your name?\n"
            "Applicant: My name is Aditi Rao.\n"
            "Name: Carlos Mendes\n"
            "University name: North Carolina State University\n"
            "Name: Arizona State University"
        )

        scrubbed = redact_text(transcript)

        self.assertTrue(contains_direct_identifier("My name is Aditi Rao."))
        self.assertTrue(contains_direct_identifier("Name: Carlos Mendes"))
        self.assertFalse(contains_direct_identifier("Name: Arizona State University"))
        self.assertEqual(
            scrubbed,
            "Officer: What is your name?\n"
            "Applicant: My name is [redacted].\n"
            "Name: [redacted]\n"
            "University name: North Carolina State University\n"
            "Name: Arizona State University",
        )
        self.assertFalse(contains_direct_identifier(scrubbed))

    def test_nested_author_fields_are_removed_without_mutating_source(self) -> None:
        source = {
            "id": "post_a",
            "author": "applicant_name",
            "author_flair_text": "Applicant",
            "body": "Contact helper@example.com",
            "replies": [{"link_author": "other_name", "body": "DM @helper"}],
        }

        scrubbed = sanitize_record(source)

        self.assertTrue(has_author_fields(source))
        self.assertFalse(has_author_fields(scrubbed))
        self.assertFalse(contains_direct_identifier(scrubbed["body"]))
        self.assertFalse(contains_direct_identifier(scrubbed["replies"][0]["body"]))

    def test_normalized_post_and_comments_never_include_author_identity(self) -> None:
        raw = _fixture("posts_page_1.json")["data"][0]
        comments = [
            node["data"] for node in _fixture("comment_tree.json")["data"] if node["kind"] == "t1"
        ]

        comments[0]["is_submitter"] = True
        normalized = normalize_post(raw, comments=comments)

        self.assertFalse(has_author_fields(normalized))
        serialized = json.dumps(normalized, default=str)
        self.assertNotIn("first_applicant", serialized)
        self.assertNotIn("diagnostic_helper", serialized)
        self.assertNotIn("example.com", serialized)
        self.assertTrue(normalized["top_comments"][0]["is_submitter"])

    def test_primary_visa_scope_rejects_non_f1_interviews_even_in_f1_subreddit(self) -> None:
        self.assertEqual(
            classify_primary_visa_scope(
                "H1B visa interview experience",
                "I previously held F1 status.",
                subreddit="f1visa",
            ),
            "other",
        )
        self.assertFalse(
            classify_text(
                "H1B visa interview experience",
                "The officer asked about my employer.",
                subreddit="f1visa",
            ).selected
        )
        self.assertEqual(
            classify_primary_visa_scope(
                "Where did my interview go wrong?",
                "The officer asked about my school.",
                subreddit="f1visa",
            ),
            "f1",
        )

    def test_normalization_requires_a_reddit_permalink_and_real_timestamp(self) -> None:
        raw = dict(_fixture("posts_page_1.json")["data"][0])
        raw.pop("permalink")
        raw["url"] = "https://example.com/copied-post"
        with self.assertRaisesRegex(ValueError, "Reddit permalink"):
            normalize_post(raw)

        raw["permalink"] = "/r/f1visa/comments/post_a/example/"
        raw["created_utc"] = None
        with self.assertRaisesRegex(ValueError, "created_utc"):
            normalize_post(raw)

    def test_redaction_preserves_quote_punctuation_and_currency_amounts(self) -> None:
        source = "Email alice@example.com, then compare INR 7800000000 with the sanction."
        scrubbed = redact_text(source)
        self.assertEqual(
            scrubbed,
            "Email [redacted], then compare INR 7800000000 with the sanction.",
        )
        self.assertFalse(contains_direct_identifier(scrubbed))

    def test_unicode_email_document_ids_and_camel_case_author_fields_are_scrubbed(self) -> None:
        source = {
            "authorFullname": "t2_private",
            "linkAuthor": "private_user",
            "body": (
                "Write to मुकुल@उदाहरण.भारत; SSN 123-45-6789; "
                "SEVIS N0123456789; passport number K1234567; "
                "DS-160 confirmation AA00BC12DE."
            ),
        }
        scrubbed = sanitize_record(source)
        self.assertFalse(has_author_fields(scrubbed))
        self.assertFalse(contains_direct_identifier(scrubbed["body"]))
        self.assertGreaterEqual(scrubbed["body"].count(REDACTION), 5)


if __name__ == "__main__":
    unittest.main()
