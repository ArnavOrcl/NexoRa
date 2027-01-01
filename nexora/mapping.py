"""Review proposed account-type mappings before the demo applies them."""

from dataclasses import dataclass

from nexora.source import LegacyRecords

ACCOUNT_TYPES = ("SAVINGS", "CURRENT")
MAX_ACCOUNT_TYPE_LENGTH = 160


@dataclass(frozen=True)
class MappingProposal:
    source_code: str
    target_type: str | None
    reason: str


def source_account_codes(source: LegacyRecords) -> tuple[str, ...]:
    return tuple(sorted({account.type_code for account in source.accounts}))


def target_account_types(source: LegacyRecords) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*ACCOUNT_TYPES, *source.account_type_mapping.values())))


def validate_proposals(
    payload: object, codes: tuple[str, ...], target_types: tuple[str, ...] = ACCOUNT_TYPES,
) -> tuple[MappingProposal, ...]:
    if not isinstance(payload, dict) or set(payload) != {"proposals"} or not isinstance(payload["proposals"], list):
        raise ValueError("The Mapping Agent did not return a list of proposals")

    proposals = {}
    for item in payload["proposals"]:
        if not isinstance(item, dict) or set(item) != {"source_code", "target_type", "reason"}:
            raise ValueError("A mapping proposal has missing or unexpected fields")
        code, target, reason = item["source_code"], item["target_type"], item["reason"]
        if not isinstance(code, str) or code not in codes or code in proposals:
            raise ValueError("The Mapping Agent returned an unknown or repeated source code")
        if target is not None and target not in target_types:
            raise ValueError("The Mapping Agent returned an unsupported account type")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("The Mapping Agent must explain each proposal")
        proposals[code] = MappingProposal(code, target, reason.strip())

    if set(proposals) != set(codes):
        raise ValueError("The Mapping Agent must address every observed account code")
    return tuple(proposals[code] for code in codes)


def validate_approved_mappings(mapping: dict[str, str], source: LegacyRecords) -> None:
    if mapping.keys() != set(source_account_codes(source)):
        raise ValueError("Approved mappings must cover exactly the account codes in the source")
    for target in mapping.values():
        validate_account_type(target)


def validate_account_type(target: str) -> None:
    if not isinstance(target, str) or not target.strip() or len(target) > MAX_ACCOUNT_TYPE_LENGTH or not target.isprintable():
        raise ValueError(f"Enter a staging account type of 1 to {MAX_ACCOUNT_TYPE_LENGTH} printable characters")
