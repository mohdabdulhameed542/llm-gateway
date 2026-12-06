from base64 import b64encode

import pytest

from llm_gateway.guard import Finding, GuardPolicy, luhn_valid, scan


@pytest.mark.parametrize("finding", list(Finding))
def test_policy_can_block_or_redact_each_type(finding: Finding) -> None:
    key_label = " ".join(("PRIVATE", "KEY"))
    secret = "".join(("qT3x", "Z9aL", "0yP2", "s8Vr"))
    basic = basic_credentials()
    openai = "-".join(("sk", secret * 2))
    github = "_".join(("ghp", "a7Z" * 12))
    slack = "-".join(("xoxb", secret))
    stripe = "_".join(("sk", "live", secret * 2))
    samples = {
        Finding.PRIVATE_KEY: (
            "\n".join(
                (
                    f"-----BEGIN {key_label}-----",
                    "key body",
                    f"-----END {key_label}-----",
                )
            ),
            "key body",
        ),
        Finding.CLOUD_ACCESS_KEY: (
            "".join(("AK", "IA", "0A1B2C3D", "4E5F6G7H")),
            "".join(("AK", "IA", "0A1B2C3D", "4E5F6G7H")),
        ),
        Finding.JWT: (
            ".".join(("ey" + "JvYmoifQ", "ey" + "JkYXRhIn0", "example" + "sig")),
            "examplesig",
        ),
        Finding.BEARER_TOKEN: (" ".join(("Bearer", secret)), secret),
        Finding.BASIC_AUTH: (f"Authorization: Basic {basic}", basic),
        Finding.OPENAI_KEY: (openai, openai),
        Finding.GITHUB_TOKEN: (github, github),
        Finding.SLACK_TOKEN: (slack, slack),
        Finding.STRIPE_KEY: (stripe, stripe),
        Finding.CONNECTION_STRING: (
            "".join(
                ("db", "://", "account", ":", "demo-pass", "@", "storage.example.com")
            ),
            "demo-pass",
        ),
        Finding.HIGH_ENTROPY_ASSIGNMENT: ("=".join(("sample", secret)), secret),
        Finding.EMAIL: ("@".join(("demo", "example.com")), "example.com"),
        Finding.CARD_NUMBER: ("-".join(("4111", "1111", "1111", "1111")), "4111-1111"),
    }
    sample, sensitive_part = samples[finding]
    blocked = scan(sample, GuardPolicy.model_validate({finding.value: "block"}))
    assert finding in blocked.blocked
    assert blocked.findings[finding] == 1
    redacted = scan(sample, GuardPolicy.model_validate({finding.value: "redact"}))
    assert not redacted.blocked
    assert redacted.findings[finding] == 1
    assert f"[REDACTED:{finding}]" in redacted.text
    assert sensitive_part not in redacted.text


def basic_credentials() -> str:
    return b64encode(b":".join((b"demo", b"sample"))).decode("ascii")


@pytest.mark.parametrize(
    ("finding", "fragments"),
    [
        (Finding.OPENAI_KEY, ("sk", "-", "Ab2_-" * 4)),
        (Finding.OPENAI_KEY, ("sk", "-proj", "-", "Ab2_-" * 4)),
        *(
            (Finding.GITHUB_TOKEN, (name, "_", "a7Z" * 12))
            for name in ("ghp", "gho", "ghu", "ghs", "ghr")
        ),
        (Finding.GITHUB_TOKEN, ("github", "_pat_", "a7" * 11, "_", "A2b" * 19, "xy")),
        *(
            (Finding.SLACK_TOKEN, ("xox", kind, "-", "01234", "-", "Abc123" * 4))
            for kind in "abprs"
        ),
        (Finding.STRIPE_KEY, ("sk", "_live_", "Ab3" * 8)),
        (Finding.STRIPE_KEY, ("rk", "_live_", "Ab3" * 8)),
        (Finding.BASIC_AUTH, ("authorization", ": bAsIc ", basic_credentials())),
    ],
)
def test_detects_credentials_in_prose(
    finding: Finding, fragments: tuple[str, ...]
) -> None:
    credential = "".join(fragments)
    result = scan(f"Use ({credential}) for the demo.", GuardPolicy())
    assert result.blocked == {finding}


@pytest.mark.parametrize(
    "fragments",
    [
        ("sk", "-", "a" * 19),
        ("sk", "-proj", "-", "a" * 19),
        ("ghp", "_", "a" * 35),
        ("github", "_pat_", "a" * 22, "_", "a" * 58),
        ("xox", "b", "-", "short"),
        ("sk", "_live_", "a" * 23),
        ("Authorization", ": Basic ", "plain"),
    ],
)
def test_ignores_similar_prose(fragments: tuple[str, ...]) -> None:
    prose = f"Use ({''.join(fragments)}) for the demo."
    result = scan(prose, GuardPolicy())
    assert not result.findings
    assert result.text == prose


def test_luhn_and_plain_text() -> None:
    valid = "".join(("4111", "1111", "1111", "1111"))
    invalid = valid[:-1] + "2"
    assert luhn_valid(valid)
    assert not luhn_valid(invalid)
    assert not luhn_valid("short")
    ordinary = (
        f"Reference {invalid} and value={16 * 'a'} at https://docs.example.com/path"
    )
    result = scan(ordinary, GuardPolicy())
    assert result.text == ordinary
    assert not result.findings


def test_redaction_preserves_surrounding_text() -> None:
    card = " ".join(("4111", "1111", "1111", "1111"))
    email = "@".join(("sample", "example.com"))
    result = scan(f"Contact {email}, card {card}.", GuardPolicy())
    assert result.text == "Contact [REDACTED:email], card [REDACTED:card_number]."
    assert result.findings == {Finding.EMAIL: 1, Finding.CARD_NUMBER: 1}


def test_email_assignment_is_redacted_by_default() -> None:
    email = "@".join(("sample-user", "example.com"))
    result = scan(f"contact={email}", GuardPolicy())
    assert result.text == "[REDACTED:email]"
    assert result.findings == {Finding.EMAIL: 1}


def test_blocks_overlapping_credential_even_if_one_type_is_redacted() -> None:
    jwt = ".".join(("ey" + "JvYmoifQ", "ey" + "JkYXRhIn0", "example" + "sig"))
    auth = " ".join(("Bearer", jwt))
    result = scan(auth, GuardPolicy(bearer_token="redact"))
    assert result.blocked == {Finding.JWT}
    assert result.findings == {Finding.BEARER_TOKEN: 1, Finding.JWT: 1}


def test_overlapping_redaction_uses_longest_match_label() -> None:
    email = "@".join(("sample-user", "mail.example.com"))
    auth = " ".join(("Bearer", email))
    result = scan(f"Before {auth} after", GuardPolicy(bearer_token="redact"))
    assert result.text == "Before [REDACTED:email] after"
    assert result.findings == {Finding.BEARER_TOKEN: 1, Finding.EMAIL: 1}


def test_pem_header_without_footer_redacts_remaining_text() -> None:
    header = "".join(("-----BEGIN ", "PRIVATE", " KEY-----"))
    result = scan(f"before {header}\nopaque body", GuardPolicy(private_key="redact"))
    assert result.text == "before [REDACTED:private_key]"
