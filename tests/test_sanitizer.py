from qa_copilot.sanitize import sanitizer


def test_registered_value_is_redacted_anywhere_it_appears():
    sanitizer.registry().register("Adm1n-Demo-Pass!")
    out = sanitizer.scrub({"log": ["typed Adm1n-Demo-Pass! into #password"]})
    assert "Adm1n-Demo-Pass!" not in repr(out)
    assert "[REDACTED]" in out["log"][0]


def test_registry_ignores_values_too_short_to_redact_safely():
    sanitizer.registry().register("ab")
    assert sanitizer.scrub("ab cd") == "ab cd"


def test_jwt_and_bearer_are_redacted_without_prior_knowledge():
    text = (
        "Authorization: Bearer "
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    )
    out = sanitizer.scrub_text(text)
    assert "eyJ" not in out
    assert "[REDACTED]" in out


def test_password_key_value_pairs_are_redacted():
    assert "hunter2" not in sanitizer.scrub_text('{"password": "hunter2"}')


def test_connection_strings_are_redacted():
    out = sanitizer.scrub_text("postgres://qa:s3cr3tpw@db.internal:5432/app")
    assert "s3cr3tpw" not in out


def test_scrub_walks_nested_structures_and_keys():
    sanitizer.registry().register("topsecretvalue")
    out = sanitizer.scrub({"a": [{"b": ("topsecretvalue",)}], "topsecretvalue": 1})
    assert "topsecretvalue" not in repr(out)


def test_contains_secret_is_the_egress_tripwire():
    sanitizer.registry().register("leakedpassword")
    assert sanitizer.contains_secret({"x": "leakedpassword"})
    assert not sanitizer.contains_secret({"x": "fine"})


# --- found by mutation testing ------------------------------------------------
# Each test below kills a change to sanitizer.py that every earlier test let
# through: a way to leak a secret with the whole suite still green.

from qa_copilot.sanitize.sanitizer import contains_secret, registry, scrub, scrub_text  # noqa: E402


def test_a_secret_exactly_the_minimum_length_is_redacted():
    registry().register("wxyz")
    assert scrub_text("pin is wxyz") == "pin is [REDACTED]"


def test_register_all_registers_every_value():
    registry().register_all(["first-secret", "second-secret"])
    assert scrub_text("first-secret second-secret") == "[REDACTED] [REDACTED]"


def test_the_longer_of_two_overlapping_secrets_is_redacted_whole():
    """Shorter first would leave the longer secret's edges - 'AA' and 'BB' -
    sitting in the output."""
    registry().register_all(["xyzw", "AAxyzwBB"])
    assert scrub_text("AAxyzwBB") == "[REDACTED]"


def test_a_password_pair_keeps_its_key_so_the_log_still_reads():
    assert scrub_text("password=hunter22 user=bob") == "password=[REDACTED] user=bob"


def test_an_authorization_header_keeps_its_name():
    assert scrub_text("Authorization: Basic abc") == "Authorization: [REDACTED]"


def _nested(depth: int, leaf):
    for _ in range(depth):
        leaf = [leaf]
    return leaf


def _bottom(value):
    while isinstance(value, list):
        value = value[0]
    return value


def test_deep_structures_are_walked_to_the_limit_and_cut_beyond_it():
    assert _bottom(scrub(_nested(24, "leaf"))) == "leaf"
    assert _bottom(scrub(_nested(25, "leaf"))) == "[TRUNCATED: max depth]"
    deep_dict: object = "leaf"
    for _ in range(25):
        deep_dict = {"k": deep_dict}
    out = scrub(deep_dict)
    for _ in range(25):
        out = out["k"]
    assert out == "[TRUNCATED: max depth]"


def test_plain_values_pass_through_unchanged():
    assert scrub(5) == 5 and scrub(2.5) == 2.5
    assert scrub(True) is True and scrub(None) is None


def test_an_object_that_is_not_a_string_is_scrubbed_as_its_text():
    from pathlib import PurePosixPath

    registry().register("Tr0ub4dor-secret")
    assert scrub(PurePosixPath("/tmp/Tr0ub4dor-secret/x")) == "/tmp/[REDACTED]/x"


def test_the_tripwire_looks_inside_structures_too():
    registry().register("Tr0ub4dor-secret")
    assert contains_secret({"nested": ["Tr0ub4dor-secret"]})
    assert not contains_secret({"nested": ["nothing here"]})


def test_a_secret_with_a_backslash_or_quote_is_still_spotted_in_plain_text():
    from qa_copilot.sanitize import sanitizer

    value = "Back\\slash'Quote-77"
    sanitizer.registry().register(value)
    # repr() would double the backslash and hide the match.
    assert sanitizer.contains_secret(f"the page said {value} out loud")
    assert sanitizer.contains_secret({"nested": [f"x {value} y"]})


def test_a_new_registry_starts_empty_and_keeps_only_long_values():
    from qa_copilot.sanitize.sanitizer import SecretRegistry

    fresh = SecretRegistry()
    assert set(fresh.known_values()) == set()
    fresh.register_all(["long-enough-secret", ""])
    assert "long-enough-secret" in fresh.known_values()


def test_the_tripwire_looks_inside_every_kind_of_container(monkeypatch):
    from qa_copilot.sanitize.sanitizer import SecretRegistry

    fresh = SecretRegistry()
    monkeypatch.setattr(sanitizer, "_registry", fresh)
    assert not sanitizer.contains_secret("nothing registered, nothing found")

    fresh.register("Tripwire-Value-9")
    hit = "Tripwire-Value-9"
    for payload in [
        hit,
        {"key": hit},
        {hit: "as a key"},
        [1, [2, (3, {hit})]],
        frozenset({hit}),
        b"\xff\xfe binary then " + hit.encode(),
    ]:
        assert sanitizer.contains_secret(payload), payload
    assert not sanitizer.contains_secret({"clean": ["nothing", b"\xff", 3, None]})


def test_the_tripwire_reads_both_faces_of_an_object(monkeypatch):
    from qa_copilot.sanitize.sanitizer import SecretRegistry

    fresh = SecretRegistry()
    fresh.register("Object-Secret-42")
    monkeypatch.setattr(sanitizer, "_registry", fresh)

    class ShowsInStr:
        def __str__(self):
            return "Object-Secret-42"

        def __repr__(self):
            return "<hidden>"

    class ShowsInRepr:
        def __str__(self):
            return "<hidden>"

        def __repr__(self):
            return "Object-Secret-42"

    assert sanitizer.contains_secret([ShowsInStr()])
    assert sanitizer.contains_secret({"x": ShowsInRepr()})


def test_a_structure_that_contains_itself_is_checked_once(monkeypatch):
    from qa_copilot.sanitize.sanitizer import SecretRegistry

    fresh = SecretRegistry()
    fresh.register("Loop-Secret-7")
    monkeypatch.setattr(sanitizer, "_registry", fresh)
    loop: list = ["clean"]
    loop.append(loop)
    assert not sanitizer.contains_secret(loop)
    loop.append({"deep": ["Loop-Secret-7"]})
    assert sanitizer.contains_secret(loop)
    # The same list twice is read the first time it is met.
    shared = ["Loop-Secret-7"]
    assert sanitizer.contains_secret([["a"], shared, shared])
