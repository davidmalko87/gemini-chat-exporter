# tests/test_verify.py — the corruption-detection regression suite.
# Author: David Malko

"""These tests are the heart of the project.

They assert that the verifier flags the exact failure that silently corrupted the
previous export (duplicate-stub bodies, contiguous run) and that a clean export
passes. If any of these regress, the safety net has a hole.
"""

from gemini_export.models import ROLE_MODEL, ROLE_USER, Conversation, Turn
from gemini_export.parsers import parse_legacy_txt
from gemini_export.verify import verify_conversations


def test_corrupted_export_is_flagged(fixtures_dir):
    convs = parse_legacy_txt(fixtures_dir / "corrupted_sample.txt")
    r = verify_conversations(convs)

    assert r.passed is False
    # 3 unique conversations + 1 repeated stub body = 4 distinct hashes.
    assert r.distinct_body_hashes == 4
    assert r.dominant_stub is not None
    assert r.dominant_stub.count == 5
    assert r.duplicate_ratio > 0.5
    # The stub run is conversations #4..#8 (5 in a row).
    assert r.contiguous_corruption is not None
    assert r.contiguous_corruption["start_index"] == 4
    assert r.contiguous_corruption["end_index"] == 8
    assert r.contiguous_corruption["length"] == 5
    assert any("fingerprint" in f for f in r.failures)


def test_corrupted_export_exit_nonzero_via_passed(fixtures_dir):
    convs = parse_legacy_txt(fixtures_dir / "corrupted_sample.txt")
    r = verify_conversations(convs)
    # cmd_verify returns 0 if passed else 1.
    assert (0 if r.passed else 1) == 1


def test_clean_export_passes(fixtures_dir):
    convs = parse_legacy_txt(fixtures_dir / "clean_sample.txt")
    r = verify_conversations(convs)

    assert r.passed is True
    assert r.distinct_body_hashes == 4
    assert r.empty_bodies == 1  # the image-only conversation
    assert any("no model text" in w for w in r.warnings)


def test_duplicate_ids_fail():
    convs = [
        Conversation("dup", "a", [Turn(ROLE_USER, "q1"), Turn(ROLE_MODEL, "a1")]),
        Conversation("dup", "b", [Turn(ROLE_USER, "q2"), Turn(ROLE_MODEL, "a2")]),
    ]
    r = verify_conversations(convs)
    assert r.passed is False
    assert "dup" in r.duplicate_ids


def test_expected_ids_missing_fails(fixtures_dir):
    convs = parse_legacy_txt(fixtures_dir / "clean_sample.txt")
    r = verify_conversations(
        convs, expected_ids=["bbbb000000000001", "zzzz999999999999"]
    )
    assert r.passed is False
    assert "zzzz999999999999" in r.missing_ids


def test_empty_export_fails():
    r = verify_conversations([])
    assert r.passed is False
    assert any("zero conversations" in f for f in r.failures)


def test_small_duplicate_under_threshold_warns_not_fails():
    # 100 unique + 1 dup pair would be ~2%, keep it clearly under the 2% default.
    convs = [
        Conversation(f"id{i}", "t", [Turn(ROLE_USER, f"q{i}"), Turn(ROLE_MODEL, f"a{i}")])
        for i in range(200)
    ]
    # Make exactly one extra duplicate of conversation 0 (well under 2%).
    convs.append(
        Conversation("idDUPBODY", "t", [Turn(ROLE_USER, "q0"), Turn(ROLE_MODEL, "a0")])
    )
    r = verify_conversations(convs, min_run=5)
    # Two conversations share a body, but ratio is < 2% -> warning, still passes.
    assert r.duplicated_conversation_count == 2
    assert r.passed is True
    assert any("duplicated body" in w for w in r.warnings)


def _chat(cid, prompt, reply, source="scraper", flags=()):
    turns = [Turn(ROLE_USER, prompt)]
    if reply is not None:
        turns.append(Turn(ROLE_MODEL, reply))
    return Conversation(cid, prompt, turns, source=source, flags=list(flags))


def _failed(cid, reason="timeout-unverified"):
    # Exactly what the userscript writes for a chat it could not capture.
    return Conversation(cid, "lost", [], source="scraper", flags=["failed", reason])


def test_chats_marked_failed_fail_the_export():
    convs = [_chat("g1", "q1", "a1"), _chat("g2", "q2", "a2"), _failed("f1"), _failed("f2")]
    r = verify_conversations(convs)
    assert r.passed is False
    assert r.failed_count == 2
    assert any("marked failed" in f and "f1, f2" in f for f in r.failures)
    # They are not described as image-only replies on top of that.
    assert not any("no model text" in w for w in r.warnings)


def test_needs_review_is_its_own_warning():
    convs = [_chat("g1", "q1", "a1"), _chat("slow", "q2", "a2", flags=["needs-review"])]
    r = verify_conversations(convs)
    assert r.passed is True
    assert r.needs_review_count == 1
    assert any("needs-review" in w and "slow" in w for w in r.warnings)


def test_prompt_only_takeout_chats_are_not_corruption():
    # Different chats that start with the same short prompt, and Takeout has no reply.
    prompts = ["Explain DNS", "continue", "thanks", "continue", "ok"] + ["continue"] * 5
    convs = [
        _chat(f"id{i}", prompt, None, source="takeout", flags=["no-response"])
        for i, prompt in enumerate(prompts)
    ]
    r = verify_conversations(convs)
    assert r.passed is True, r.failures
    assert r.prompt_only_count == 10
    assert r.duplicated_conversation_count == 0
    assert r.contiguous_corruption is None
    assert any("only your prompts" in w for w in r.warnings)
    assert not any("no model text" in w for w in r.warnings)


def test_takeout_chats_with_replies_are_still_compared():
    convs = [_chat(f"id{i}", "same", "same reply", source="takeout") for i in range(5)]
    r = verify_conversations(convs)
    assert r.passed is False
    assert r.duplicated_conversation_count == 5


def test_damaged_legacy_file_fails(fixtures_dir):
    convs = parse_legacy_txt(fixtures_dir / "clean_sample.txt")
    convs[1].flags.append("undecodable-text")
    convs[2].flags.append("broken-header")
    r = verify_conversations(convs)
    assert r.passed is False
    assert any("UTF-8" in f and convs[1].id in f for f in r.failures)
    assert any("header" in f and convs[2].id in f for f in r.failures)
