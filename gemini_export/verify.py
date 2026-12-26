# verify.py — The safety net: prove an export is not silently corrupt.
# Author: David Malko

"""Audit a list of conversations for the failure modes that broke the last run.

This module is the whole reason the project exists. The previous exporter
reported "zero errors" while silently re-saving one stale conversation body into
~280 slots. "Zero exceptions" is not "zero wrong content". The verifier asserts
*completeness and distinctness* instead of trusting that the scrape ran:

* **Duplicate bodies** — two different conversations with an identical non-empty
  body hash are the corruption fingerprint. The dominant duplicate is the stub.
* **Duplicate ratio** — if more than a small fraction of conversations share a
  body, the export FAILS (exit non-zero) so it is never trusted blindly.
* **Contiguous run** — a long stretch of consecutive conversations sharing one
  body is the exact shape of the stale-page bug ("from #190 onward").
* **Duplicate / missing ids**, and (optionally) completeness against an expected
  id set (e.g. the sidebar link list, or a Takeout export).
* **Flags set upstream** — a chat the scraper marked ``failed`` has no content, and
  the legacy parser flags damage to the file itself. Either one FAILS the export.

Empty / image-only bodies are reported as warnings, not failures: a model reply
that is only an image legitimately has no text and must not be mistaken for corruption.
Takeout chats without a reply are only counted: two chats that both consist of the
prompt "continue" are normal there, not a stale page.

All console output is ASCII-only so it is safe on a Windows code page.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field

from .models import Conversation


@dataclass
class DuplicateGroup:
    """A set of conversations that share one identical, non-empty body."""

    body_hash: str  # first 16 hex chars, enough to identify
    count: int
    sample_title: str
    sample_excerpt: str
    conversation_ids: list[str] = field(default_factory=list)


@dataclass
class VerifyReport:
    """Structured result of an audit. Serializable to JSON."""

    total: int
    unique_ids: int
    duplicate_ids: list[str]
    unique_titles: int
    nonempty_bodies: int
    empty_bodies: int
    distinct_body_hashes: int
    duplicated_conversation_count: int
    duplicate_ratio: float
    duplicate_groups: list[DuplicateGroup]
    dominant_stub: DuplicateGroup | None
    contiguous_corruption: dict | None
    missing_ids: list[str]
    failed_count: int  # marked "failed" by the scraper: no content was captured
    needs_review_count: int  # saved by the scraper with a doubt whether the text is right
    prompt_only_count: int  # Takeout chats without a reply, not compared with each other
    failures: list[str]
    warnings: list[str]
    passed: bool

    def to_dict(self) -> dict:
        return asdict(self)


def _is_prompt_only(conv: Conversation) -> bool:
    """True for a Takeout conversation that came without any model reply."""
    return conv.source == "takeout" and conv.is_body_empty()


def _is_comparable(conv: Conversation) -> bool:
    """True when an identical body in another conversation would mean corruption."""
    return bool(conv.body_text().strip()) and not _is_prompt_only(conv)


def _examples(ids: list[str]) -> str:
    """The first few ids for a message: enough to find the conversations."""
    return f"(e.g. {', '.join(ids[:3])})"


def _longest_same_body_run(convs: list[Conversation], min_run: int) -> dict | None:
    """Find the longest run of consecutive conversations sharing one body hash."""
    best: dict | None = None
    i, n = 0, len(convs)
    while i < n:
        if not _is_comparable(convs[i]):
            i += 1
            continue
        h = convs[i].body_hash()
        j = i
        while (
            j + 1 < n
            and _is_comparable(convs[j + 1])
            and convs[j + 1].body_hash() == h
        ):
            j += 1
        run_len = j - i + 1
        if run_len >= min_run and (best is None or run_len > best["length"]):
            best = {
                "start_index": i + 1,  # 1-based, matches export numbering
                "end_index": j + 1,
                "length": run_len,
                "body_hash": h[:16],
                "sample_title": convs[i].title,
            }
        i = j + 1
    return best


def verify_conversations(
    convs: list[Conversation],
    *,
    dup_ratio_fail: float = 0.02,
    min_run: int = 5,
    expected_ids: Iterable[str] | None = None,
) -> VerifyReport:
    """Audit conversations and return a :class:`VerifyReport`.

    Args:
        convs: conversations in export order (order matters for run detection).
        dup_ratio_fail: fail if the duplicated-body fraction exceeds this.
        min_run: minimum consecutive same-body run length to flag.
        expected_ids: if given, any id in this set missing from `convs` is a failure.
    """
    total = len(convs)
    ids = [c.id for c in convs]
    id_counts = Counter(ids)
    duplicate_ids = sorted(i for i, n in id_counts.items() if n > 1)
    unique_titles = len({c.title for c in convs})

    def flagged(flag: str) -> list[str]:
        """Ids of the conversations that carry a flag from the scraper or a parser."""
        return [c.id for c in convs if flag in c.flags]

    failed_ids = flagged("failed")
    needs_review_ids = flagged("needs-review")
    undecodable_ids = flagged("undecodable-text")
    broken_header_ids = flagged("broken-header")

    by_hash: dict[str, list[Conversation]] = defaultdict(list)
    model_empty = 0  # conversations whose model reply is empty, for whatever reason
    prompt_only = 0  # ... because Takeout did not include one
    image_only = 0  # ... although the chat was captured (image-only reply)
    for c in convs:
        if c.is_body_empty():
            model_empty += 1
            if _is_prompt_only(c):
                prompt_only += 1
            elif "failed" not in c.flags:
                image_only += 1
        if _is_comparable(c):
            by_hash[c.body_hash()].append(c)
    nonempty = total - model_empty

    groups: list[DuplicateGroup] = []
    for h, members in by_hash.items():
        if len(members) > 1:
            sample = members[0]
            excerpt = " ".join(sample.body_text().split())[:160]
            groups.append(
                DuplicateGroup(
                    body_hash=h[:16],
                    count=len(members),
                    sample_title=sample.title,
                    sample_excerpt=excerpt,
                    conversation_ids=[m.id for m in members][:50],
                )
            )
    groups.sort(key=lambda g: -g.count)
    duplicated_count = sum(g.count for g in groups)
    dup_ratio = duplicated_count / total if total else 0.0
    dominant = groups[0] if groups else None
    contiguous = _longest_same_body_run(convs, min_run)

    missing_ids: list[str] = []
    if expected_ids is not None:
        missing_ids = sorted(set(expected_ids) - set(ids))

    failures: list[str] = []
    warnings: list[str] = []

    if total == 0:
        failures.append("export contains zero conversations")
    if duplicate_ids:
        failures.append(
            f"{len(duplicate_ids)} conversation id(s) appear more than once "
            f"{_examples(duplicate_ids)}"
        )
    if failed_ids:
        failures.append(
            f"{len(failed_ids)} conversation(s) were marked failed by the scraper and have "
            f"no content {_examples(failed_ids)} - capture them again"
        )
    if undecodable_ids:
        failures.append(
            f"{len(undecodable_ids)} conversation(s) contain bytes that are not UTF-8 text "
            f"{_examples(undecodable_ids)} - the file is damaged or in another encoding"
        )
    if broken_header_ids:
        failures.append(
            f"{len(broken_header_ids)} conversation(s) are next to a damaged header "
            f"{_examples(broken_header_ids)} - the file was cut off or edited there, and "
            "the text of at least one other conversation was merged into them or lost"
        )
    if dup_ratio > dup_ratio_fail:
        failures.append(
            f"{duplicated_count}/{total} conversations ({dup_ratio:.1%}) share a body "
            f"with another conversation - exceeds the {dup_ratio_fail:.1%} threshold. "
            f"This is the duplicate-stub scraper-corruption fingerprint."
        )
    elif groups:
        warnings.append(
            f"{duplicated_count} conversation(s) share a duplicated body "
            f"(under the {dup_ratio_fail:.1%} threshold, but inspect them)"
        )
    if contiguous:
        failures.append(
            f"contiguous duplicate run: conversations #{contiguous['start_index']}"
            f"-#{contiguous['end_index']} ({contiguous['length']} in a row) all share "
            f"one body (\"{contiguous['sample_title']}\") - classic stale-page corruption"
        )
    if missing_ids:
        failures.append(
            f"{len(missing_ids)} expected conversation id(s) are missing from the export"
        )
    if needs_review_ids:
        warnings.append(
            f"{len(needs_review_ids)} conversation(s) have the flag needs-review "
            f"{_examples(needs_review_ids)}: the page was still changing, or it started like "
            "the chat before - compare them with the original chats"
        )
    if image_only:
        warnings.append(
            f"{image_only} conversation(s) have no model text "
            "(image-only replies or empties)"
        )
    if prompt_only:
        warnings.append(
            f"{prompt_only} Takeout conversation(s) hold only your prompts, no reply "
            "(not checked for duplicates)"
        )

    return VerifyReport(
        total=total,
        unique_ids=len(set(ids)),
        duplicate_ids=duplicate_ids,
        unique_titles=unique_titles,
        nonempty_bodies=nonempty,
        empty_bodies=model_empty,
        distinct_body_hashes=len(by_hash),
        duplicated_conversation_count=duplicated_count,
        duplicate_ratio=round(dup_ratio, 4),
        duplicate_groups=groups,
        dominant_stub=dominant,
        contiguous_corruption=contiguous,
        missing_ids=missing_ids,
        failed_count=len(failed_ids),
        needs_review_count=len(needs_review_ids),
        prompt_only_count=prompt_only,
        failures=failures,
        warnings=warnings,
        passed=not failures,
    )


def format_report(report: VerifyReport) -> str:
    """Render an ASCII-only, human-readable audit report."""
    lines: list[str] = []
    add = lines.append
    add("=" * 60)
    add("  Gemini export verification report")
    add("=" * 60)
    add(f"  Conversations          : {report.total}")
    add(f"  Unique ids             : {report.unique_ids}")
    add(f"  Unique titles          : {report.unique_titles}")
    add(f"  Distinct body hashes   : {report.distinct_body_hashes}")
    add(f"  Non-empty / empty body : {report.nonempty_bodies} / {report.empty_bodies}")
    add(f"  Duplicated bodies      : {report.duplicated_conversation_count} "
        f"({report.duplicate_ratio:.1%})")
    if report.dominant_stub:
        d = report.dominant_stub
        add("")
        add(f"  Dominant duplicate stub appears {d.count}x:")
        add(f"    title  : {d.sample_title}")
        add(f"    excerpt: {d.sample_excerpt[:100]}")
    if report.contiguous_corruption:
        c = report.contiguous_corruption
        add(f"  Contiguous run: #{c['start_index']}-#{c['end_index']} "
            f"({c['length']} share one body)")
    add("-" * 60)
    for w in report.warnings:
        add(f"  [!]  {w}")
    for f in report.failures:
        add(f"  [FAIL] {f}")
    add("-" * 60)
    add(f"  RESULT: {'PASS' if report.passed else 'FAIL'}")
    add("=" * 60)
    return "\n".join(lines)
