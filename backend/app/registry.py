"""Asking an image registry for the newest digest of a tag, to tell when an update is available.

Supports GitHub's registry (ghcr.io), where the suite's images live: an anonymous token for
public images, or the GitHub token (basic auth) for private ones. The digest compared is the one
Docker records when pulling a tag (``RepoDigests``), i.e. the tag's index or manifest digest.
"""

import httpx

ACCEPT = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)


class RegistryError(Exception):
    pass


async def remote_digest(
    client: httpx.AsyncClient,
    image: str,
    tag: str,
    user: str | None = None,
    token: str | None = None,
) -> str:
    host, _, repo = image.partition("/")
    if host != "ghcr.io" or not repo:
        raise RegistryError(f"Update checks aren't supported for {host or image}")
    auth = (user or "amy-hub", token) if token else None
    try:
        resp = await client.get(
            "https://ghcr.io/token",
            params={"scope": f"repository:{repo}:pull"},
            auth=auth,
            timeout=20,
        )
        if resp.status_code >= 400:
            raise RegistryError(f"ghcr.io refused access to {image} ({resp.status_code})")
        bearer = resp.json().get("token")
        resp = await client.head(
            f"https://ghcr.io/v2/{repo}/manifests/{tag}",
            headers={"Authorization": f"Bearer {bearer}", "Accept": ACCEPT},
            timeout=20,
        )
    except httpx.HTTPError as exc:
        raise RegistryError(f"Can't reach ghcr.io: {exc}") from exc
    if resp.status_code >= 400:
        raise RegistryError(f"ghcr.io has no {image}:{tag} ({resp.status_code})")
    digest = resp.headers.get("docker-content-digest")
    if not digest:
        raise RegistryError("ghcr.io didn't report a digest")
    return digest
