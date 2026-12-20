"""The secret store and the identity broker, tested without a browser or a server.

These are the modules every credential passes through. Each test pins down one
behaviour that, if quietly changed, would hand the wrong account to a test, let
an unconfigured account through, or let a value out where only its name
belongs. They are written to be fast so mutation testing can run them on every
pull request (see [tool.mutmut] in pyproject.toml).
"""

from __future__ import annotations

import os

import pytest

from qa_copilot.config import Config, Identity
from qa_copilot.identity.broker import Credentials, IdentityBroker, IdentityError
from qa_copilot.secrets import env as env_module
from qa_copilot.secrets.base import SecretAccessViolation, SecretProvider, SecretValue
from qa_copilot.secrets.env import PREFIX, EnvSecretProvider, load_dotenv, ref_to_env_var

# --- helpers -----------------------------------------------------------------


class FakeProvider(SecretProvider):
    name = "fake"

    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get(self, ref: str) -> str:
        return self.values[ref]

    def has(self, ref: str) -> bool:
        return ref in self.values


def _reveal_as(module_name: str, secret: SecretValue) -> str:
    """Call reveal() from code that claims to live in ``module_name``."""
    scope: dict = {"__name__": module_name}
    exec("def call(s):\n    return s.reveal()\n", scope)  # noqa: S102 - test only
    return scope["call"](secret)


def _identity(alias: str, caps: list[str], envs: list[str] | None = None, **refs) -> Identity:
    key = alias.lower()
    defaults = {
        "username_ref": f"secret://t/{key}/username",
        "password_ref": f"secret://t/{key}/password",
    }
    defaults.update(refs)
    return Identity(alias=alias, capabilities=caps, environments=envs or [], **defaults)


def _broker(*identities: Identity, values: dict[str, str] | None = None) -> IdentityBroker:
    config = Config(identities={i.alias: i for i in identities})
    if values is None:
        values = {}
        for i in identities:
            for ref in (i.username_ref, i.password_ref, i.api_token_ref, *i.extra_refs.values()):
                if ref:
                    values[ref] = f"value-of-{ref}"
    return IdentityBroker(config, FakeProvider(values))


# --- SecretValue -------------------------------------------------------------


def test_the_executor_may_reveal_a_secret():
    secret = SecretValue(alias="secret://t/a/password", _value="only-the-executor")
    assert _reveal_as("qa_copilot.executor.browser", secret) == "only-the-executor"


@pytest.mark.parametrize(
    "module",
    [
        "qa_copilot.mcp_server",
        "qa_copilot.executor",            # the package itself, not a module inside it
        "qa_copilot.executorx.evil",      # a look-alike name
        "evil.qa_copilot.executor.x",     # the trusted name, not at the start
        "",
    ],
)
def test_nothing_else_may_reveal_a_secret(module):
    secret = SecretValue(alias="secret://t/a/password", _value="not-for-you")
    with pytest.raises(SecretAccessViolation) as caught:
        _reveal_as(module, secret)
    message = str(caught.value)
    assert repr(module) in message and "secret://t/a/password" in message
    assert "not permitted to reveal" in message
    assert "not-for-you" not in message


def _wrapped(wrapper_module: str, caller_module: str, secret: SecretValue) -> str:
    """``caller_module`` calls a pass-through in ``wrapper_module`` that reveals."""
    inner: dict = {"__name__": wrapper_module}
    exec("def passing(s):\n    return s.reveal()\n", inner)  # noqa: S102
    outer: dict = {"__name__": caller_module, "passing": inner["passing"]}
    exec("def call(s):\n    return passing(s)\n", outer)  # noqa: S102
    return outer["call"](secret)


def test_a_pass_through_wrapper_is_looked_past_not_trusted():
    secret = SecretValue(alias="secret://t/a/password", _value="through-a-wrapper")
    # The executor, through a wrapper: allowed, as if called directly.
    assert _wrapped("mutmut.trampoline", "qa_copilot.executor.browser", secret) == (
        "through-a-wrapper"
    )
    # Anyone else, through the same wrapper: refused, and named.
    with pytest.raises(SecretAccessViolation) as caught:
        _wrapped("mutmut.trampoline", "qa_copilot.mcp_server", secret)
    assert "'qa_copilot.mcp_server'" in str(caught.value)
    # A wrapper is never itself the trusted caller.
    with pytest.raises(SecretAccessViolation):
        _reveal_as("mutmut.trampoline", secret)
    # And an ordinary module in between is a caller, not a wrapper.
    with pytest.raises(SecretAccessViolation) as caught:
        _wrapped("helpers.passing", "qa_copilot.executor.browser", secret)
    assert "'helpers.passing'" in str(caught.value)


def test_a_caller_with_no_module_name_is_refused():
    secret = SecretValue(alias="secret://t/a/password", _value="nameless")
    scope: dict = {}
    exec("def call(s):\n    return s.reveal()\n", scope)  # noqa: S102
    with pytest.raises(SecretAccessViolation) as caught:
        scope["call"](secret)
    assert "module '' is not permitted" in str(caught.value)


def test_a_secret_renders_as_its_reference_and_nothing_else():
    full = SecretValue(alias="secret://t/a/password", _value="hidden-1")
    assert str(full) == "secret://t/a/password"
    assert f"{full}" == "secret://t/a/password"
    assert f"{full:>40}" == "secret://t/a/password"
    assert repr(full) == "SecretValue(alias='secret://t/a/password', value=<redacted>)"

    # A bare alias is shown as a reference, so it still reads as "a secret".
    bare = SecretValue(alias="t/a/password", _value="hidden-2")
    assert str(bare) == "secret://t/a/password"


def test_a_secret_knows_its_length_but_not_its_value():
    secret = SecretValue(alias="secret://t/a/password", _value="12345678")
    assert len(secret) == 8


def test_a_secret_is_frozen():
    secret = SecretValue(alias="secret://t/a/password", _value="frozen")
    with pytest.raises(AttributeError):
        secret._value = "changed"  # type: ignore[misc]


def test_a_provider_wraps_what_it_resolves():
    provider = FakeProvider({"secret://t/a/password": "wrapped-value"})
    secret = provider.resolve("secret://t/a/password")
    assert isinstance(secret, SecretValue)
    assert secret.alias == "secret://t/a/password"
    assert _reveal_as("qa_copilot.executor.api", secret) == "wrapped-value"


# --- the env provider ----------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "var"),
    [
        ("secret://demo/admin/password", "QA_SECRET__DEMO__ADMIN__PASSWORD"),
        ("demo/admin/password", "QA_SECRET__DEMO__ADMIN__PASSWORD"),
        ("secret:///demo/admin/password/", "QA_SECRET__DEMO__ADMIN__PASSWORD"),
        ("secret://my-app/qa-user/api-token", "QA_SECRET__MY_APP__QA_USER__API_TOKEN"),
        # Only slashes are trimmed, never letters next to them.
        ("secret://X/a/X", "QA_SECRET__X__A__X"),
    ],
)
def test_a_reference_names_one_env_var(ref, var):
    assert ref_to_env_var(ref) == var
    assert PREFIX == "QA_SECRET__"


def test_the_env_provider_reads_and_reports(monkeypatch):
    monkeypatch.setenv("QA_SECRET__T__A__PASSWORD", "from-the-env")
    monkeypatch.delenv("QA_SECRET__T__B__PASSWORD", raising=False)
    provider = EnvSecretProvider()
    assert provider.name == "env"
    assert provider.has("secret://t/a/password") is True
    assert provider.get("secret://t/a/password") == "from-the-env"
    assert provider.has("secret://t/b/password") is False
    with pytest.raises(KeyError) as caught:
        provider.get("secret://t/b/password")
    message = caught.value.args[0]
    assert message == (
        "secret reference 'secret://t/b/password' is not configured "
        "(expected env var QA_SECRET__T__B__PASSWORD)"
    )
    # Nothing to chain from: the lookup that failed is not interesting.
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


@pytest.fixture
def clean_dotenv(monkeypatch):
    """Forget which keys came from a .env file, and remove them afterwards."""
    monkeypatch.setattr(env_module, "_FROM_DOTENV", set())
    keys = ["QA_T_ONE", "QA_T_TWO", "QA_T_THREE", "QA_T_FOUR", "QA_T_FIVE", "QA_T_SIX"]
    for key in keys:
        monkeypatch.delenv(key, raising=False)
    yield
    for key in keys + ["#QA_T_FIVE"]:
        os.environ.pop(key, None)


def test_dotenv_lines_are_read_as_written(tmp_path, clean_dotenv):
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "# a comment\n"
        "\n"
        "QA_T_ONE=plain\n"
        '  QA_T_TWO = "Xmas X"  \n'
        "QA_T_THREE='Xbox X'\n"
        "QA_T_FOUR=a=b=c\n"
        "not a setting\n"
        "#QA_T_FIVE=commented out\n"
        "QA_T_SIX=\n",
        encoding="utf-8",
    )
    load_dotenv(dotenv)
    assert os.environ["QA_T_ONE"] == "plain"
    assert os.environ["QA_T_TWO"] == "Xmas X"   # only the quotes go
    assert os.environ["QA_T_THREE"] == "Xbox X"
    assert os.environ["QA_T_FOUR"] == "a=b=c"
    assert "QA_T_FIVE" not in os.environ
    assert "#QA_T_FIVE" not in os.environ  # a comment, not a key with a '#'
    assert os.environ["QA_T_SIX"] == ""
    assert "not a setting" not in os.environ


def test_the_real_environment_beats_the_file_but_the_file_can_update_itself(
    tmp_path, monkeypatch, clean_dotenv
):
    monkeypatch.setenv("QA_T_ONE", "from-the-shell")
    dotenv = tmp_path / ".env"
    dotenv.write_text("QA_T_ONE=from-the-file\nQA_T_TWO=first\n", encoding="utf-8")
    load_dotenv(dotenv)
    assert os.environ["QA_T_ONE"] == "from-the-shell"
    assert os.environ["QA_T_TWO"] == "first"

    # Setup wrote a new password: reading the file again picks it up.
    dotenv.write_text("QA_T_ONE=from-the-file\nQA_T_TWO=second\n", encoding="utf-8")
    load_dotenv(dotenv)
    assert os.environ["QA_T_TWO"] == "second"
    assert os.environ["QA_T_ONE"] == "from-the-shell"
    assert env_module._FROM_DOTENV == {"QA_T_TWO"}


def test_a_missing_dotenv_is_not_an_error(tmp_path, clean_dotenv):
    load_dotenv(tmp_path / "nope.env")
    load_dotenv(tmp_path)  # a folder is not a file either
    assert env_module._FROM_DOTENV == set()


def test_the_env_provider_loads_its_dotenv(tmp_path, clean_dotenv):
    dotenv = tmp_path / ".env"
    dotenv.write_text("QA_T_ONE=loaded\n", encoding="utf-8")
    EnvSecretProvider(dotenv)
    assert os.environ["QA_T_ONE"] == "loaded"
    EnvSecretProvider(None)  # and none is fine


# --- the identity broker -----------------------------------------------------------


ADMIN = _identity("ADMIN", ["browse", "manage_users", "manage_settings"])
EDITOR = _identity("EDITOR", ["browse", "manage_users"])
VIEWER = _identity("VIEWER", ["browse"], envs=["qa"])
ZED = _identity("ZED", ["browse", "manage_users"])


def test_listing_shows_the_public_view_and_whether_it_can_sign_in():
    broker = _broker(VIEWER, ADMIN, values={
        ADMIN.username_ref: "u", ADMIN.password_ref: "p", VIEWER.username_ref: "u",
    })
    listed = broker.list_identities()
    assert [i["alias"] for i in listed] == ["ADMIN", "VIEWER"]  # sorted by alias
    assert listed[0] == {**ADMIN.public_view(), "credentials_configured": True}
    assert listed[1]["credentials_configured"] is False  # no password stored
    assert "secret://" not in repr(listed)


def test_listing_for_an_environment_leaves_out_accounts_kept_elsewhere():
    first = _identity("AAA_QA_ONLY", ["browse"], envs=["qa"])
    broker = _broker(first, ADMIN, VIEWER)
    # Leaving out the first one must not end the list.
    assert [i["alias"] for i in broker.list_identities("staging")] == ["ADMIN"]
    broker = _broker(ADMIN, VIEWER)
    assert [i["alias"] for i in broker.list_identities("qa")] == ["ADMIN", "VIEWER"]
    assert [i["alias"] for i in broker.list_identities("staging")] == ["ADMIN"]
    assert [i["alias"] for i in broker.list_identities(None)] == ["ADMIN", "VIEWER"]


def test_an_account_with_a_missing_reference_is_not_configured():
    no_password = _identity("NOPASS", ["browse"], password_ref=None)
    with_extra = _identity("EXTRA", ["browse"], extra_refs={"otp": "secret://t/extra/otp"})
    broker = _broker(no_password, with_extra, values={
        no_password.username_ref: "u",
        with_extra.username_ref: "u", with_extra.password_ref: "p",
    })
    by_alias = {i["alias"]: i for i in broker.list_identities()}
    assert by_alias["NOPASS"]["credentials_configured"] is False
    assert by_alias["EXTRA"]["credentials_configured"] is False  # the otp is missing
    broker.provider.values["secret://t/extra/otp"] = "123"
    by_alias = {i["alias"]: i for i in broker.list_identities()}
    assert by_alias["EXTRA"]["credentials_configured"] is True


def test_capabilities_are_the_union_sorted():
    assert _broker(VIEWER, EDITOR).list_capabilities() == ["browse", "manage_users"]
    assert _broker().list_capabilities() == []


def test_selection_prefers_the_fewest_rights_then_the_alias():
    broker = _broker(ADMIN, ZED, EDITOR)
    assert broker.select("manage_users", "qa").alias == "EDITOR"   # 2 rights, before ZED
    assert broker.select("manage_settings", "qa").alias == "ADMIN"  # the only holder
    assert broker.select("browse", "qa").alias == "EDITOR"
    assert _broker(ADMIN, VIEWER).select("browse", "qa").alias == "VIEWER"
    # VIEWER is kept to qa, so elsewhere the next-least wins.
    assert _broker(ADMIN, VIEWER).select("browse", "staging").alias == "ADMIN"


def test_selection_explains_what_exists_when_nobody_fits():
    with pytest.raises(IdentityError) as caught:
        _broker(EDITOR, VIEWER).select("approve_payments", "qa")
    assert str(caught.value) == (
        "no identity in 'qa' has capability 'approve_payments'; "
        "available capabilities: browse, manage_users"
    )
    with pytest.raises(IdentityError) as caught:
        _broker().select("browse", "qa")
    assert str(caught.value).endswith("available capabilities: <none>")


def test_resolving_by_name_checks_the_environment():
    broker = _broker(ADMIN, VIEWER)
    assert broker.resolve(identity="VIEWER", capability=None, environment="qa") is VIEWER
    # A name wins over a capability: the test said who.
    assert broker.resolve(identity="ADMIN", capability="browse", environment="qa") is ADMIN
    with pytest.raises(IdentityError) as caught:
        broker.resolve(identity="VIEWER", capability=None, environment="staging")
    assert str(caught.value) == "identity 'VIEWER' is not available in environment 'staging'"


def test_resolving_by_capability_or_by_nothing():
    qa_only = _identity("QA_REVIEWER", ["review"], envs=["qa"])
    assert _broker(qa_only).resolve(
        identity=None, capability="review", environment="qa"
    ) is qa_only
    with pytest.raises(IdentityError):
        _broker(qa_only).resolve(identity=None, capability="review", environment="staging")
    broker = _broker(ADMIN, EDITOR)
    assert broker.resolve(identity=None, capability="manage_users", environment="qa") is EDITOR
    assert broker.resolve(identity="", capability="manage_users", environment="qa") is EDITOR
    with pytest.raises(IdentityError) as caught:
        broker.resolve(identity=None, capability=None, environment="qa")
    assert str(caught.value) == "resolve requires an identity alias or a capability"
    with pytest.raises(IdentityError):
        broker.resolve(identity=None, capability="", environment="qa")


def test_credentials_come_back_wrapped_with_every_extra():
    extra = _identity("EXTRA", ["browse"], extra_refs={"otp": "secret://t/extra/otp"})
    broker = _broker(extra)
    creds = broker.credentials(extra)
    assert isinstance(creds, Credentials)
    assert creds.identity == "EXTRA"
    assert creds.username.alias == "secret://t/extra/username"
    assert creds.password.alias == "secret://t/extra/password"
    assert set(creds.extras) == {"otp"}
    assert creds.extras["otp"].alias == "secret://t/extra/otp"
    reveal = lambda s: _reveal_as("qa_copilot.executor.browser", s)  # noqa: E731
    assert reveal(creds.username) == "value-of-secret://t/extra/username"
    assert reveal(creds.password) == "value-of-secret://t/extra/password"
    assert reveal(creds.extras["otp"]) == "value-of-secret://t/extra/otp"
    assert _broker(ADMIN).credentials(ADMIN).extras == {}


@pytest.mark.parametrize("missing", ["username_ref", "password_ref"])
def test_credentials_refuse_an_account_without_both_references(missing):
    identity = _identity("HALF", ["browse"], **{missing: None})
    with pytest.raises(IdentityError) as caught:
        _broker(identity).credentials(identity)
    assert str(caught.value) == (
        "identity 'HALF' has no username/password references configured"
    )


@pytest.mark.parametrize("unset", ["username", "password", "otp"])
def test_credentials_refuse_before_resolving_anything_when_one_is_not_stored(unset):
    identity = _identity("EXTRA", ["browse"], extra_refs={"otp": "secret://t/extra/otp"})
    values = {
        "secret://t/extra/username": "u",
        "secret://t/extra/password": "p",
        "secret://t/extra/otp": "o",
    }
    del values[f"secret://t/extra/{unset}"]
    with pytest.raises(IdentityError) as caught:
        _broker(identity, values=values).credentials(identity)
    assert str(caught.value) == (
        f"secret 'secret://t/extra/{unset}' for identity 'EXTRA' is not available "
        "from the 'fake' provider"
    )


def test_an_api_token_only_when_one_is_stored():
    with_token = _identity("BOT", ["browse"], api_token_ref="secret://t/bot/token")
    broker = _broker(with_token)
    token = broker.api_token(with_token)
    assert token is not None and token.alias == "secret://t/bot/token"
    assert _reveal_as("qa_copilot.executor.api", token) == "value-of-secret://t/bot/token"

    assert broker.api_token(ADMIN) is None  # no token reference at all
    del broker.provider.values["secret://t/bot/token"]
    assert broker.api_token(with_token) is None  # referenced but not stored


def test_resolving_a_reference_directly():
    broker = _broker(values={"secret://t/x": "x-value"})
    secret = broker.resolve_secret("secret://t/x")
    assert secret.alias == "secret://t/x"
    assert _reveal_as("qa_copilot.executor.runner", secret) == "x-value"
    with pytest.raises(IdentityError) as caught:
        broker.resolve_secret("secret://t/missing")
    assert str(caught.value) == "secret reference 'secret://t/missing' is not available"
