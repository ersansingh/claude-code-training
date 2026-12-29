"""Golden tests of both hashes (T-208).

Every literal below is part of the format. If one changes, stored approvals can no longer be checked:
do not update a literal, add a new format tag instead.
"""

import hashlib
import json
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from discharge_summary_service.domain.hashing import (
    CONTENT_FORMAT,
    RECORD_FORMAT,
    KeyedHash,
    content_hash,
    hash_body,
    record_hash,
    same_body,
)
from discharge_summary_service.domain.models import (
    ApprovalRecord,
    ApprovalView,
    ChangeKind,
    FlagDecision,
    Origin,
    RemovalReason,
    Section,
    SectionKey,
    SourceChange,
    Statement,
    SummaryText,
)

pytestmark = pytest.mark.covers("T-208", "SC-17")

COURSE = Statement("stm_000000000001", "Invented course \u2013 no fever.", Origin.MODEL, ("S2", "S1"))
ADDED = Statement("stm_000000000002", "Walked on day 2.", Origin.CLINICIAN, ())
ALLERGY = Statement("stm_000000000003", "Not documented", Origin.SERVICE, ())
SECTIONS = (
    Section(SectionKey.HOSPITAL_COURSE, "Hospital course", (COURSE, ADDED)),
    Section(SectionKey.ALLERGIES, "Allergies", (ALLERGY,)),
)
NOTICE = "Some records were not included."
TEXT = SummaryText(SECTIONS, (NOTICE,))
CONTENT = ("SYN-P1", "SYN-E1", 2, TEXT)


def _course(**changes):
    return replace(TEXT, sections=(replace(SECTIONS[0], statements=(replace(COURSE, **changes), ADDED)), SECTIONS[1]))


CONTENT_CASES = {
    "patient": ("SYN-P2", *CONTENT[1:]),
    "encounter": ("SYN-P1", "SYN-E2", 2, TEXT),
    "version": ("SYN-P1", "SYN-E1", 3, TEXT),
    "section key": (
        *CONTENT[:3],
        replace(TEXT, sections=(replace(SECTIONS[0], key=SectionKey.DIAGNOSES), SECTIONS[1])),
    ),
    "section title": (*CONTENT[:3], replace(TEXT, sections=(replace(SECTIONS[0], title="Course"), SECTIONS[1]))),
    "section left out": (*CONTENT[:3], replace(TEXT, sections=SECTIONS[:1])),
    "statement ID": (*CONTENT[:3], _course(statement_id="stm_000000000009")),
    "statement text": (*CONTENT[:3], _course(text="Invented course - no fever.")),
    "statement origin": (*CONTENT[:3], _course(origin=Origin.CLINICIAN)),
    "statement sources": (*CONTENT[:3], _course(source_refs=("S1",))),
    "statement left out": (
        *CONTENT[:3],
        replace(TEXT, sections=(replace(SECTIONS[0], statements=(COURSE,)), SECTIONS[1])),
    ),
    "statement order": (
        *CONTENT[:3],
        replace(TEXT, sections=(replace(SECTIONS[0], statements=(ADDED, COURSE)), SECTIONS[1])),
    ),
    "notice text": (*CONTENT[:3], replace(TEXT, notices=(NOTICE + " ",))),
    "notice left out": (*CONTENT[:3], replace(TEXT, notices=())),
}
CONTENT_GOLDEN = {
    "base": "sha256:69347152d9694ce461bb4b6881178a6838a64945b490e3f219d891dcaade1674",
    "patient": "sha256:ea7d91009ebf2370c1c9f9df891fe18fe583ac4c78f0b161dc0baef50824901b",
    "encounter": "sha256:a8fe6a926de78b423fb9797c343a5bc30c17b782c44b866da2cbb15c6b3e2445",
    "version": "sha256:10a7b838ec54c9ef1959bffd933ee2cf7b54d074ed84bde9be2deba0d2b713c9",
    "section key": "sha256:f13b1cda87cc3c3bd34be58cd64c1ef74de6cbe97242a9dbb6d4217679828622",
    "section title": "sha256:ac3017442570a76711e46e07d4857f9b2f9e3c2aeb0a7757eec82659388f6136",
    "section left out": "sha256:3c163985946f48fc94bed711cb4033ecb6bd80f3c68537f28a4b63e7ba44bda2",
    "statement ID": "sha256:bcce49106f83ad48c702bdb6284b2f22794c64baa4a2058cb555ca94fb1a86f6",
    "statement text": "sha256:3ebda6a6ad4e587ba55ee24bf9a35a1e5301585720a41668c775ad965652af98",
    "statement origin": "sha256:3cd4cd3baa75d5c7d1a117891a6668238f651d961a14b3821c55005aac7cc145",
    "statement sources": "sha256:9098495d60ff62e58fa5f7d40e6137a58586a0e10a563abbd271afe6f7fb05cc",
    "statement left out": "sha256:ff64439faa122b0e80e7ed2ba9c39bb931ac3e82102dca1255e8137f131f1394",
    "statement order": "sha256:2c75403f2a8608f0c41a6245f7c4ee355b873fe809ab24bd5f99fb751ef858fe",
    "notice text": "sha256:8ef4b08f91126c55182308b432856ac57b3122ae053a2b29d3992b99c4950417",
    "notice left out": "sha256:43aeda35dc1591fb0d4b2689a7143293ea50720d2e83eba3f7b5e86a329dc63c",
}

AT = datetime(2027, 1, 5, 14, 30, 0, 123456, tzinfo=UTC)
FLAG = FlagDecision("flg_000000000001", "differs_from_source", "dose", "confirmed")
OTHER_FLAG = FlagDecision("flg_000000000002", "not_in_source", "allergy", "confirmed")
CHANGE = SourceChange(ChangeKind.CHANGED, "SYN-R1", "result")
REMOVED = SourceChange(ChangeKind.REMOVED, "SYN-R2", "order", RemovalReason.ENTERED_IN_ERROR)
PROTECTED = SourceChange(ChangeKind.PROTECTED_ADDED, "SYN-R3", "progress_note")
UNUSED_MISSING = SourceChange(ChangeKind.UNUSED_RECORD_MISSING, "SYN-R3", "progress_note")
RECORD = ApprovalRecord(
    job_id="job_1",
    encounter_id="SYN-E1",
    filing_key="fil_1",
    version=2,
    content_hash="sha256:aa",
    approver_id="clinician-1",
    approved_at=AT,
    signed_in_at=AT - timedelta(hours=1),
    sign_in_method="pwd",
    token_id="token-1",
    flags=(FLAG, OTHER_FLAG),
    changes=(CHANGE, REMOVED),
    random_value=bytes(range(32)),
)
RECORD_CASES = {
    "job_id": {"job_id": "job_2"},
    "encounter_id": {"encounter_id": "SYN-E2"},
    "filing_key": {"filing_key": "fil_2"},
    "version": {"version": 3},
    "content_hash": {"content_hash": "sha256:ab"},
    "approver_id": {"approver_id": "clinician-2"},
    "approved_at": {"approved_at": AT + timedelta(microseconds=1)},
    "signed_in_at": {"signed_in_at": AT},
    "signed_in_at not sent": {"signed_in_at": None},
    "sign_in_method": {"sign_in_method": "mfa"},
    "sign_in_method not sent": {"sign_in_method": None},
    "token_id": {"token_id": "token-2"},
    "token_id not sent": {"token_id": None},
    "flags: ID": {"flags": (replace(FLAG, flag_id="flg_000000000009"), OTHER_FLAG)},
    "flags: kind": {"flags": (replace(FLAG, kind="unsupported"), OTHER_FLAG)},
    "flags: subject": {"flags": (replace(FLAG, subject="medication"), OTHER_FLAG)},
    "flags: decision": {"flags": (replace(FLAG, decision="other"), OTHER_FLAG)},
    "flags: one left out": {"flags": (FLAG,)},
    "changes: kind": {"changes": (replace(CHANGE, kind=ChangeKind.ADDED), REMOVED)},
    "changes: record": {"changes": (replace(CHANGE, record_id="SYN-R9"), REMOVED)},
    "changes: category": {"changes": (replace(CHANGE, category="order"), REMOVED)},
    "changes: removal reason": {"changes": (CHANGE, replace(REMOVED, kind=ChangeKind.CHANGED, removal_reason=None))},
    "changes: protected one added": {"changes": (CHANGE, REMOVED, PROTECTED)},
    "changes: unused record missing": {"changes": (CHANGE, REMOVED, UNUSED_MISSING)},
    "changes: one left out": {"changes": (CHANGE,)},
    "random_value": {"random_value": bytes(range(1, 33))},
}
RECORD_GOLDEN = {
    "base": "sha256:d853a6506be9d01054d04ca7ce16c3df8364249054328811701f361ffb31793d",
    "job_id": "sha256:769e21da76a27b49189c0774a0662b570501d32901ef2d447e2e629a2655890a",
    "encounter_id": "sha256:5297543def675bdbad4bf3e7429c07df53a1c860c01f7b1bb441d0c9b528b850",
    "filing_key": "sha256:8772cc94f7c86b616d23a2b56692bb1908cadf4990c493a7fcb4672213393b56",
    "version": "sha256:2769aeeb849323b3f1d13eea9009aa535d31f31fd449060435933a262ba3f88b",
    "content_hash": "sha256:8ddd4cabca4d5d951987b8520ae47471a07e96da5f1e3b18440590c9ed541e34",
    "approver_id": "sha256:ba34e6760ebe5ac7be26516aba907f09b02e30e043245c3fb4fcb9658c505227",
    "approved_at": "sha256:1db7de0b3f97c16ca61085aa3295bfd6e2348c24c62b2f74f20cf5bbfd443b54",
    "signed_in_at": "sha256:6629a851e76382524e1d57768baec2b5efe15d344faa2c03c04ebb6486a4fa56",
    "signed_in_at not sent": "sha256:bfa70b220e03b82d3954b9fc78d12b23cd3be634d35b48b95a46e619e71b7e41",
    "sign_in_method": "sha256:6414bc37e810755e3d022fb84fe4292d7288b9ed08b7fb41848c87779e307564",
    "sign_in_method not sent": "sha256:de66c95d493bf41ed22f93dbdd19199e85c748fb24e8319fcdc1038d8cfc77b2",
    "token_id": "sha256:2039bd2de6a8e3248d6691d16120b0de799c70f64938d6f14a4f26f1cea16d15",
    "token_id not sent": "sha256:ebadd0081c7887fe6e7afd563f1a04f8693edfc167cb0209253e073ceaa5a70f",
    "flags: ID": "sha256:c585019b127fee53960dbef97357113d4e47124098acb5057a4998254aac20c6",
    "flags: kind": "sha256:32a5c631a23c947a02220617ad6f32f9ba1c2322c2f031c0dca0329975c751f8",
    "flags: subject": "sha256:29e349f428fc2c402a9514db4f6944080fb6afffed089a8beaf460fa620c2760",
    "flags: decision": "sha256:cea450644a1b5cd2602ed9a0c8b2af914bf48f506049028eb0b9e8add8889145",
    "flags: one left out": "sha256:3d435ffd065de76a0b53a19366d911351b04b9cebde9d28e59915a80d2afd24e",
    "changes: kind": "sha256:44778e5ebef4161916a763979174897534a5a0e0c596d50fa2aba9301b012184",
    "changes: record": "sha256:7d14ba37c04682f8ff356f878441b797d9b2aade6b5c01e428a7f5b2396d6c7d",
    "changes: category": "sha256:cd82c7f2bf02f8219acd2d872bda3ce69074a2c7c75d035275d6e831fc309b35",
    "changes: removal reason": "sha256:ca409cd093946a0fc55a9aa08f4c155d97dfe17bbf65adbc471605cc8673108b",
    "changes: protected one added": "sha256:7db33dc783dd9b9b1d3383ccaa6f9ccf688f148ac5051f1d6fa52d89d6f3f484",
    "changes: unused record missing": "sha256:32ec2015f5077953f653edc01cf7fc409de0e5b3f35829986511df2d132a6d26",
    "changes: one left out": "sha256:509263ed7010a199803a7aa968d551d1e7d49ff575ab726b41705eeebebed301",
    "random_value": "sha256:51aa05272bdc0c02b5fee203880bf0dcef3a8cf2fba3591841bba13004aab332",
}


@pytest.mark.parametrize("field", CONTENT_CASES)
def test_a_change_to_one_field_of_the_text_changes_the_content_hash(field):
    changed = content_hash(*CONTENT_CASES[field])
    assert changed == CONTENT_GOLDEN[field] != CONTENT_GOLDEN["base"]


@pytest.mark.parametrize("field", RECORD_CASES)
def test_a_change_to_one_field_of_the_approval_changes_the_record_hash(field):
    changed = record_hash(replace(RECORD, **RECORD_CASES[field]))
    assert changed == RECORD_GOLDEN[field] != RECORD_GOLDEN["base"]


def test_every_field_of_the_approval_record_has_a_golden_test():
    assert {f.name for f in fields(ApprovalRecord)} == {name.split(":")[0].split(" ")[0] for name in RECORD_CASES}
    assert len(set(CONTENT_GOLDEN.values())) == len(CONTENT_CASES) + 1 == len(CONTENT_GOLDEN)
    assert len(set(RECORD_GOLDEN.values())) == len(RECORD_CASES) + 1 == len(RECORD_GOLDEN)


def test_the_content_hash_is_sha256_over_this_exact_text():
    text = (
        '{"encounter":"SYN-E1","format":"ds-content/1","notices":["Some records were not included."],'
        '"patient":"SYN-P1","sections":{"allergies":{"statements":[{"id":"stm_000000000003","origin":"service",'
        '"sources":[],"text":"Not documented"}],"title":"Allergies"},"hospital_course":{"statements":['
        '{"id":"stm_000000000001","origin":"model","sources":["S1","S2"],"text":"Invented course \u2013 no fever."},'
        '{"id":"stm_000000000002","origin":"clinician","sources":[],"text":"Walked on day 2."}],'
        '"title":"Hospital course"}},"version":2}'
    )
    assert content_hash(*CONTENT) == f"sha256:{hashlib.sha256(text.encode()).hexdigest()}" == CONTENT_GOLDEN["base"]


def test_the_record_hash_is_sha256_over_this_exact_text():
    text = json.dumps(
        {
            "approved_at": "2027-01-05T14:30:00.123456Z",
            "approver": "clinician-1",
            "changes": [
                {"category": "order", "kind": "removed", "record": "SYN-R2", "removal_reason": "entered in error"},
                {"category": "result", "kind": "changed", "record": "SYN-R1", "removal_reason": None},
            ],
            "content_hash": "sha256:aa",
            "encounter": "SYN-E1",
            "filing_key": "fil_1",
            "flags": [
                {"decision": "confirmed", "id": "flg_000000000001", "kind": "differs_from_source", "subject": "dose"},
                {"decision": "confirmed", "id": "flg_000000000002", "kind": "not_in_source", "subject": "allergy"},
            ],
            "format": "ds-approval/1",
            "job": "job_1",
            "random": "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f",
            "sign_in_method": "pwd",
            "signed_in_at": "2027-01-05T13:30:00.123456Z",
            "token_id": "token-1",
            "version": 2,
        },
        separators=(",", ":"),
    )
    assert record_hash(RECORD) == f"sha256:{hashlib.sha256(text.encode()).hexdigest()}" == RECORD_GOLDEN["base"]


def test_the_format_tag_is_inside_the_hashed_text(monkeypatch):
    module = "discharge_summary_service.domain.hashing"
    assert (CONTENT_FORMAT, RECORD_FORMAT) == ("ds-content/1", "ds-approval/1")
    monkeypatch.setattr(f"{module}.CONTENT_FORMAT", "ds-content/2")
    monkeypatch.setattr(f"{module}.RECORD_FORMAT", "ds-approval/2")
    assert content_hash(*CONTENT) != CONTENT_GOLDEN["base"]
    assert record_hash(RECORD) != RECORD_GOLDEN["base"]


def test_the_order_of_lists_does_not_matter():
    course = replace(COURSE, source_refs=("S1", "S2"))
    reordered = SummaryText((SECTIONS[1], replace(SECTIONS[0], statements=(course, ADDED))), (NOTICE,))
    assert content_hash("SYN-P1", "SYN-E1", 2, reordered) == CONTENT_GOLDEN["base"]
    assert record_hash(replace(RECORD, flags=(OTHER_FLAG, FLAG), changes=(REMOVED, CHANGE))) == RECORD_GOLDEN["base"]


def test_the_time_zone_does_not_matter():
    zone = timezone(timedelta(hours=-5))
    moved = replace(RECORD, approved_at=AT.astimezone(zone), signed_in_at=RECORD.signed_in_at.astimezone(zone))
    assert record_hash(moved) == RECORD_GOLDEN["base"]


def test_unicode_is_kept_as_entered_and_broken_text_is_refused_without_quoting_it():
    composed, decomposed = _course(text="caf\u00e9"), _course(text="cafe\u0301")
    assert content_hash(*CONTENT[:3], composed) != content_hash(*CONTENT[:3], decomposed)
    with pytest.raises(ValueError, match=r"^the text is not valid Unicode$"):
        content_hash(*CONTENT[:3], _course(text="\ud800"))


def test_no_changes_and_only_protected_changes_differ_in_store_but_not_in_the_reply():
    none, protected = replace(RECORD, changes=()), replace(RECORD, changes=(PROTECTED,))
    assert none != protected and record_hash(none) != record_hash(protected)
    assert ApprovalView.of(none) == ApprovalView.of(protected)
    assert ApprovalView.of(none).changes is None
    assert ApprovalView.of(replace(RECORD, changes=(CHANGE, PROTECTED))).changes == (CHANGE,)


def test_an_unused_missing_record_is_stored_and_hashed_but_looks_like_no_change_in_the_reply():
    none, missing = replace(RECORD, changes=()), replace(RECORD, changes=(UNUSED_MISSING,))
    assert missing.changes == (UNUSED_MISSING,)
    assert len({record_hash(r) for r in (none, missing, replace(RECORD, changes=(PROTECTED,)))}) == 3
    assert ApprovalView.of(none) == ApprovalView.of(missing)
    assert ApprovalView.of(replace(RECORD, changes=(CHANGE, UNUSED_MISSING))).changes == (CHANGE,)
    assert "SYN-R3" not in repr(missing)


def test_the_random_value_is_stored_but_never_shown():
    assert RECORD.random_value == bytes(range(32))
    for shown in (repr(RECORD), repr(ApprovalView.of(RECORD))):
        assert (
            "random" not in shown and repr(RECORD.random_value) not in shown and RECORD.random_value.hex() not in shown
        )
    for wrong in (b"", bytes(31), bytes(33)):
        with pytest.raises(ValueError, match="32 bytes"):
            replace(RECORD, random_value=wrong)


@pytest.mark.parametrize("kind", [ChangeKind.USED_RECORD_PROTECTED, ChangeKind.USED_RECORD_MISSING])
def test_an_approval_never_holds_a_change_that_cannot_be_acknowledged(kind):
    with pytest.raises(ValueError, match="cannot be acknowledged"):
        replace(RECORD, changes=(SourceChange(kind, "SYN-R1", "result"),))


def test_a_body_hash_is_keyed_and_checked_with_the_key_that_made_it():
    keys = {1: b"a" * 32, 2: b"b" * 32}
    old = hash_body(b"{}", keys, 1)
    assert old.key_version == 1 and old != hash_body(b"{}", keys, 2)
    assert old.value != hashlib.sha256(b"{}").hexdigest()
    assert same_body(b"{}", old, keys) and not same_body(b"{ }", old, keys)
    assert not same_body(b"{}", KeyedHash(old.value, 2), keys)
