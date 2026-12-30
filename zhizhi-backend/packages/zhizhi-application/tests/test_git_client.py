from gewu_core import ApplicationError
from zhizhi_platform.git.client import (
    _remote_ref_patterns,
    _resolved_remote_commit,
)


def test_remote_commit_prefers_branch_over_same_named_tag() -> None:
    branch_sha = "a" * 40
    tag_sha = "b" * 40

    assert _remote_ref_patterns("main") == (
        "refs/heads/main",
        "refs/tags/main",
        "refs/tags/main^{}",
    )
    assert (
        _resolved_remote_commit(
            f"{tag_sha}\trefs/tags/main\n{branch_sha}\trefs/heads/main\n",
            "main",
        )
        == branch_sha
    )


def test_remote_commit_uses_peeled_annotated_tag() -> None:
    tag_object_sha = "a" * 40
    commit_sha = "b" * 40

    assert (
        _resolved_remote_commit(
            f"{tag_object_sha}\trefs/tags/v1\n{commit_sha}\trefs/tags/v1^{{}}\n",
            "v1",
        )
        == commit_sha
    )


def test_remote_commit_rejects_missing_ref() -> None:
    try:
        _resolved_remote_commit("", "missing")
    except ApplicationError as exc:
        assert str(exc) == "Git checkout ref does not exist."
    else:
        raise AssertionError("Expected a missing Git ref to fail")


def test_git_security_hardening_subdir_redaction_and_auth_env(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import pytest

    from zhizhi_platform.git.client import (
        _git_auth_env,
        _redact_sensitive_git_output,
        _snapshot_source_root,
        resolve_git_repository_target,
    )
    from zhizhi_platform.scene.git import normalize_optional_relative_path

    for bad_subdir in (".git", ".GIT", "docs/.git", ".git/hooks"):
        with pytest.raises(ApplicationError):
            normalize_optional_relative_path(bad_subdir)
        with pytest.raises(ApplicationError):
            _snapshot_source_root(tmp_path, bad_subdir)

    assert "secret" not in _redact_sensitive_git_output("fatal: https://:secret@git.example/a.git")
    assert "pass" not in _redact_sensitive_git_output("fatal: https://user:pass@git.example/a.git")
    assert "tok" not in _redact_sensitive_git_output("fatal: https://tok@git.example/a.git")

    env = _git_auth_env("https://git.example/org/repo.git", "bot", "s3cr3t")
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://git.example.extraHeader"
    assert env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic ")
    assert "s3cr3t" not in env["GIT_CONFIG_VALUE_0"]

    with pytest.raises(ApplicationError):
        resolve_git_repository_target("http://169.254.169.254/latest/meta-data/")

    # Password containing '@' and Authorization: Basic must be redacted
    assert "ssword123" not in _redact_sensitive_git_output(
        "fatal: https://alice:p@ssword123@git.example.com/org/repo.git/"
    )
    assert "dXNlcjpwYXNz" not in _redact_sensitive_git_output(
        "debug: Authorization: Basic dXNlcjpwYXNz"
    )

    # Symlink subdir pointing at .git must be rejected before resolve()
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    link_dir = tmp_path / "sub"
    link_dir.symlink_to(git_dir)
    with pytest.raises(ApplicationError):
        _snapshot_source_root(tmp_path, "sub")

    # Slash/space passwords and short Base64 Basic tokens must be redacted
    assert "p/ss" not in _redact_sensitive_git_output("https://user:p/ss@example.com/repo.git/")
    assert "my secret" not in _redact_sensitive_git_output(
        "https://user:my secret@example.com/repo.git/"
    )
    assert "YTpi" not in _redact_sensitive_git_output("Header: Basic YTpi")
    assert "p/ss" not in _redact_sensitive_git_output(
        "fatal: https://user:p/ss@[2001:db8::1]:8080/repo.git"
    )
    assert "my pass" not in _redact_sensitive_git_output(
        "fatal: https://user:my pass@[2001:db8::1]:8080/repo.git"
    )

    # Loopback and IPv4-mapped metadata addresses must be rejected
    with pytest.raises(ApplicationError):
        resolve_git_repository_target("http://127.0.0.1/repo.git")
    with pytest.raises(ApplicationError):
        resolve_git_repository_target("http://[::ffff:169.254.169.254]/repo.git")


def test_git_client_allows_empty_checkout_ref_and_rejects_control_chars(
    monkeypatch,  # type: ignore[no-untyped-def]
    tmp_path,  # type: ignore[no-untyped-def]
) -> None:
    import pytest

    from zhizhi_platform.git.client import (
        GitRepositoryTarget,
        RestrictedGitRepositoryClient,
        validate_git_repository_url,
    )
    from zhizhi_platform.git.models import GitCheckoutRequest, GitCredentials

    # URL validation must reject control chars including NUL and DEL
    for bad_url in (
        "https://git.example.com/org/repo\x00.git",
        "https://git.example.com/org/repo\x1f.git",
        "https://git.example.com/org/repo\x7f.git",
        "https://git.example.com/org/repo name.git",
    ):
        with pytest.raises(ApplicationError):
            validate_git_repository_url(bad_url)

    # _resolve_commit_sync allows empty checkout_ref and resolves remote HEAD
    client = RestrictedGitRepositoryClient()
    target = GitRepositoryTarget(
        url="https://git.example.com/org/repo.git",
        hostname="git.example.com",
        port=443,
        addresses=("93.184.216.34",),
    )
    monkeypatch.setattr(
        "zhizhi_platform.git.client.resolve_git_repository_target",
        lambda _url: target,
    )
    monkeypatch.setattr(
        "zhizhi_platform.git.client.runtime_temp_subdir",
        lambda _name: tmp_path,
    )
    seen_commands: list[list[str]] = []
    head_sha = "c" * 40

    def fake_run_git(command: list[str], **_kwargs) -> str:  # type: ignore[no-untyped-def]
        seen_commands.append(command)
        return f"{head_sha}\tHEAD\n"

    monkeypatch.setattr(client, "_run_git_command", fake_run_git)
    req = GitCheckoutRequest(
        repo_url="https://git.example.com/org/repo.git",
        credentials=GitCredentials(),
        default_branch="",
        branch="",
        ref="",
        max_content_bytes=1024 * 1024,
    )
    assert client._resolve_commit_sync(req) == head_sha
    assert seen_commands[-1][-1] == "HEAD"

    # DEL (0x7F) in checkout_ref must be rejected in both resolve and checkout
    bad_req = GitCheckoutRequest(
        repo_url="https://git.example.com/org/repo.git",
        credentials=GitCredentials(),
        branch="main\x7f",
        max_content_bytes=1024 * 1024,
    )
    with pytest.raises(ApplicationError):
        client._resolve_commit_sync(bad_req)
    with pytest.raises(ApplicationError):
        with client._checkout_snapshot_sync(bad_req):
            pass
