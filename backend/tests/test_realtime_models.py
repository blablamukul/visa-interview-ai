from __future__ import annotations

from backend.app import models as _models  # noqa: F401
from backend.app.database import Base


def test_m1_realtime_schema_exposes_tenant_scoped_session_timeline() -> None:
    tables = Base.metadata.tables

    assert {
        "organizations",
        "users",
        "interview_sessions",
        "session_turns",
        "session_events",
    } <= set(tables)
    assert "org_id" in tables["users"].c
    assert "org_id" in tables["interview_sessions"].c
    assert "org_id" in tables["session_turns"].c
    assert "org_id" in tables["session_events"].c
    assert "payload_json" in tables["session_events"].c

    turn_columns = tables["session_turns"].c
    assert {
        "role",
        "transcript",
        "start_ms",
        "end_ms",
        "audio_track",
        "audio_byte_start",
        "audio_byte_end",
    } <= set(turn_columns.keys())

    session_columns = tables["interview_sessions"].c
    assert {
        "channel",
        "visa_type",
        "persona_id",
        "plan_id",
        "model_snapshot",
        "status",
        "started_at",
        "ended_at",
        "recording_manifest_uri",
        "recording_manifest",
        "transcript_status",
        "transcript_model",
        "canonical_transcript",
        "announced_verdict",
    } <= set(session_columns.keys())


def test_tenant_identity_is_part_of_every_user_owned_parent_reference() -> None:
    tables = Base.metadata.tables

    session_foreign_keys = tables["interview_sessions"].foreign_key_constraints
    assert any(
        {element.parent.name for element in constraint.elements} == {"user_id", "org_id"}
        and {element.column.table.name for element in constraint.elements} == {"users"}
        for constraint in session_foreign_keys
    )

    for table_name in ("session_turns", "session_events"):
        foreign_keys = tables[table_name].foreign_key_constraints
        assert any(
            {element.parent.name for element in constraint.elements} == {"session_id", "org_id"}
            and {element.column.table.name for element in constraint.elements}
            == {"interview_sessions"}
            for constraint in foreign_keys
        )
