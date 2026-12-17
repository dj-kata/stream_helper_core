"""Find and download trusted GitHub release assets without GUI or installation."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote, urljoin, urlsplit

if TYPE_CHECKING:
    from packaging.version import Version

_ACCEPT = {"Accept": "application/vnd.github+json"}
_DIGEST = re.compile(r"sha256:[0-9a-fA-F]{64}")
_REPO_COMPONENT = re.compile(r"[A-Za-z0-9_.-]+")
_DOWNLOAD_HOSTS = frozenset({
    "github.com", "release-assets.githubusercontent.com",
    "objects.githubusercontent.com", "github-releases.githubusercontent.com",
})
_REDIRECTS = {301, 302, 303, 307, 308}


class GitHubUpdateError(RuntimeError):
    """Release metadata or download did not meet the updater's requirements."""


class DigestMismatchError(GitHubUpdateError):
    """The downloaded bytes didn't match GitHub's SHA-256 digest."""


@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    url: str
    digest: str


@dataclass(frozen=True)
class ReleaseCheck:
    tag: str
    notes: str
    page_url: str
    prerelease: bool
    newer: bool
    asset: ReleaseAsset | None


def _default_get() -> Callable[..., Any]:
    try:
        from requests import get
    except ImportError as exc:
        raise ImportError("Install stream-helper-core[updates] to get GitHub releases.") from exc
    return get


def parse_release_version(tag: str) -> Version:
    """Interpret version tags such as v1.2, v.1.2 and 1.3.0-rc.1."""
    try:
        from packaging.version import Version
    except ImportError as exc:
        raise ImportError("Install stream-helper-core[updates] to parse release versions.") from exc
    return Version(tag.removeprefix("v."))


def _tag_of(release: Mapping[str, Any]) -> str:
    tag = release.get("tag_name")
    if not isinstance(tag, str) or not tag:
        raise GitHubUpdateError("The release has no version tag.")
    return tag


def _secure_url(url: str, hosts: frozenset[str]) -> bool:
    if not isinstance(url, str) or "\\" in url or any(ord(c) < 33 for c in url):
        return False
    try:
        parts = urlsplit(url)
        return (
            parts.scheme == "https" and parts.hostname in hosts
            and parts.username is None and parts.password is None
            and parts.port in (None, 443) and not parts.fragment
        )
    except ValueError:
        return False


class GitHubReleases:
    """Read public release metadata for one GitHub repository."""

    def __init__(self, owner: str, repository: str, *, get: Callable[..., Any] | None = None):
        if any(not _REPO_COMPONENT.fullmatch(x) or x in (".", "..") for x in (owner, repository)):
            raise ValueError("Specify a GitHub repository owner and name.")
        self._owner = owner
        self._repository = repository
        self._get = get

    def latest(self, *, include_prereleases: bool = False) -> Mapping[str, Any]:
        """Return the newest eligible release, not the newest with an asset."""
        suffix = "?per_page=30" if include_prereleases else "/latest"
        get = self._get or _default_get()
        response = get(
            f"https://api.github.com/repos/{self._owner}/{self._repository}/releases{suffix}",
            headers=_ACCEPT, timeout=15,
        )
        response.raise_for_status()
        payload = response.json()
        if not include_prereleases:
            if not isinstance(payload, dict) or payload.get("draft") or payload.get("prerelease"):
                raise GitHubUpdateError("GitHub did not return a stable release.")
            if parse_release_version(_tag_of(payload)).is_prerelease:
                raise GitHubUpdateError("The stable release has a prerelease tag.")
            return payload
        if not isinstance(payload, list):
            raise GitHubUpdateError("GitHub did not return a list of releases.")
        candidates = []
        for release in payload:
            if not isinstance(release, dict) or release.get("draft"):
                continue
            try:
                parsed = parse_release_version(_tag_of(release))
            except (GitHubUpdateError, ValueError):
                continue
            # Prefer stable metadata for ties, even if a prerelease flag
            # accompanies an otherwise identical stable-looking tag.
            candidates.append((parsed, not release.get("prerelease"), release))
        if not candidates:
            raise GitHubUpdateError("GitHub returned no eligible release.")
        return max(candidates, key=lambda entry: entry[:2])[2]

    def inspect(
        self, release: Mapping[str, Any], *, current_version: str, asset_name: str,
    ) -> ReleaseCheck:
        """Preserve release notes even if the newer binary isn't published yet."""
        tag = _tag_of(release)
        parsed = parse_release_version(tag)
        newer = not release.get("draft") and parsed > parse_release_version(current_version)
        repo_url = f"https://github.com/{self._owner}/{self._repository}"
        fallback = f"{repo_url}/releases/tag/{quote(tag, safe='')}"
        page = release.get("html_url")
        # Only use the repository's release page. Otherwise construct it.
        if not isinstance(page, str) or page != fallback:
            page = fallback
        notes = release.get("body")
        asset = None
        if newer:
            for item in release.get("assets") or ():
                if not isinstance(item, dict) or item.get("name") != asset_name or item.get("state") != "uploaded":
                    continue
                url, digest = item.get("browser_download_url"), item.get("digest")
                if (
                    isinstance(digest, str) and _DIGEST.fullmatch(digest)
                    and self._matches_asset(url, tag, asset_name)
                ):
                    asset = ReleaseAsset(asset_name, url, digest.lower())
                    break
        return ReleaseCheck(
            tag, notes if isinstance(notes, str) else "", page,
            bool(release.get("prerelease") or parsed.is_prerelease), newer, asset,
        )

    def _matches_asset(self, url: Any, tag: str, asset_name: str) -> bool:
        if not _secure_url(url, frozenset({"github.com"})):
            return False
        parts = urlsplit(url)
        path = tuple(unquote(part) for part in parts.path.removeprefix("/").split("/"))
        return (
            len(path) == 6 and not parts.query
            and path[0].casefold() == self._owner.casefold()
            and path[1].casefold() == self._repository.casefold()
            and path[2:] == ("releases", "download", tag, asset_name)
        )


def download_verified_asset(
    url: str,
    destination: Path,
    expected_digest: str,
    *,
    get: Callable[..., Any] | None = None,
    on_progress: Callable[[int, int | None], None] | None = None,
) -> Path:
    """Write only a verified asset to a caller-chosen staging destination.

    A sibling temporary file is removed on failure. Any existing destination
    stays unchanged. This function neither extracts nor installs the asset.
    """
    if not isinstance(expected_digest, str) or not _DIGEST.fullmatch(expected_digest):
        raise GitHubUpdateError("A valid SHA-256 release digest is required.")
    if not _secure_url(url, frozenset({"github.com"})):
        raise GitHubUpdateError("The download must start at an HTTPS GitHub URL.")
    destination = Path(destination)
    get = get or _default_get()
    temporary = None
    try:
        for _ in range(6):
            with get(url, stream=True, timeout=30, allow_redirects=False) as response:
                if response.status_code in _REDIRECTS:
                    location = response.headers.get("Location")
                    if not location:
                        raise GitHubUpdateError("GitHub returned a redirect without a location.")
                    url = urljoin(url, location)
                    if not _secure_url(url, _DOWNLOAD_HOSTS):
                        raise GitHubUpdateError("GitHub returned an untrusted download redirect.")
                    continue
                response.raise_for_status()
                if response.status_code != 200:
                    raise GitHubUpdateError("GitHub did not return a complete asset.")
                try:
                    total = int(response.headers.get("Content-Length", 0)) or None
                except (TypeError, ValueError):
                    total = None
                if total is not None and total < 0:
                    total = None
                downloaded = 0
                checksum = hashlib.sha256()
                with NamedTemporaryFile(
                    dir=destination.parent, prefix=".download-", suffix=".part", delete=False,
                ) as output:
                    temporary = Path(output.name)
                    for chunk in response.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        output.write(chunk)
                        checksum.update(chunk)
                        downloaded += len(chunk)
                        if on_progress is not None:
                            on_progress(downloaded, total)
                actual = f"sha256:{checksum.hexdigest()}"
                if not hmac.compare_digest(actual, expected_digest.lower()):
                    raise DigestMismatchError("The release download failed SHA-256 verification.")
                temporary.replace(destination)
                temporary = None
                return destination
        raise GitHubUpdateError("GitHub returned too many download redirects.")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
